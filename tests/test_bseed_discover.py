"""Offline contracts for the read-only group discovery orchestration."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
import bseed_discover as discovery  # noqa: E402

PIN = '0xa4c1380000000001'
HEAD = 'a' * 40
MAIN = 'b' * 40
MERGE = 'c' * 40


def row(**overrides):
    data = dict(friendly_name='Socket', ieee_address=PIN,
                manufacturer='b28wrpvx', model_id='TS011F-BS-PM',
                type='Router', interview_state='SUCCESSFUL', software_build_id='old')
    data.update(overrides)
    return data


def test_exact_name_pin_and_live_role():
    target, board = discovery.match_target([row(type='EndDevice')], 'Socket', PIN)
    assert board == 'pm'
    assert target['type'] == 'EndDevice'


@pytest.mark.parametrize('rows', [
    [], [row(ieee_address='0xa4c1380000000002')], [row(friendly_name='Other')],
    [row(), row()], [row(type='Unknown')], [row(software_build_id=None)],
    [row(interview_state='PENDING')], [row(manufacturer='stock')],
])
def test_bad_identity_is_not_guessed(rows):
    with pytest.raises(ValueError):
        discovery.match_target(rows, 'Socket', PIN)


def test_merge_proven_even_for_nonancestor_pr_head(monkeypatch):
    responses = {
        f'commits/{HEAD}/pulls?per_page=100': [
            {'base': {'ref': 'main'}, 'head': {'sha': HEAD},
             'merged_at': '2026-01-01', 'merge_commit_sha': MERGE}],
        f'compare/{MERGE}...{MAIN}': {'status': 'ahead'},
    }
    monkeypatch.setattr(discovery, 'api', responses.__getitem__)
    assert discovery.merged_head({'head_sha': HEAD, 'event': 'pull_request'}, MAIN)


def test_unmerged_and_wrong_head_rejected(monkeypatch):
    monkeypatch.setattr(discovery, 'api', lambda _: [
        {'base': {'ref': 'main'}, 'head': {'sha': HEAD}, 'merged_at': None},
        {'base': {'ref': 'main'}, 'head': {'sha': MERGE},
         'merged_at': '2026-01-01', 'merge_commit_sha': MERGE},
    ])
    assert not discovery.merged_head({'head_sha': HEAD, 'event': 'pull_request'}, MAIN)


def test_lock_scan_deduplicates_roots_and_blocks_unknown(tmp_path):
    root = tmp_path / 'campaigns'
    case = root / 'case'
    case.mkdir(parents=True)
    (case / 'ACTIVE_LOCK.json').write_text(json.dumps({
        'ieee': PIN, 'device': 'OldName', 'phase': 'ota_running'}))
    site = {'campaign_root': str(root), 'lock_search_roots': [str(root), str(case)],
            'devices': {'Socket': {'ieee': PIN, 'prior_workdirs': [str(case)]}}}
    records = discovery.scan_prior_locks(site, {'Socket': PIN})
    assert len(records['Socket']) == 1
    assert not records['Socket'][0]['clean']
    assert (case / 'ACTIVE_LOCK.json').is_file()
    (case / 'ACTIVE_LOCK.json').write_text('{')
    with pytest.raises(ValueError):
        discovery.scan_prior_locks(site, {'Socket': PIN})


def test_package_search_skips_unmerged_expired_and_bad_packages(monkeypatch):
    runs = [{'id': i, 'head_sha': str(i) * 40, 'event': 'pull_request'} for i in range(1, 5)]

    def api(path):
        if 'workflows/' in path:
            return {'workflow_runs': runs}
        run = int(path.split('/')[2])
        return {'artifacts': [{'id': run * 10, 'name': 'bseed-flash-candidates-' + str(run) * 40,
                               'expired': run == 2}]}

    checked = []
    def verify(_folder, source, _variants, _registry):
        checked.append(source)
        if source == '3' * 40:
            raise ValueError('bad bytes')

    monkeypatch.setattr(discovery, 'api', api)
    monkeypatch.setattr(discovery, 'merged_head', lambda run, _main: run['id'] != 1)
    monkeypatch.setattr(discovery, 'load_registry', lambda _: {})
    monkeypatch.setattr(discovery, 'command', lambda *args, **kwargs: '')
    monkeypatch.setattr(discovery, 'verify_package', verify)
    result = discovery.resolve_package(MAIN, {('pm', 'Router')})
    assert result['run'] == 4
    assert checked == ['3' * 40, '4' * 40]


def test_discovery_does_not_claim_hardware_or_idle(monkeypatch, tmp_path):
    site = {'groups': {'living-room': ['Socket']}, 'devices': {'Socket': {'ieee': PIN}},
            'pm_ssh_host': 'example', 'pm_ssh_key': 'example'}
    monkeypatch.setattr(discovery, 'inventory', lambda _: [row()])
    monkeypatch.setattr(discovery, 'resolve_package', lambda *_: {'url': 'https://example.test'})
    monkeypatch.setattr(discovery, 'network_leases', lambda _: [])
    monkeypatch.setattr(discovery, 'observe_ota', lambda *_: {
        'bridge_state': 'online', 'observed_updating': {}, 'absence_proves_idle': False})
    monkeypatch.setattr(discovery, 'scan_prior_locks', lambda *_: {'Socket': []})
    monkeypatch.setattr(discovery, 'fetch_deployed_converter', lambda *_: 'converter')
    monkeypatch.setattr(discovery, 'converter_accepts_build', lambda *_: True)
    report = discovery.discover(site, 'living-room', MAIN)
    assert report['devices'][0]['status'] == 'PREPARE'
    assert not report['ota_authorized']
    assert not report['hardware_acceptance']
    assert not report['ota_observation']['absence_proves_idle']
    assert report['devices'][0]['remaining_checks']
