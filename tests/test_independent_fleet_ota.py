"""Independent fleet OTA capacity; no live devices, broker or firmware writes."""
from pathlib import Path
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
import bseed_network_campaign_lock as locks
import bseed_ota_autopilot as ap
import bseed_socket_migrate as migration


def profile(tmp_path, n, slots=3):
    return dict(device=f'Device{n}', ieee=f'0x00124b000000{n:04x}',
                workdir=str(tmp_path / f'device-{n}'),
                network_lock_dir=str(tmp_path / 'authority'),
                network_id='0x00124b0000000000', network_lock_shared=True,
                preflash_role='EndDevice', postflash_role='EndDevice',
                parallel_ota_policy='independent', parallel_ota_max=slots,
                source_rejoin_strategy='none', allow_join_all_fallback=False,
                block_bytes=48, response_delay_ms=2400 if slots > 3 else 1800)


def admit(p, token=None):
    path = locks.require_profile_authority(p)
    record = locks.acquire(path, network_id=p['network_id'],
                           token=token or p['device'], device=p['device'],
                           ieee=p['ieee'], image_sha256='a'*64,
                           work_lock_path=Path(p['workdir'])/'ACTIVE_LOCK.json',
                           parallel_ota_max=p['parallel_ota_max'],
                           parallel_ota_policy=p['parallel_ota_policy'])
    return path, record


def test_stalled_peer_reserves_one_slot_not_the_whole_network(tmp_path):
    a, b, c, d = [profile(tmp_path, n) for n in range(1, 5)]
    pa, _ = admit(a)
    locks.update(pa, a['device'], 'ota_running')  # no fresh progress record
    pb, _ = admit(b)
    locks.update(pb, b['device'], 'update_timeout_or_unconfirmed')
    pc, _ = admit(c)
    assert locks.independent_peer_ieees(d) == {a['ieee'], b['ieee'], c['ieee']}
    with pytest.raises(RuntimeError, match='slots are occupied'):
        admit(d)
    locks.update(pc, c['device'], 'ota_transfer_ok_postflash_unverified')
    pd, _ = admit(d)
    assert pc.exists() and pd.exists()  # preserve unaccepted evidence
    assert locks.independent_peer_ieees(a) == {b['ieee'], d['ieee']}
    with pytest.raises(RuntimeError, match='Target IEEE already'):
        admit(c, 'duplicate')


def test_simultaneous_workers_respect_atomic_capacity(tmp_path):
    profiles = [profile(tmp_path, n) for n in range(1, 6)]
    barrier = threading.Barrier(len(profiles))
    def attempt(p):
        barrier.wait(timeout=10)
        try:
            admit(p)
            return True
        except RuntimeError as error:
            assert 'slots are occupied' in str(error)
            return False
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(attempt, profiles))
    assert sum(results) == 3


def test_independent_site_policy_preserves_role_and_recovery_boundaries(tmp_path):
    p = profile(tmp_path, 1)
    p.pop('parallel_ota_policy')
    p.pop('parallel_ota_max')
    p['response_delay_ms'] = 1200
    assert locks.configure_independent_profile(p, {'parallel_ota_policy':'independent'})
    assert p['parallel_ota_max'] == 10 and p['response_delay_ms'] == 6000
    assert p['concurrent_ota_ieees'] == []
    p['postflash_role'] = 'Router'
    with pytest.raises(ValueError, match='same-role'):
        locks.require_profile_authority(p)
    p['postflash_role'] = 'EndDevice'
    p['source_rejoin_strategy'] = 'auto'
    with pytest.raises(ValueError, match='source-rejoin'):
        locks.require_profile_authority(p)


def test_legacy_owner_is_not_silently_migrated(tmp_path):
    p = profile(tmp_path, 1)
    base = locks.authority_path(p['network_lock_dir'], p['network_id'])
    locks.acquire(base, network_id=p['network_id'], token='legacy',
                  device='Legacy', ieee='0x00124b0000000099', image_sha256='b'*64)
    with pytest.raises(RuntimeError, match='Legacy exclusive'):
        admit(p)
    assert locks.read_lock(base)['token'] == 'legacy'


def test_group_can_launch_without_static_peer_lists(tmp_path):
    members = [profile(tmp_path, n) for n in range(1, 4)]
    ap.validate_group(members)
    members[1]['network_id'] = 'different'
    with pytest.raises(ValueError, match='one coordinator'):
        ap.validate_group(members)


def test_failed_planning_does_not_prevent_other_worker(tmp_path, monkeypatch):
    site = {'parallel_ota_policy':'independent'}
    args = SimpleNamespace(device=None, to='same', release_authority=None)
    barrier = threading.Barrier(3)
    sent = []
    def plan(_site, one):
        barrier.wait(timeout=10)  # all plans started, regardless of failure
        if one.device == 'A':
            raise migration.Refused('not reachable')
        p = profile(tmp_path, 1 if one.device == 'B' else 2)
        return one, Path(p['workdir']), p, False
    monkeypatch.setattr(migration, 'planned_target', plan)
    monkeypatch.setattr(migration, 'cmd_publish', lambda *_a, **_kw: None)
    monkeypatch.setattr(migration, 'cmd_run', lambda _s, one, **_kw: sent.append(one.device) or 0)
    assert migration.cmd_independent_batch(site, args, [('A','same'),('B','same'),('C','same')]) == 2
    assert sorted(sent) == ['B','C']
