import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
from zg204zl_targeted_ota import (
    build_version, ensure_no_prior_target_lock, matching_offer, ota_result, read_profile,
)


def test_checks_bind_the_installed_version_and_exact_candidate_url():
    ieee = '0x0000000000000001'
    source = build_version('3001-0156')
    destination = build_version('3001-0159')
    assert (source, destination) == (0x01563001, 0x01593001)
    url = 'http://example.test/firmware.ota'
    offer = {'status': 'ok', 'data': {'id': ieee, 'update_available': True, 'source': url}}
    assert matching_offer(offer, ieee, url, source, source)
    assert not matching_offer(offer, ieee, url, destination, source)
    assert not matching_offer(offer, ieee, url + '.other', source, source)
    assert not matching_offer(offer, '0x0000000000000002', url, source, source)
    transfer = {'status': 'ok', 'data': {'id': ieee, 'from': {'file_version': source},
                                        'to': {'file_version': destination}}}
    assert ota_result(transfer, ieee, source, destination)
    assert not ota_result(transfer, ieee, source, destination + 1)


def test_sealed_profile_rejects_mismatched_native_payload(tmp_path):
    def write_json(name, data):
        path = tmp_path / name
        path.write_text(json.dumps(data), encoding='utf8')
        return path

    native = b'firmware'
    data = bytes(62) + native
    image_path = tmp_path / 'firmware.ota'
    image_path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    manifest = {'board': 'ZG-204ZL-3.0', 'chip': 'TLSR8258F512ET32',
                'manufacturer_code': '0x1141', 'image_type': '0x0232',
                'file_version': '0x01593001', 'ota': {'bytes': len(data), 'sha256': digest},
                'native': {'sha256': hashlib.sha256(native).hexdigest()}}
    manifest_path = write_json('manifest.json', manifest)
    site = write_json('site.json', {'network_id': 'example', 'network_lock_dir': str(tmp_path / 'lock')})
    profile = write_json('profile.json', {'device': 'TestMotion', 'manifest': str(manifest_path),
                         'preflash_build': '3001-0156', 'postflash_build': '3001-0159',
                         'sha256': digest, 'image': str(image_path), 'workdir': str(tmp_path / 'work')})
    assert read_profile(site, profile)[2] == data
    manifest['native']['sha256'] = '0' * 64
    write_json('manifest.json', manifest)
    with pytest.raises(ValueError, match='OTA and native digests'):
        read_profile(site, profile)


def test_prior_lock_search_includes_hidden_and_ignored_campaigns(tmp_path):
    profile = {'device': 'TestMotion', 'ieee': '0x0000000000000001',
               'workdir': str(tmp_path / 'new')}
    earlier = tmp_path / '.previous'
    earlier.mkdir()
    (tmp_path / '.ignore').write_text('.previous\n', encoding='utf8')
    (earlier / 'ACTIVE_LOCK.json').write_text(
        json.dumps({**profile, 'phase': 'ota_transfer_ok_postflash_unverified'}),
        encoding='utf8',
    )
    site = {'campaign_root': str(earlier), 'lock_search_roots': [str(tmp_path)]}
    with pytest.raises(RuntimeError, match='previous campaign still holds'):
        ensure_no_prior_target_lock(site, profile)



def test_independent_pir_workers_start_without_peer_success(tmp_path):
    import threading
    from zg204zl_targeted_ota import run_many
    site = tmp_path / 'site.json'
    site.write_text(json.dumps({'parallel_ota_policy': 'independent', 'parallel_ota_max': 3}))
    profiles = [tmp_path / f'profile-{i}.json' for i in range(3)]
    ieees = [f'0x000000000000000{i+1}' for i in range(3)]
    barrier = threading.Barrier(3)
    def runner(_site, path, ieee):
        barrier.wait(timeout=10)
        if path == profiles[0]:
            raise RuntimeError('sensor asleep')
    result = run_many(site, profiles, ieees, runner=runner)
    assert {r['ieee']: r['status'] for r in result} == {
        ieees[0]: 'failed', ieees[1]: 'verified', ieees[2]: 'verified'}
    with pytest.raises(ValueError, match='distinct profiles'):
        run_many(site, profiles, [ieees[0]] * 3, runner=runner)


def test_pir_network_observation_allows_owned_other_family_transfer(tmp_path):
    import bseed_network_campaign_lock as locks
    from zg204zl_targeted_ota import OtaBridge
    profile = dict(device='Motion', ieee='0x0000000000000001',
                   workdir=str(tmp_path / 'motion'), network_id='pan',
                   network_lock_dir=str(tmp_path / 'locks'), network_lock_shared=True,
                   preflash_role='EndDevice', postflash_role='EndDevice',
                   block_bytes=48, response_delay_ms=1800)
    locks.configure_independent_profile(profile, {'parallel_ota_policy': 'independent'})
    peer = dict(profile, device='Socket', ieee='0x0000000000000002',
                workdir=str(tmp_path / 'socket'), preflash_role='Router', postflash_role='Router')
    path = locks.require_profile_authority(peer)
    locks.acquire(path, network_id='pan', token='socket-tx', device='Socket',
                  ieee=peer['ieee'], image_sha256='a'*64, parallel_ota_max=3,
                  parallel_ota_policy='independent',
                  work_lock_path=Path(peer['workdir'])/'ACTIVE_LOCK.json')
    locks.update(path, 'socket-tx', 'ota_running')
    bridge = OtaBridge.__new__(OtaBridge)
    bridge.info = {'coordinator': {'ieee_address':'pan'}, 'permit_join':False}
    bridge.inventory = [{'friendly_name':'Socket','ieee_address':peer['ieee']}]
    bridge.updates = {'Socket': {'state':'updating'}}
    def quiet(_deadline):
        raise TimeoutError()
    bridge.next_message = quiet
    bridge.observe_network('pan', profile)
    bridge.updates['Unknown'] = {'state':'updating'}
    with pytest.raises(RuntimeError, match='unowned'):
        bridge.observe_network('pan', profile)


@pytest.mark.parametrize('previous_state', ['reconciling', 'blocked'])
def test_bridge_outage_resumes_existing_campaign(tmp_path, monkeypatch, previous_state):
    import zg204zl_targeted_ota as ota

    root = tmp_path / 'campaign'
    prior = root / 'attempt-01'
    prior.mkdir(parents=True)
    profile = {'device': 'TestMotion', 'ieee': '0x0000000000000001', 'sha256': 'a' * 64}
    original = tmp_path / 'profile.json'
    original.write_text(json.dumps({**profile, 'workdir': str(root)}))
    previous = prior / 'profile.json'
    previous.write_text(json.dumps({**profile, 'workdir': str(prior)}))
    journal = root / 'PIR_RETRY_JOURNAL.json'
    journal.write_text(json.dumps({**profile, 'attempts': 1, 'profile': str(previous),
                                   'state': previous_state, 'reason': 'Zigbee2MQTT is offline.'}))
    receipt = prior / 'ACTIVE_LOCK.json'
    if previous_state == 'reconciling':
        receipt.write_text(json.dumps({'phase': 'update_timeout_or_unconfirmed'}))

    monkeypatch.setattr(ota, 'read_profile', lambda _, path: ({}, json.loads(path.read_text()), b'', 1, 2))
    monkeypatch.setattr(ota, 'network_lock_path', lambda *args, **kwargs: tmp_path / 'lease')
    monkeypatch.setattr(ota, 'read_lock', lambda _: None)
    results = iter([ota.BridgeUnavailable('Zigbee2MQTT is offline.'), None])

    class Bridge:
        def __init__(self, *_):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def start(self):
            error = next(results)
            if error:
                raise error

    monkeypatch.setattr(ota, 'OtaBridge', Bridge)
    reconciled = []
    sent = []
    monkeypatch.setattr(ota, 'reconcile', lambda *args: reconciled.append(args[2]) or 'installed')
    monkeypatch.setattr(ota, 'run', lambda *args: sent.append(args[1]))
    waits = []
    ota.supervise(None, original, profile['ieee'], clock=lambda: 0, sleep=waits.append)
    assert waits == [60]
    assert json.loads(journal.read_text())['state'] == 'installed'
    if previous_state == 'reconciling':
        assert len(reconciled) == 1 and not sent
    else:
        assert not reconciled and len(sent) == 1


def test_staged_image_fetch_retries_timeout_but_rejects_bad_hash(monkeypatch):
    import zg204zl_targeted_ota as ota

    args = object()
    attempts = []
    waits = []

    def fetch(request):
        attempts.append(request)
        if len(attempts) == 1:
            raise TimeoutError('timed out')
        raise AssertionError('HTTP image mismatch')

    monkeypatch.setattr(ota, 'verify_image', fetch)
    with pytest.raises(AssertionError, match='HTTP image mismatch'):
        ota.verify_published_image(args, sleep=waits.append)
    assert attempts == [args, args]
    assert waits == [2]
