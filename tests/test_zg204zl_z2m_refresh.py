"""Tests of the wired sensor's post-boot Zigbee2MQTT refresh."""

import json
import queue
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
import flash_zg204zl as launcher
import zg204zl_z2m_refresh as z2m


FACTORY = bytes.fromhex('66554438c1a48877')
IEEE = '0xa4c1384455667788'
NWK = 0x2345


def basic_reply(attrs=z2m.BASIC_IDENTITY, address=NWK):
    frame = bytearray([0x18, 0x21, 1])
    for attr, value in attrs.items():
        raw = value.encode()
        frame.extend(attr.to_bytes(2, 'little') + bytes([0, 0x42, len(raw)]) + raw)
    return {'status': 'ok', 'data': {'address': address, 'clusterID': 0, 'endpoint': 1,
                                    'data': {'type': 'Buffer', 'data': list(frame)}}}


def descriptor(native):
    properties = z2m.NATIVE_EXPOSES | {'native_lighting_schedule', 'native_brightness_percent'}
    return {'ieee_address': IEEE, 'network_address': NWK, 'type': 'EndDevice',
            'model_id': z2m.MODEL if native else 'ZG-204Z',
            'software_build_id': z2m.BUILD if native else 'stock',
            'interview_state': 'SUCCESSFUL',
            'endpoints': {'1': {'clusters': {'output': list(z2m.OUTPUTS) if native else []}}},
            'definition': {'source': 'external' if native else 'native',
                           'exposes': [{'property': prop} for prop in properties] if native else []}}


def test_matches_factory_layout():
    assert z2m.ieee_from_factory(FACTORY) == IEEE
    for invalid in (b'\xff' * 8, FACTORY[:6]):
        with pytest.raises(ValueError):
            z2m.ieee_from_factory(invalid)


@pytest.mark.parametrize('fault', ['address', 'build', 'truncated', 'cluster', 'command'])
def test_only_accepts_a_complete_live_identity_from_the_flashed_sensor(fault):
    response = basic_reply()
    z2m.verify_live_identity(response, NWK)
    if fault == 'address':
        response = basic_reply(address=NWK + 1)
    elif fault == 'build':
        response = basic_reply({**z2m.BASIC_IDENTITY, 0x4000: '3001-0148'})
    elif fault == 'truncated':
        response['data']['data']['data'].pop()
    elif fault == 'cluster':
        response['data']['clusterID'] = 1
    else:
        response['data']['data']['data'][2] = 2
    with pytest.raises(RuntimeError):
        z2m.verify_live_identity(response, NWK)


@pytest.mark.parametrize('outcome', ['corrected', 'already_current', 'stale', 'failed', 'older_firmware'])
def test_live_proof_before_exact_interview_and_refuse_false_success(outcome, monkeypatch):
    events = []

    class FakeBridge:
        def __init__(self, config):
            self.inventory = [descriptor(outcome == 'already_current')]

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def start(self):
            events.append('ready')

        def request(self, path, payload, timeout):
            events.append(path)
            if path == 'action':
                assert payload['params']['ieee_address'] == IEEE
                assert payload['params']['zcl']['command_key'] == 'read'
                if outcome == 'older_firmware':
                    return basic_reply({**z2m.BASIC_IDENTITY, 0x4000: '3001-0148'})
                return basic_reply()
            assert path == 'device/interview' and payload == {'id': IEEE}
            return {'status': 'error' if outcome == 'failed' else 'ok', 'data': {'id': IEEE}}

        def refreshed_device(self, ieee):
            assert ieee == IEEE
            if outcome == 'stale':
                raise TimeoutError('Interview answered ok but descriptors stayed stale')
            return descriptor(True)

    monkeypatch.setattr(z2m, 'Bridge', FakeBridge)
    if outcome in ('corrected', 'already_current'):
        z2m.refresh(Path('private.yaml'), IEEE)
    else:
        with pytest.raises((RuntimeError, TimeoutError)):
            z2m.refresh(Path('private.yaml'), IEEE)
    expected = ['ready', 'action']
    if outcome not in ('already_current', 'older_firmware'):
        expected.append('device/interview')
    assert events == expected


@pytest.mark.parametrize('fault', [None, 'unverified', 'changed_identity'])
def test_launcher_targets_the_verified_flash_receipt(tmp_path, monkeypatch, fault):
    port = 'COM3'
    monkeypatch.setattr(launcher.swire, 'STATE_ROOT', tmp_path)
    workdir = tmp_path / 'run'
    workdir.mkdir()
    state_path = tmp_path / 'zg204zl' / (launcher.swire.port_key(port) + '.json')
    proof = {'identitySha256': launcher.digest(FACTORY)}
    preflight = (json.dumps(proof) + '\n').encode()
    (workdir / 'preflight.json').write_bytes(preflight)
    (workdir / 'identity.bin').write_bytes(b'\x01' + FACTORY[1:] if fault == 'changed_identity' else FACTORY)
    receipt = {'device': 'ZG-204ZL', 'port': port, 'phase': 'FAILED' if fault == 'unverified' else 'VERIFIED',
               'imageVersion': launcher.NATIVE_VERSION, 'imageSha256': launcher.NATIVE_SHA,
               'writeAttempted': True, 'verificationScope': 'application',
               'folder': str(workdir), 'preflightSha256': launcher.digest(preflight)}
    for path in (workdir / 'summary.json', state_path):
        launcher.swire.atomic_json(path, receipt)
    scanned = []
    monkeypatch.setattr(z2m, 'refresh', lambda config, ieee, **_: scanned.append((config, ieee)))
    config = tmp_path / 'private-mqtt.yaml'
    if fault:
        with pytest.raises(RuntimeError):
            launcher.refresh_zigbee2mqtt(port, config)
        assert not scanned
    else:
        launcher.refresh_zigbee2mqtt(port, config)
        assert scanned == [(config, IEEE)]


def test_waits_for_fresh_complete_descriptor_after_interview():
    bridge = z2m.Bridge.__new__(z2m.Bridge)
    bridge.inventory = [descriptor(True)]
    bridge.fresh_inventory = False
    bridge.events = queue.Queue()
    bridge.events.put(('devices', [descriptor(True)], True))
    bridge.events.put(('devices', [descriptor(False)], False))
    bridge.events.put(('devices', [descriptor(True)], False))
    assert bridge.refreshed_device(IEEE) == descriptor(True)
    assert bridge.events.empty()


def test_requires_native_converter_even_when_interview_is_current():
    target = descriptor(True)
    target['definition']['source'] = 'native'
    with pytest.raises(RuntimeError, match='Load zg204zl_native'):
        z2m.verify_converter(target)


def test_accepts_legacy_controls_and_requires_both_split_controls():
    target = descriptor(True)
    exposes = target['definition']['exposes']
    exposes.remove({'property': 'native_brightness_percent'})
    with pytest.raises(RuntimeError, match='Load zg204zl_native'):
        z2m.verify_converter(target)
    exposes.remove({'property': 'native_lighting_schedule'})
    exposes.append({'property': 'native_lighting'})
    z2m.verify_converter(target)


def test_loads_existing_private_site_profile(tmp_path):
    mqtt_file = tmp_path / 'mqtt.yaml'
    mqtt_file.write_text('mqtt:\n  server: mqtt://internal-broker:1883\n  base_topic: zigbee2mqtt\n')
    site = tmp_path / 'site.json'
    site.write_text(json.dumps({'mqtt_config': 'mqtt.yaml', 'broker': 'reader.example.test'}))
    config, host = z2m.read_broker_profile(site)
    assert config['base_topic'] == 'zigbee2mqtt'
    assert host == 'reader.example.test'
    assert z2m.read_broker_profile(mqtt_file)[1] is None


def test_waits_for_join_and_retries_reads_without_interviewing_a_different_sensor():
    events = []
    foreign = {**descriptor(True), 'ieee_address': '0xa4c1380000000009'}

    class FakeBridge:
        inventory = [foreign]

        def next_message(self, deadline):
            events.append('wait')
            self.inventory = [foreign, descriptor(False)]

        def request(self, path, payload, timeout):
            assert path == 'action'
            assert payload['params']['ieee_address'] == IEEE
            events.append('read')
            if events.count('read') == 1:
                return {'status': 'error', 'error': 'Timeout after 6000ms'}
            return basic_reply()

    z2m.wait_for_boot(FakeBridge(), IEEE, lambda _: None, 20)
    assert events == ['wait', 'read', 'read']


@pytest.mark.parametrize('refresh_succeeds', [True, False])
def test_cli_refreshes_automatically_after_the_same_verified_flash_run(monkeypatch, tmp_path, refresh_succeeds):
    profile = tmp_path / 'site.json'
    run_folder = tmp_path / 'flash'
    calls = []

    def flash(*args, **kwargs):
        assert kwargs == {'skip_backup': True, 'auto_refresh': True}
        calls.append('verify flash')
        return run_folder

    def refresh(port, config, **kwargs):
        assert port == 'COM3' and config == profile
        assert kwargs == {'wait_seconds': z2m.POST_BOOT_WAIT_SECONDS, 'expected_folder': run_folder}
        calls.append('refresh')
        if not refresh_succeeds:
            raise TimeoutError('sensor asleep')

    monkeypatch.setattr(z2m, 'Bridge', lambda config: calls.append('profile'))
    monkeypatch.setattr(launcher, 'run', flash)
    monkeypatch.setattr(launcher, 'refresh_zigbee2mqtt', refresh)
    monkeypatch.setattr(sys, 'argv', ['flash_zg204zl.py', 'COM3', '--version', 'v0156',
                                    '--skip-backup', '--mqtt-config', str(profile)])
    assert launcher.main() == (0 if refresh_succeeds else 3)
    assert calls == ['profile', 'verify flash', 'refresh']
