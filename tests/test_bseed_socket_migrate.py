"""One-command socket migration planning. GitHub-hosted CI only; no network."""
from concurrent.futures import Future
import json
from pathlib import Path
import struct
import sys
from threading import Event
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'helper_scripts'))
import bseed_socket_migrate as mig  # noqa: E402
import bseed_ota_campaign as campaign  # noqa: E402
import bseed_relay_auto_off as relay  # noqa: E402
from bseed_zdo_live import parse_neighbor_page  # noqa: E402

IEEE = '0xa4c1380011223344'
PACKAGE = {'entries': [
    dict(variant='pm-client', role='EndDevice', build='1.2.5-bseedcli26', imageType=65024,
         manufacturerCode=4417, fileVersion=0x12053025, otaSha256='c' * 64),
    dict(variant='pm-router', role='Router', build='1.2.5-bseedr23', imageType=43556,
         manufacturerCode=4417, fileVersion=0x12053025, otaSha256='r' * 64),
    dict(variant='nonpm-router', role='Router', build='1.1.3-bseedr20', imageType=43555,
         manufacturerCode=4417, fileVersion=0x1102301F, otaSha256='n' * 64),
]}


def live(manufacturer, model, role, build):
    return {'friendly_name': 'SocketX', 'ieee_address': IEEE, 'manufacturer': manufacturer,
            'model_id': model, 'type': role, 'software_build_id': build, 'network_address': 1234,
            'interview_state': 'SUCCESSFUL', 'relay_state':'ON'}


STOCK = live('_TZ3000_b28wrpvx', 'TS011F', 'Router', '1.0.13')
PM_CLIENT = live('b28wrpvx', 'TS011F-BS-PM', 'EndDevice', '1.2.5-bseedcli25')
PM_ROUTER = live('b28wrpvx', 'TS011F-BS-PM', 'Router', '1.2.5-bseedr22')
NONPM_ROUTER = live('o1jzcxou', 'TS011F-BS', 'Router', '1.1.3-bseedr19')


def site(tmp_path):
    return {'publish': {'url_base': 'http://ha.invalid/local/bseed'}, 'serve_root': str(tmp_path / 'serve'),
            'mqtt_config': str(tmp_path / 'mqtt.yaml'), 'broker': 'broker.invalid',
            'network_lock_dir': str(tmp_path / 'locks'), 'network_id': '0x00124b0000000000',
            'pm_ssh_host': 'ha.invalid', 'pm_ssh_key': str(tmp_path / 'key')}


def planned(tmp_path, row, to):
    route = mig.choose_route(row, to)
    candidate = mig.candidate_for(PACKAGE, route)
    wrapped = route['wrapper_type'] is not None
    profile = mig.build_profile(site(tmp_path), row, route, candidate, image=tmp_path / 'serve' / 'x.ota',
                                sha256='a' * 64, native_image=tmp_path / 'native.ota' if wrapped else None,
                                native_sha256=candidate['otaSha256'] if wrapped else None,
                                join_via='RouterY' if route['source'] != route['target'] else None,
                                workdir=tmp_path / 'work', folder='SocketX-plan',
                                preflash_file_version=0x12053024)
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(profile))
    return route, profile, campaign.load_profile(path)


@pytest.mark.parametrize('row, to, kind', [
    (STOCK, 'router', 'stock_pm_to_router'),
    (STOCK, 'same', 'stock_pm_to_router'),
    (PM_CLIENT, 'same', 'pm_same_role'),
    (PM_CLIENT, 'router', 'pm_role_change'),
    (PM_ROUTER, 'client', 'pm_role_change'),
    (NONPM_ROUTER, 'same', 'nonpm_same_role'),
])
def test_every_route_builds_a_profile_the_campaign_accepts(tmp_path, row, to, kind):
    route, profile, loaded = planned(tmp_path, row, to)
    assert route['kind'] == kind
    assert relay.validate(loaded) is False and loaded['expect_relay'] == 'ON'
    assert loaded['auto_relay_off'] is False and loaded['relay_state_policy'] == 'preserve'
    assert loaded['operator_connected_load_risk_accepted'] is True
    assert loaded['block_bytes'] == 48 and loaded['response_delay_ms'] >= 1200
    if route['source'] != route['target']:
        assert campaign.join_mode(loaded) == 'network-wide'
        assert '--network-wide' in campaign.rejoin_cmd(loaded, loaded['ieee'], tmp_path / 'e.json')
    assert loaded['preserve_device_state'] is True


def test_custom_socket_already_off_remains_off_with_any_load(tmp_path):
    device=dict(PM_CLIENT,relay_state='OFF')
    _,profile,_=planned(tmp_path,device,'same')
    assert profile['expect_relay']=='OFF'
    assert profile['auto_relay_off'] is False
    assert 'max_reported_watts' not in profile


def test_no_verified_relay_baseline_refuses_to_guess(tmp_path):
    source=dict(PM_CLIENT)
    source.pop('relay_state')
    with pytest.raises(mig.Refused,match="baseline"):
        planned(tmp_path,source,'same')


def test_route_specifics(tmp_path):
    # A non-pinned stock-to-Client route MUST refuse instead of turning OFF.
    with pytest.raises(mig.Refused,match="pinned owner-authorized"):
        planned(tmp_path,STOCK,'client')
    _, same, _ = planned(tmp_path, PM_CLIENT, 'same')
    assert (same['image_type'], same['preflash_build'], same['auto_relay_off']) == (65024, '1.2.5-bseedcli25', False)
    _, force, _ = planned(tmp_path, PM_CLIENT, 'router')
    assert force['force_test_transition'] is True and force['image_type'] == 65024
    assert force['preflash_query_image_type'] == 65024 and force['preflash_file_version'] == '0x12053024'
    _, nonpm, _ = planned(tmp_path, NONPM_ROUTER, 'same')
    assert nonpm['non_pm'] is True and nonpm['require_pm'] is False
    assert nonpm['preflash_relay_physical_mode'] == 'follow_state' and nonpm['auto_relay_off'] is False


@pytest.mark.parametrize('row, to, match', [
    (live('o1jzcxou', 'TS011F-BS', 'Router', 'x'), 'client', 'Non-PM role changes'),
    (live('_TZ3000_o1jzcxou', 'TS011F', 'Router', None), 'client', 'Unsupported board'),
    (live('b28wrpvx', 'TS011F-BS-PM', 'Coordinator', 'x'), 'same', 'not a socket role'),
])
def test_unsupported_routes_are_refused_with_a_reason(row, to, match):
    with pytest.raises(mig.Refused, match=match):
        mig.choose_route(row, to)


def test_mixed_targets_have_explicit_roles_and_reject_duplicates():
    assert mig.parse_targets(['A=router', 'B=client', 'C=same']) == [
        ('A', 'router'), ('B', 'client'), ('C', 'same'),
    ]
    with pytest.raises(mig.Refused, match='Duplicate target'):
        mig.parse_targets(['A=client', 'a=router'])
    with pytest.raises(mig.Refused, match='DEVICE='):
        mig.parse_targets(['../A=client'])


def test_mixed_queue_prepares_all_then_overlaps_same_role_before_exclusive_transition(tmp_path, monkeypatch):
    args = SimpleNamespace(target=['A=router', 'B=client', 'C=client'], device=None, to=None,
                           max_resumes=3, lease_wait_seconds=0, release_authority=None)
    roles = [('Router', 'Router'), ('EndDevice', 'EndDevice'), ('Router', 'EndDevice')]
    profiles = {}
    for index, (target, roles_for_target) in enumerate(zip('ABC', roles), start=1):
        work = tmp_path / target
        work.mkdir()
        profiles[target] = (work, {'device': target, 'ieee': f'0x{index:016x}',
                                  'preflash_role': roles_for_target[0], 'postflash_role': roles_for_target[1],
                                  'image': f'{target}.ota', 'sha256': target * 64,
                                  'parallel_ota_max': 2, 'source_rejoin_strategy': 'none'})
    profiles['A'][1]['concurrent_ota_ieees'] = [profiles['B'][1]['ieee']]
    profiles['B'][1]['concurrent_ota_ieees'] = [profiles['A'][1]['ieee']]
    prepared = []
    order = []
    started = {device: Event() for device in 'AB'}

    def prepare(_site, target):
        prepared.append(target.device)
        return (target, *profiles[target.device], False)

    def publish(_site, target, *, work):
        assert set(prepared) == set('ABC')
        order.append(('publish', target.device))

    def mark_candidate(device):
        work, profile = profiles[device]
        lock = {key: profile[key] for key in ('device', 'ieee', 'sha256')}
        (work / 'ACTIVE_LOCK.json').write_text(json.dumps(dict(lock, phase='postflash_candidate')))

    def parallel(paths, confirmations, *, extra, poll_seconds):
        device, = [p.parent.name for p in paths]
        assert confirmations == [profiles[device][1]['ieee']]
        order.append(('parallel', device))
        started[device].set()
        assert all(event.wait(5) for event in started.values())
        mark_candidate(device)
        return [{'device': device, 'state': 'installed'}]

    def transition(_site, target, *, work):
        order.append(('exclusive', target.device))
        mark_candidate(target.device)
        return 0

    monkeypatch.setattr(mig, 'planned_target', prepare)
    monkeypatch.setattr(mig, 'cmd_publish', publish)
    monkeypatch.setattr(mig, 'active_leases', lambda _site: [])
    monkeypatch.setattr(mig, 'queue_owners', lambda _site: {})
    monkeypatch.setattr(mig, 'check_parallel_topology', lambda _site, _wave, _peers: None)
    monkeypatch.setattr(mig, 'QUEUE_STAGGER_SECONDS', 0)
    monkeypatch.setattr(mig, 'QUEUE_POLL_SECONDS', 0.01)
    monkeypatch.setattr(mig, 'cmd_run', transition)
    monkeypatch.setattr('bseed_ota_autopilot.run_many', parallel)
    assert mig.cmd_queue({}, args) == 0
    assert {item for item in order if item[0] == 'publish'} == {('publish', target) for target in 'ABC'}
    assert {item for item in order if item[0] == 'parallel'} == {('parallel', target) for target in 'AB'}
    assert order[-1] == ('exclusive', 'C')


def test_failed_publication_does_not_hold_a_compatible_transfer(tmp_path, monkeypatch):
    args = SimpleNamespace(target=['A=same', 'B=same'], device=None, to=None, max_resumes=3,
                           lease_wait_seconds=15, release_authority=None)
    pauses = Event()
    peer = '0x0000000000000003'
    profiles = {device: dict(device=device, ieee=f'0x{idx:016x}', image=f'{device}.ota',
                             preflash_role='EndDevice', postflash_role='EndDevice', sha256=device * 64,
                             parallel_ota_max=4, concurrent_ota_ieees=[peer])
                for idx, device in enumerate('AB', start=1)}
    for device in profiles:
        (tmp_path / device).mkdir()

    def publish(_site, one, *, work):
        if one.device == 'A':
            assert pauses.wait(5)
            raise mig.Refused('SSH attempts exhausted')

    def run(_site, _args, target):
        assert target[0].device == 'B'
        (target[1] / 'ACTIVE_LOCK.json').write_text(json.dumps(
            dict(profiles['B'], phase='postflash_candidate')))
        return 0

    def release(_site, _args, targets):
        if not targets:
            return True
        assert targets[0][0].device == 'B'
        pauses.set()
        return False

    monkeypatch.setattr(mig, 'planned_target',
                        lambda _site, one: (one, tmp_path / one.device, profiles[one.device], False))
    monkeypatch.setattr(mig, 'cmd_publish', publish)
    monkeypatch.setattr(mig, 'release_queue_candidates', release)
    peer_record = dict(device='Peer', parallel_ota_max=4, allowed_peer_ieees=[profiles['B']['ieee']])
    monkeypatch.setattr(mig, 'queue_owners', lambda _site: {peer: (None, peer_record)})
    monkeypatch.setattr(mig, 'check_parallel_topology', lambda _site, _wave, _peers: None)
    monkeypatch.setattr(mig, 'run_queue_target', run)
    monkeypatch.setattr(mig, 'QUEUE_POLL_SECONDS', 0.01)
    assert mig.cmd_queue({}, args) == 2
    assert pauses.is_set()


def test_free_slot_still_requires_reciprocal_peer_permission(tmp_path):
    own = '0x0000000000000001'
    peer = '0x0000000000000002'
    profile = dict(device='A', ieee=own, preflash_role='EndDevice', postflash_role='EndDevice',
                   parallel_ota_max=5, concurrent_ota_ieees=[peer])
    target = (None, tmp_path, profile, False)
    record = dict(device='PIR', allowed_peer_ieees=[], parallel_ota_max=5)
    owners = {peer: (None, record)}
    assert mig.queue_peer_names(target, owners, []) is None
    record['allowed_peer_ieees'] = [own]
    assert mig.queue_peer_names(target, owners, []) == {peer: 'PIR'}
    record['parallel_ota_max'] = 1
    assert mig.queue_peer_names(target, owners, []) is None


def test_queue_refills_one_slot_while_other_transfers_keep_running(tmp_path, monkeypatch):
    args = SimpleNamespace(lease_wait_seconds=15)
    addresses = {device: f'0x{idx:016x}' for idx, device in enumerate('ABCD', start=1)}
    started = {device: Event() for device in addresses}
    released = Event()
    targets = [
        (SimpleNamespace(device=device), tmp_path, dict(
            device=device, ieee=ieee, preflash_role='EndDevice', postflash_role='EndDevice',
            parallel_ota_max=3, concurrent_ota_ieees=list(set(addresses.values()) - {ieee})), False)
        for device, ieee in addresses.items()
    ]
    publications = {}
    for target in targets:
        published = Future()
        published.set_result(0)
        publications[published] = target

    def run(_site, _args, target):
        device = target[0].device
        if device == 'D':
            assert released.is_set()
        started[device].set()
        if device == 'A':
            assert started['B'].wait(5) and started['C'].wait(5)
        if device in 'BC':
            assert started['D'].wait(5)
        return 0

    def release(_site, _args, wave):
        if wave[0][0].device == 'A':
            released.set()
        return True

    monkeypatch.setattr(mig, 'queue_owners', lambda _site: {})
    monkeypatch.setattr(mig, 'check_parallel_topology', lambda _site, _wave, _peers: None)
    monkeypatch.setattr(mig, 'check_queue_candidate', lambda _target: None)
    monkeypatch.setattr(mig, 'release_queue_candidates', release)
    monkeypatch.setattr(mig, 'run_queue_target', run)
    monkeypatch.setattr(mig, 'QUEUE_STAGGER_SECONDS', 0)
    monkeypatch.setattr(mig, 'QUEUE_POLL_SECONDS', 0.01)
    assert mig.run_rolling_queue({}, args, targets, publications) == 0
    assert all(event.is_set() for event in started.values())


def _two_peer_queue(tmp_path, monkeypatch, topology, run, candidate=lambda _target: None,
                    retry_seconds=0):
    """A and B may transfer together; returns the queue result and released devices."""
    addresses = {device: f'0x{idx:016x}' for idx, device in enumerate('AB', start=1)}
    targets = [
        (SimpleNamespace(device=device), tmp_path, dict(
            device=device, ieee=ieee, preflash_role='EndDevice', postflash_role='EndDevice',
            parallel_ota_max=2, concurrent_ota_ieees=list(set(addresses.values()) - {ieee})), False)
        for device, ieee in addresses.items()
    ]
    publications = {}
    for target in targets:
        published = Future()
        published.set_result(0)
        publications[published] = target
    released = []
    monkeypatch.setattr(mig, 'queue_owners', lambda _site: {})
    monkeypatch.setattr(mig, 'check_parallel_topology', topology)
    monkeypatch.setattr(mig, 'check_queue_candidate', candidate)
    monkeypatch.setattr(mig, 'release_queue_candidates',
                        lambda _site, _args, wave: released.append(wave[0][0].device) or True)
    monkeypatch.setattr(mig, 'run_queue_target', run)
    monkeypatch.setattr(mig, 'QUEUE_STAGGER_SECONDS', 0)
    monkeypatch.setattr(mig, 'QUEUE_POLL_SECONDS', 0.01)
    monkeypatch.setattr(mig, 'QUEUE_TOPOLOGY_RETRY_SECONDS', retry_seconds)
    result = mig.run_rolling_queue({}, SimpleNamespace(lease_wait_seconds=15), targets, publications)
    return result, released


def test_queue_defers_unanswered_topology_and_releases_despite_a_failed_peer(tmp_path, monkeypatch):
    started = {device: Event() for device in 'AB'}
    topology_calls = []

    def topology(_site, wave, peers):
        topology_calls.append(wave[0][0].device)
        if len(topology_calls) == 1:
            raise mig.TopologyUnavailable('A: live neighbor table unavailable')

    def run(_site, _args, target):
        started[target[0].device].set()
        if target[0].device == 'A':
            assert started['B'].wait(5)
        return 0

    def candidate(target):
        if target[0].device == 'A':
            raise RuntimeError('A: supervisor already owns this workdir')

    result, released = _two_peer_queue(tmp_path, monkeypatch, topology, run, candidate)
    assert result == 2 and topology_calls == ['B', 'B'] and released == ['B']



def test_topology_cooldown_does_not_block_a_solo_start(tmp_path, monkeypatch):
    topology_calls, deferred = [], Event()

    def topology(_site, wave, _peers):
        topology_calls.append(wave[0][0].device)
        deferred.set()
        raise mig.TopologyUnavailable('A: busy Router did not answer')

    def run(_site, _args, target):
        if target[0].device == 'A':
            assert deferred.wait(5)  # A finishes only after B deferred against it
        return 0

    # A long cooldown: B must still start as soon as A leaves, not after 1 h or a slot timeout.
    result, released = _two_peer_queue(tmp_path, monkeypatch, topology, run, retry_seconds=3600)
    assert result == 0 and topology_calls == ['B'] and released == ['A', 'B']


def test_identity_refusal_stops_new_starts_but_releases_running(tmp_path, monkeypatch):
    checked, ran = Event(), []

    def topology(_site, _wave, _peers):
        checked.set()
        raise mig.Refused('B: live identity or role changed before parallel OTA')

    def run(_site, _args, target):
        ran.append(target[0].device)
        assert checked.wait(5)
        return 0

    result, released = _two_peer_queue(tmp_path, monkeypatch, topology, run)
    assert result == 2 and ran == ['A'] and released == ['A']


def test_mixed_queue_does_not_publish_if_one_role_plan_is_refused(monkeypatch):
    args = SimpleNamespace(target=['A=router', 'B=client'], device=None, to=None, max_resumes=3)
    def prepare(_site, target):
        if target.device == 'B':
            raise mig.Refused('The saved plan has the wrong role')
        return target
    monkeypatch.setattr(mig, 'planned_target', prepare)
    monkeypatch.setattr(mig, 'cmd_publish', lambda *args, **kwargs: pytest.fail('Published a partial batch'))
    with pytest.raises(mig.Refused, match='wrong role'):
        mig.cmd_queue({}, args)


def test_parallel_wave_detects_router_child_conflict(monkeypatch):
    router = dict(PM_ROUTER, friendly_name='RouterA')
    child = dict(PM_CLIENT, friendly_name='ClientB', ieee_address='0x0000000000000002')
    profiles = [(None, None, {'device': row['friendly_name'], 'ieee': row['ieee_address'],
                              'preflash_role': row['type']}, False) for row in (router, child)]
    monkeypatch.setattr(mig, 'inventory', lambda _site: [router, child])
    monkeypatch.setattr('bseed_zdo_live.read_neighbor_table', lambda *args, **kwargs: [
        {'eui64': child['ieee_address'], 'relationship': 1},
    ])
    assert mig.check_parallel_topology({'mqtt_config': 'config', 'broker': 'broker'}, profiles) == (
        'RouterA lists another member as its child'
    )

    def busy(*_args, **_kwargs):  # a Router busy with a transfer answers with a ZDO error
        raise ValueError('ZDO Mgmt_Lqi failed: timeout')
    monkeypatch.setattr('bseed_zdo_live.read_neighbor_table', busy)
    with pytest.raises(mig.TopologyUnavailable, match='Mgmt_Lqi failed'):
        mig.check_parallel_topology({'mqtt_config': 'config', 'broker': 'broker'}, profiles)


def test_complete_neighbor_scan_rejects_a_repeated_page_or_changed_table():
    children = [{'relationship': 1}, {'relationship': 2}]
    result = {'status': 'ok', 'data': [0, {'neighborTableEntries': 26, 'startIndex': 14, 'entryList': children}]}
    assert parse_neighbor_page(result, expected_index=14, expected_total=26) == (26, children)
    with pytest.raises(ValueError, match='unexpected page index'):
        parse_neighbor_page(result, expected_index=16, expected_total=26)
    with pytest.raises(ValueError, match='size changed'):
        parse_neighbor_page(result, expected_index=14, expected_total=25)


def test_wrapper_changes_only_the_header_type_and_version():
    native = bytes(range(256)) * 4
    out = mig.wrap(native, 54179)
    assert struct.unpack_from('<H', out, 12)[0] == 54179 and struct.unpack_from('<I', out, 14)[0] == 0xFFFFFFFF
    assert [i for i in range(len(native)) if native[i] != out[i]] == list(range(12, 18))


def test_join_via_is_strongest_router_and_children_are_reported():
    devices = [dict(ieee_address='0x1', friendly_name='Stock', type='Router', software_build_id=None),
               dict(ieee_address='0x2', friendly_name='Custom', type='Router', software_build_id='1.2.5-bseedr22'),
               dict(ieee_address='0x3', friendly_name='Dimmer', type='EndDevice'),
               dict(ieee_address=IEEE, friendly_name='SocketX', type='Router')]
    neighbors = [dict(eui64='0x1', lqi=150, relationship=2), dict(eui64='0x2', lqi=150, relationship=0),
                 dict(eui64='0x3', lqi=0, relationship=1), dict(eui64=IEEE, lqi=255, relationship=2)]
    assert mig.choose_join_via(neighbors, devices, IEEE) == ('Custom', 150, ['Dimmer'])
    neighbors[0]['lqi'] = 200
    assert mig.choose_join_via(neighbors, devices, IEEE)[0] == 'Stock'
    # No Router neighbour: the network-wide rejoin needs none, and the
    # children that will have to re-parent are still reported.
    assert mig.choose_join_via([dict(eui64='0x3', lqi=9, relationship=1)], devices, IEEE)[:2] == (None, None)


def test_resume_only_while_progress_increases_and_budget_remains():
    assert mig.resume_allowed([{'max_progress': 38.8}], 0, 3)[0] is True
    assert mig.resume_allowed([{'max_progress': 38.8}, {'max_progress': 38.8}], 1, 3)[0] is False
    assert mig.resume_allowed([{'max_progress': 38.8}, {'max_progress': 60}], 3, 3)[0] is False
    assert mig.resume_allowed([], 0, 3)[0] is False


def test_release_needs_candidate_matching_token_restored_relay_and_words(tmp_path):
    profile = {'ieee': IEEE, 'device': 'SocketX', 'postflash_build': 'b', 'workdir': str(tmp_path)}
    lease = {'ieee': IEEE, 'phase': 'postflash_candidate', 'token': 't1', '_path': tmp_path / 'lease.json'}
    lock = {'ieee': IEEE, 'phase': 'postflash_candidate', 'token': 't1'}
    request = mig.release_request(lease, lock, profile, 'Owner: "SocketX is good"')
    assert request['operation'] == 'quarantine' and request['limits']['max_files'] == 1
    for bad in (dict(lease, phase='ota_running'), dict(lease, token='t2'), dict(lease, ieee='0x0')):
        with pytest.raises(mig.Refused):
            mig.release_request(bad, lock, profile, 'Owner accepted it')
    with pytest.raises(mig.Refused, match='acceptance words'):
        mig.release_request(lease, lock, profile, '')
    (tmp_path / 'RELAY_AUTO_OFF.json').write_text(json.dumps({'restored': False}))
    with pytest.raises(mig.Refused, match='not restored'):
        mig.release_request(lease, lock, profile, 'Owner accepted it')


def test_publish_uploads_the_image_before_prepare_checks_it(tmp_path, monkeypatch):
    # prepare fetches the served image over HTTP, so it must run after the
    # image upload and before the index (which prepare writes) is uploaded.
    work = tmp_path / 'work'
    work.mkdir()
    profile = {'image': str(tmp_path / 'SocketX-a-to-b.ota'), 'index_output': str(tmp_path / 'index.json'),
               'url': 'http://ha.invalid/local/bseed/SocketX-a-to-b/firmware.ota?v=1',
               'index_url': 'http://ha.invalid/local/bseed/SocketX-a-to-b/index.json?v=1',
               'sha256': mig.hashlib.sha256(b'image').hexdigest()}
    (work / 'profile.json').write_text(json.dumps(profile))
    calls = []
    monkeypatch.setattr(mig, 'workdir_for', lambda _site, _device: work)
    Path(profile['image']).write_bytes(b'image')

    def ssh(cmd, *, stdin, timeout, check):
        assert stdin == mig.subprocess.DEVNULL and timeout == 60 and check
        assert {'BatchMode=yes', 'ConnectTimeout=8', 'ServerAliveInterval=10'} <= set(cmd)
        calls.append(cmd[0] + ':' + cmd[-1].rsplit('/', 1)[-1])

    def prepare(_path, mode, *, timeout):
        assert timeout == 60
        calls.append('campaign:' + mode)
        Path(profile['index_output']).write_text('index')
        return 0

    monkeypatch.setattr(mig.subprocess, 'run', ssh)
    monkeypatch.setattr(mig, 'campaign', prepare)
    monkeypatch.setattr(mig, 'served_hash_matches', lambda _url, _sha: 'scp:index.json' in calls)
    site = {'publish': {'remote_dir': '/config/www/bseed', 'ssh_alias': 'ha'}}
    assert mig.cmd_publish(site, type('A', (), {'device': 'SocketX'})()) == 0
    assert calls == ['ssh:SocketX-a-to-b', 'scp:firmware.ota',
                     'campaign:prepare', 'scp:index.json']

    calls.clear()
    monkeypatch.setattr(mig, 'served_hash_matches', lambda _url, _sha: True)
    assert mig.cmd_publish(site, type('A', (), {'device': 'SocketX'})()) == 0
    assert calls == ['campaign:prepare']

    # A failed prepare never uploads an index.
    calls.clear()
    monkeypatch.setattr(mig, 'served_hash_matches', lambda _url, _sha: False)
    monkeypatch.setattr(mig, 'campaign', lambda _path, mode, **kwargs: 1)
    with pytest.raises(mig.Refused, match='prepare failed'):
        mig.cmd_publish(site, type('A', (), {'device': 'SocketX'})())
    assert 'scp:index.json' not in calls


def test_publish_ssh_retries_are_bounded(monkeypatch):
    calls = []

    def timeout(cmd, **kwargs):
        calls.append(cmd)
        raise mig.subprocess.TimeoutExpired(cmd, timeout=kwargs['timeout'])

    monkeypatch.setattr(mig.subprocess, 'run', timeout)
    with pytest.raises(mig.Refused, match='failed after 3 attempts'):
        mig.publish_ssh_step('SocketX', 'upload index', ['scp'])
    assert len(calls) == 3


def test_neighbor_page_parsing_is_strict():
    total, entries = parse_neighbor_page({'status': 'ok', 'data': [0, {'neighborTableEntries': 2,
                                                                         'entryList': [{}, {}]}]})
    assert (total, len(entries)) == (2, 2)
    for bad in ({'status': 'error'}, {'status': 'ok', 'data': [1, {}]},
                {'status': 'ok', 'data': [0, {'entryList': []}]}):
        with pytest.raises(ValueError):
            parse_neighbor_page(bad)

@pytest.mark.parametrize('baseline', ['ON', 'OFF'])
def test_stock_router_conversion_preserves_both_relay_states(tmp_path, baseline):
    row = dict(STOCK, friendly_name='AnotherSocket', relay_state=baseline)
    route, profile, loaded = planned(tmp_path, row, 'router')
    assert route['wrapper_type'] == 54179
    assert loaded['expect_relay'] == baseline
    assert loaded['auto_relay_off'] is False
    assert loaded['relay_get_key'] == 'state'
    assert loaded['postflash_relay_get_key'] == 'state_relay'
    assert loaded['stock_router_conversion'] is True
    assert 'preflash_build' not in loaded
    assert 'max_reported_watts' not in loaded
    assert 'pm_router_matrix_evidence' not in loaded
    with pytest.raises(ValueError):
        campaign.stock_router_conversion(dict(profile, auto_relay_off=True))
    with pytest.raises(ValueError):
        campaign.stock_router_conversion(dict(profile, postflash_role='EndDevice'))


def test_stock_router_postflash_uses_distinct_relay_keys(tmp_path):
    _, _, profile = planned(tmp_path, STOCK, 'router')
    cmd = campaign.postflash_cmd(profile, tmp_path / 'e.json')
    assert cmd[cmd.index('--relay-get-key') + 1] == 'state_relay'
    assert cmd[cmd.index('--preflash-relay-get-key') + 1] == 'state'
    assert campaign.post_ota_configure(profile) is True
    from bseed_z2m_postflash_verify import assess_retained_state
    assert assess_retained_state({'state': 'ON', 'energy': 5},
                                 {'state_relay': 'ON', 'energy': 5},
                                 'state_relay', True, 'state') == []
    assert assess_retained_state({'state': 'OFF', 'energy': 5},
                                 {'state_relay': 'ON', 'energy': 5},
                                 'state_relay', True, 'state')


def test_stock_router_rejoin_requires_original_successful_transport(tmp_path):
    from bseed_z2m_rejoin_window import validate_recovery
    _, _, profile = planned(tmp_path, STOCK, 'router')
    token = 'matched-transaction'
    lock = dict(device=profile['device'], ieee=profile['ieee'], sha256=profile['sha256'],
                phase='ota_transfer_ok_postflash_unverified', token=token,
                relay_get_key='state', preflash_state={'state': 'ON'},
                response={'status': 'ok', 'transaction': token,
                          'data': {'id': profile['ieee'], 'to': {'file_version': 0xffffffff}}})
    args = (profile['ieee'], profile['ieee'], None, [STOCK], False)
    assert validate_recovery(*args, lock, True, 'Router', 'Router', profile)[0] == STOCK
    with pytest.raises(ValueError):
        validate_recovery(*args, dict(lock, token='foreign'), True, 'Router', 'Router', profile)
    with pytest.raises(ValueError):
        validate_recovery(*args, lock, True, 'Router', 'Router')
    assert '--stock-router-profile' in campaign.rejoin_cmd(profile, profile['ieee'], tmp_path / 'e.json')

    work = Path(profile['workdir'])
    work.mkdir(parents=True, exist_ok=True)
    active_lock = work / 'ACTIVE_LOCK.json'
    active_lock.write_text(json.dumps(lock), encoding='utf8')
    cmd = campaign.reinterview_cmd(profile, profile['ieee'], tmp_path / 'metadata.json')
    assert Path(cmd[2]).name == 'bseed_z2m_metadata_refresh.py'
    assert '--stock-repair' in cmd
    assert cmd[cmd.index('--expect-manufacturer') + 1] == 'b28wrpvx'
    active_lock.write_text(json.dumps(dict(lock, token='foreign')), encoding='utf8')
    with pytest.raises(ValueError, match='matched target OTA success response'):
        campaign.reinterview_cmd(profile, profile['ieee'], tmp_path / 'metadata.json')

def test_stock_router_rejoin_fallback_requires_target_specific_exhaustion(tmp_path):
    _, _, profile = planned(tmp_path, STOCK, 'router')
    receipt = {'ieee': profile['ieee'], 'device': profile['device'],
               'result': 'unconfirmed', 'target_unreachable': True,
               'all_attempts_unreachable': True}
    assert campaign.stock_rejoin_needed(profile, receipt)
    for changed in ({'target_unreachable': False}, {'all_attempts_unreachable': False},
                    {'ieee': '0x0011223344556677'}, {'result': 'metadata_refreshed'}):
        assert not campaign.stock_rejoin_needed(profile, dict(receipt, **changed))
    join = {'ieee': profile['ieee'], 'target': profile['device'], 'closed_verified': True}
    assert campaign.closed_stock_rejoin_can_repair(profile, join)
    for changed in ({'closed_verified': False}, {'foreign_join': 'other'},
                    {'failure': 'permit_join_unconfirmed'}, {'target': 'other'}):
        assert not campaign.closed_stock_rejoin_can_repair(profile, dict(join, **changed))
