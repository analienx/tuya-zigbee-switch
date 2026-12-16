"""AVATTO firmware and targeted OTA contracts with synthetic, non-deployable images."""
import binascii
from copy import deepcopy
from pathlib import Path
import struct
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))

import avatto_ota
import avatto_release as release
from bseed_ota_identity import IdentityError, parse_ota_header
from tests.bseed_image_fixture import image_for
from tests.conftest import Device, StubProc
from tests.zcl_consts import (
    ZCL_ATTR_BASIC_DEVICE_CONFIG,
    ZCL_ATTR_GROUP_NAME_SUPPORT,
    ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_BINDING_MODE,
    ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_RELAY_MODE,
    ZCL_ATTR_ONOFF,
    ZCL_CLUSTER_BASIC,
    ZCL_CLUSTER_GROUPS,
    ZCL_CLUSTER_LEVEL_CONTROL,
    ZCL_CLUSTER_ON_OFF,
    ZCL_CLUSTER_ON_OFF_SWITCH_CONFIG,
    ZCL_CMD_LEVEL_MOVE_WITH_ON_OFF,
    ZCL_CMD_LEVEL_STOP_WITH_ON_OFF,
    ZCL_CMD_ONOFF_TOGGLE,
    ZCL_ONOFF_CONFIGURATION_BINDED_MODE_SHORT,
    ZCL_ONOFF_CONFIGURATION_RELAY_MODE_DETACHED,
)


def image(target):
    data = bytearray(image_for(target))
    config = target['config'].encode() + b'\0'
    data[120:120 + len(config)] = config
    struct.pack_into('<I', data, len(data) - 4, binascii.crc32(data[62:-4]) ^ 0xffffffff)
    return bytes(data)


def registry_for_fixtures():
    registry = release.load_registry()
    for variant in registry['variants'].values():
        for revision in variant['versions']:
            revision.pop('seal', None)
    return registry


@pytest.mark.parametrize('name', ('1g-router', '2g-router', '1g-client', '2g-client'))
def test_distinct_native_identity_and_both_router_wrappers(name):
    release.validate_registry(release.load_registry())
    registry = registry_for_fixtures()
    target = release.candidate(name, registry)
    data = image(target)
    assert parse_ota_header(data)['image_type'] == target['type']
    payload = release.verify_artifact(data, target)
    if target['role'] == 'Router':
        wrapper = release.legacy_wrapper(data, target)
        assert parse_ota_header(wrapper)['image_type'] == target['legacy_type']
        assert release.verify_artifact(wrapper, target, legacy=True) == payload
    else:
        with pytest.raises(IdentityError, match='Only the AVATTO Router'):
            release.legacy_wrapper(data, target)


@pytest.fixture
def router_campaign(tmp_path):
    registry = registry_for_fixtures()
    name = '1g-router'
    target = release.candidate(name, registry)
    native = image(target)
    wrapper = release.legacy_wrapper(native, target)
    native_path, wrapper_path = tmp_path / 'native.ota', tmp_path / 'legacy.ota'
    native_path.write_bytes(native)
    wrapper_path.write_bytes(wrapper)
    registry['variants'][name]['versions'][-1]['seal'] = {
        'source': 'a' * 40, 'run_id': 1, 'native_sha512': release.digest(native, 'sha512'),
        'legacy_sha512': release.digest(wrapper, 'sha512'),
    }
    profile = {
        'avatto_variant': name, 'manufacturer': target['manufacturer'], 'model': target['model'],
        'preflash_role': 'Router', 'postflash_role': 'Router', 'postflash_build': target['build'],
        'preflash_build': release.LEGACY_BUILD,
        'require_pm': False, 'auto_relay_off': False, 'relay_state_policy': 'preserve',
        'ieee': '0x0000000000000001', 'avatto_relay_states': {'2': 'ON'}, 'expect_relay': 'ON',
        'url': 'https://example.test/image.ota', 'index_url': 'https://example.test/index.json',
        'avatto_probe_index_url': 'https://example.test/empty.json',
        'image': str(wrapper_path), 'native_image': str(native_path),
        'manufacturer_code': 4417, 'image_type': target['legacy_type'], 'file_version': target['version'],
        'sha256': release.digest(wrapper), 'native_sha256': release.digest(native),
        'index_output': str(tmp_path / 'candidate.json'),
    }
    return registry, profile


def test_private_index_uses_both_board_filters_and_exact_legacy_version(router_campaign, monkeypatch):
    registry, profile = router_campaign
    monkeypatch.setattr(avatto_ota, 'load_registry', lambda: registry)
    from bseed_ota_campaign import make_index
    from bseed_socket_version_policy import require_increasing
    make_index(profile)
    [entry] = release.read_json(Path(profile['index_output']))
    assert entry == avatto_ota.index_entry(profile, registry)
    assert (entry['manufacturerName'], entry['modelId'], entry['imageType']) == (
        ['4rbqgcuv'], 'TS0001-AVB', 43527)
    assert entry['minFileVersion'] == entry['maxFileVersion'] == release.LEGACY_VERSION
    assert require_increasing(profile)['target_role'] == 'Router'
    assert entry['fileVersion'] > entry['maxFileVersion']


@pytest.mark.parametrize('changes', (
    {'manufacturer': 'gzggw2ia'},  # Same old OTA image type, different hardware.
    {'manufacturer': 'mtnpt6ws', 'model': 'TS0002-AVB'},
    {'postflash_role': 'EndDevice'},
    # Reject OTA to the version already installed.
    {'preflash_build': release.candidate('1g-router', release.load_registry())['build']},
    {'file_version': release.LEGACY_VERSION},
    {'force_test_transition': True},
    {'auto_relay_off': True},
    {'parallel_ota_max': 2},
))
def test_campaign_defaults_fail_closed(router_campaign, changes):
    registry, profile = router_campaign
    with pytest.raises(IdentityError):
        avatto_ota.verify_campaign({**profile, **changes}, registry)


def test_refuses_relabeling_valid_firmware_under_a_sealed_identity(router_campaign):
    registry, profile = router_campaign
    target = release.candidate('1g-router', registry)
    altered = bytearray(Path(profile['native_image']).read_bytes())
    altered[210] ^= 1
    struct.pack_into('<I', altered, len(altered) - 4, binascii.crc32(altered[62:-4]) ^ 0xffffffff)
    with pytest.raises(IdentityError, match='different bytes'):
        release.verify_artifact(bytes(altered), target)


def test_registry_rejects_collision_and_nonmonotonic_version(router_campaign):
    registry, _ = router_campaign
    collision = deepcopy(registry)
    collision['variants']['1g-client']['image_type'] = 43527
    with pytest.raises(IdentityError, match='colliding'):
        release.validate_registry(collision)
    version = deepcopy(registry)
    version['variants']['1g-router']['versions'].append({'version': release.LEGACY_VERSION,
                                                         'build': 'old-unique', 'date': '20261129'})
    with pytest.raises(IdentityError, match='strictly increase'):
        release.validate_registry(version)

    relabel = deepcopy(registry)
    relabel['variants']['1g-router']['versions'][-1]['seal']['native_sha512'] = 'b' * 128
    with pytest.raises(IdentityError, match='cannot be removed or changed'):
        release.validate_seal_history(relabel, registry)


def test_operator_reference_only_admission_matches_released_initial_router(
        router_campaign, monkeypatch, tmp_path):
    registry, profile = router_campaign
    target = release.candidate('1g-router', registry)
    legacy = image({**target, 'type': target['legacy_type'], 'version': release.LEGACY_VERSION,
                    'build': release.LEGACY_BUILD})
    reference = tmp_path / 'romasku-router.zigbee'
    reference.write_bytes(legacy)
    entry = {'url': f"https://example.test/{target['board']}/tlc_switch-{release.LEGACY_BUILD}.zigbee",
             'manufacturerName': [target['manufacturer']], 'fileSize': len(legacy),
             'sha512': release.digest(legacy, 'sha512')}
    monkeypatch.setattr(avatto_ota, 'read_json', lambda _: [entry])
    receipt = tmp_path / 'recovery.json'
    profile['avatto_recovery'] = str(receipt)
    evidence = {'method': 'operator-authorized-romasku-reference', 'ieee': profile['ieee'],
                'board': target['board'], 'role': target['role'], 'candidate_sha256': profile['sha256'],
                'load_safe_verified': True, 'without_unit_backup': True,
                'operator_authority': 'Use the exact Romasku reference without unit readback',
                'romasku_reference': str(reference)}
    release.write_json(receipt, evidence)
    avatto_ota.verify_recovery(profile, target)
    with pytest.raises(IdentityError, match='restricted'):
        avatto_ota.verify_recovery(profile, {**target, 'name': '2g-router'})
    release.write_json(receipt, {**evidence, 'without_unit_backup': False})
    with pytest.raises(IdentityError, match='explicit operator authority'):
        avatto_ota.verify_recovery(profile, target)
    release.write_json(receipt, evidence)
    reference.write_bytes(legacy[:-1] + bytes([legacy[-1] ^ 1]))
    with pytest.raises(IdentityError, match='released board image'):
        avatto_ota.verify_recovery(profile, target)


def test_raw_basic_requires_fresh_target_response_and_reports_exact_query():
    device = {'ieee_address': '0x0000000000000001', 'network_address': 1234}
    manuf = b'4rbqgcuv'
    reply = {'status': 'ok', 'data': {'clusterID': 0, 'endpoint': 1, 'address': 1234,
                                     'data': {'data': list(b'\x18\x03\x01\x04\x00\x00\x42' +
                                                           bytes([len(manuf)]) + manuf)}}}
    assert avatto_ota.decode_read(reply, device, 1, 0, (4,)) == {4: '4rbqgcuv'}
    reply['data']['address'] = 1235
    with pytest.raises(IdentityError, match='foreign'):
        avatto_ota.decode_read(reply, device, 1, 0, (4,))
    msg = ('Checking OTA 0x0000000000000001 upgrade image availability, current='
           '{"fileVersion":285356065,"manufacturerCode":4417,"imageType":65027}')
    assert avatto_ota.parse_query(msg, device['ieee_address']) == (4417, 65027, 285356065)
    assert avatto_ota.parse_query(msg, '0x0000000000000002') is None


def test_file_query_reads_only_after_checkpoint_and_filters_other_devices(monkeypatch):
    def read(command):
        if command.startswith('stat'):
            return '17 23 200\n'
        assert "= '17 23'" in command and '-ge 200' in command and 'tail -c +201' in command
        return ('[now] debug: zh:controller:device: Checking OTA 0x0000000000000002 upgrade image availability, '
                'current={"fileVersion":1,"manufacturerCode":2,"imageType":3}\n'
                '[now] debug: zh:controller:device: Checking OTA 0x0000000000000001 upgrade image availability, '
                'current={"fileVersion":285356065,"manufacturerCode":4417,"imageType":65027}\n')

    monkeypatch.setattr(avatto_ota.QueryLog, 'read', staticmethod(read))
    assert avatto_ota.QueryLog('/example/log.log').queries('0x0000000000000001') == {(4417, 65027, 285356065)}


@pytest.mark.parametrize('rx_capability', [True, 1, 0, '1', None])
def test_live_preflight_accepts_herdsman_rx_bit_and_reads_long_config_separately(
        router_campaign, monkeypatch, rx_capability):
    registry, profile = router_campaign
    target = release.candidate(profile['avatto_variant'], registry)
    node = {'ieee_address': profile['ieee'], 'network_address': 1234, 'friendly_name': 'fixture'}
    profile['device'] = node['friendly_name']
    bridge = SimpleNamespace(inventory=[node], membership=lambda *_: [])
    monkeypatch.setattr(avatto_ota, 'raw_request', lambda *args, **kwargs: {
        'status': 'ok', 'data': [0, {'nwkAddress': 1234, 'logicalType': 1,
                                    'capabilities': {'rxOnWhenIdle': rx_capability}}]})
    calls = []

    def read(_, __, endpoint, cluster, attributes):
        calls.append((endpoint, cluster, attributes))
        return {
            (1, 0): {4: target['manufacturer'], 5: target['model'], 6: '20260612',
                     0x4000: profile['preflash_build']} if attributes == avatto_ota.BASIC_ATTRS
                     else {0xff00: target['config']},
            (1, 7): {},
            (2, 6): {0: 1, 0x4003: 1},
        }[endpoint, cluster]

    monkeypatch.setattr(avatto_ota, 'live_read', read)
    monkeypatch.setattr(avatto_ota, 'read_bindings', lambda *_: [])
    monkeypatch.setattr(avatto_ota, 'reporting', lambda *_: [])
    if not (rx_capability is True or type(rx_capability) is int and rx_capability == 1):
        with pytest.raises(IdentityError, match='role/receiver'):
            avatto_ota.observe(bridge, profile, target)
        assert not calls
        return
    snapshot = avatto_ota.observe(bridge, profile, target)
    assert calls[:2] == [(1, 0, (4, 5, 6, 0x4000)), (1, 0, (0xff00,))]
    assert snapshot['basic'] == target['config']
    assert snapshot['relays']['2']['state'] == 'ON'


def test_postflash_interview_evidence_is_bound_to_the_transfer(tmp_path):
    lock = {'ieee': '0x0000000000000001', 'token': 'current', 'sha256': 'a' * 64}
    target = {'build': '1.1.2-av1r1'}
    path = tmp_path / 'postota_interview_example.json'
    proof = {'campaign_token': 'previous', 'candidate_sha256': lock['sha256'], 'target': lock['ieee'],
             'result': 'build_refreshed_postflash_unverified', 'fresh_inventory_observed': True,
             'after': {'software_build_id': target['build']}}
    release.write_json(path, proof)
    with pytest.raises(IdentityError, match='fresh interview'):
        avatto_ota.require_interview(tmp_path, lock, target)
    release.write_json(path, {**proof, 'campaign_token': lock['token']})
    assert avatto_ota.require_interview(tmp_path, lock, target) == path.name


@pytest.mark.parametrize('auto_retired', (False, True))
def test_operator_receipt_releases_only_the_matching_hardware_campaign(router_campaign, tmp_path, auto_retired):
    from bseed_network_campaign_lock import SCHEMA, retired_postflash_path
    from bseed_ota_campaign import network_lock_path

    registry, profile = router_campaign
    target = release.candidate(profile['avatto_variant'], registry)
    work, authority = tmp_path / 'work', tmp_path / 'authority'
    work.mkdir()
    authority.mkdir()
    profile.update(device='fixture', workdir=str(work), network_lock_dir=str(authority),
                   network_lock_shared=True, network_id='0x0000000000000002')
    token, phase = 'campaign-token', 'postflash_candidate'
    lock = {'ieee': profile['ieee'], 'sha256': profile['sha256'], 'device': profile['device'],
            'phase': phase, 'token': token}
    release.write_json(work / 'ACTIVE_LOCK.json', lock)
    network = network_lock_path(profile, required=True)
    owned = network
    if auto_retired:
        owned = retired_postflash_path(network, profile['ieee'])
        owned.parent.mkdir()
    release.write_json(owned, {**lock, 'schema': SCHEMA, 'image_sha256': profile['sha256']})
    proof = work / ('avatto_postflash_' + 'a' * 32 + '.json')
    release.write_json(proof, {**lock, 'software_candidate': True})
    receipt = tmp_path / 'acceptance.json'
    evidence = {**lock, 'variant': target['name'], 'build': target['build'],
                'postflash_evidence': proof.name, 'physical_relay_verified': True,
                'direct_and_group_bindings_verified': True, 'role_recovery_verified': True,
                'soak_requirements_met': True}
    release.write_json(receipt, {**evidence, 'physical_relay_verified': False})
    with pytest.raises(IdentityError, match='hardware evidence'):
        avatto_ota.accept_hardware(profile, receipt)
    assert owned.is_file()
    release.write_json(receipt, evidence)
    avatto_ota.accept_hardware(profile, receipt)
    avatto_ota.accept_hardware(profile, receipt)
    assert release.read_json(work / 'ACTIVE_LOCK.json')['phase'] == 'postflash_accepted'
    assert not owned.exists()


def test_native_client_campaign_uses_its_own_earlier_seal(router_campaign):
    registry, profile = router_campaign
    name = '1g-client'
    versions = registry['variants'][name]['versions']
    earlier = versions[-1]
    earlier['seal'] = {'source': 'a' * 40, 'run_id': 1, 'native_sha512': 'a' * 128}
    versions.append({'version': earlier['version'] + 1, 'build': '1.1.2-av1c2', 'date': '20261129'})
    target = release.candidate(name, registry)
    native = image(target)
    versions[-1]['seal'] = {'source': 'b' * 40, 'run_id': 2,
                            'native_sha512': release.digest(native, 'sha512')}
    image_path = Path(profile.pop('native_image'))
    image_path.write_bytes(native)
    profile.update(avatto_variant=name, preflash_role='EndDevice', postflash_role='EndDevice',
                   preflash_build=earlier['build'], postflash_build=target['build'],
                   image_type=target['type'], file_version=target['version'], image=str(image_path),
                   sha256=release.digest(native))
    entry = avatto_ota.index_entry(profile, registry)
    assert entry['imageType'] == 65028
    assert entry['minFileVersion'] == entry['maxFileVersion'] == earlier['version']
    assert entry['fileVersion'] == earlier['version'] + 1


@pytest.mark.parametrize('name,pins', [('1g-router', ['D3']), ('2g-router', ['D3', 'D7'])])
def test_avatto_endpoints_bound_dimmer_and_detached_mode_survive_reboot(name, pins):
    target = release.candidate(name, release.load_registry())
    config = target['config'] + f"M;i{target['legacy_type']};"
    with StubProc(device_config=config) as proc:
        device = Device(proc)
        assert device.read_zigbee_attr(1, ZCL_CLUSTER_BASIC, ZCL_ATTR_BASIC_DEVICE_CONFIG) == config
        for switch in range(1, len(pins) + 1):
            device.zcl_switch_relay_mode_set(switch, ZCL_ONOFF_CONFIGURATION_RELAY_MODE_DETACHED)
            device.zcl_switch_binding_mode_set(switch, ZCL_ONOFF_CONFIGURATION_BINDED_MODE_SHORT)

    with StubProc() as proc:
        device = Device(proc)
        device.set_network(1)
        device.clear_bindings()
        assert device.read_zigbee_attr(1, ZCL_CLUSTER_BASIC, ZCL_ATTR_BASIC_DEVICE_CONFIG) == config
        for switch, pin in enumerate(pins, 1):
            assert device.read_zigbee_attr(switch, ZCL_CLUSTER_ON_OFF_SWITCH_CONFIG,
                                          ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_RELAY_MODE) == '0'
            assert device.read_zigbee_attr(switch, ZCL_CLUSTER_ON_OFF_SWITCH_CONFIG,
                                          ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_BINDING_MODE) == '3'
            device.add_binding(switch, ZCL_CLUSTER_ON_OFF)
            device.add_binding(switch, ZCL_CLUSTER_LEVEL_CONTROL)
            device.clear_events()
            device.click_button(pin)
            device.wait_for_cmd_send(switch, ZCL_CLUSTER_ON_OFF, ZCL_CMD_ONOFF_TOGGLE)
            device.long_click_button(pin, duration_ms=1000)
            device.wait_for_cmd_send(switch, ZCL_CLUSTER_LEVEL_CONTROL, ZCL_CMD_LEVEL_MOVE_WITH_ON_OFF)
            device.wait_for_cmd_send(switch, ZCL_CLUSTER_LEVEL_CONTROL, ZCL_CMD_LEVEL_STOP_WITH_ON_OFF)
        endpoints = target['relay_endpoints']
        for ep in endpoints:
            assert int(device.read_zigbee_attr(ep, ZCL_CLUSTER_GROUPS, ZCL_ATTR_GROUP_NAME_SUPPORT), 16) == 0
            assert device.zcl_relay_get(ep) == '0'
            device.clear_events()
            device.zcl_relay_on(ep)
            device.wait_for_attr_change(ep, ZCL_CLUSTER_ON_OFF, ZCL_ATTR_ONOFF)
            assert device.zcl_relay_get(ep) == '1'
            assert all(device.zcl_relay_get(other) == '0' for other in endpoints if other != ep)
            device.zcl_relay_off(ep)
