"""Regression tests: unlimited logical ownership, finite optional limits, and pacing."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
import bseed_network_campaign_lock as locks


def profile(tmp_path, n, limit=0):
    return dict(device=f'Device{n}', ieee=f'0x00124b000000{n:04x}',
                workdir=str(tmp_path / f'device-{n}'),
                network_lock_dir=str(tmp_path / 'authority'),
                network_id='pan', network_lock_shared=True,
                preflash_role='EndDevice', postflash_role='EndDevice',
                parallel_ota_policy='independent', parallel_ota_max=limit,
                source_rejoin_strategy='none', allow_join_all_fallback=False,
                block_bytes=48, response_delay_ms=2400)


def admit(p, token=None):
    path = locks.require_profile_authority(p)
    record = locks.acquire(path, network_id=p['network_id'],
                           token=token or p['device'], device=p['device'],
                           ieee=p['ieee'], image_sha256='a'*64,
                           work_lock_path=Path(p['workdir'])/'ACTIVE_LOCK.json',
                           parallel_ota_max=p['parallel_ota_max'],
                           parallel_ota_policy=p['parallel_ota_policy'])
    return path, record


def test_unlimited_atomic_admission_and_duplicate_exclusion(tmp_path):
    profiles = [profile(tmp_path, n) for n in range(1, 13)]
    barrier = threading.Barrier(len(profiles))
    def attempt(p):
        barrier.wait(timeout=15)
        return admit(p)
    with ThreadPoolExecutor(max_workers=len(profiles)) as pool:
        results = list(pool.map(attempt, profiles))
    assert sorted(r['active_slots_at_admission'] for _, r in results) == list(range(1, 13))
    assert all(path.exists() and r['parallel_ota_max'] == 0 for path, r in results)
    locks.update(results[0][0], profiles[0]['device'], 'update_timeout_or_unconfirmed')
    extra = profile(tmp_path, 13)
    assert len(locks.independent_peer_ieees(extra)) == 12
    admit(extra)
    with pytest.raises(RuntimeError, match='Target IEEE already'):
        admit(profiles[0], 'another-transaction')


def test_mixed_independent_finite_and_unlimited_limits(tmp_path):
    first = profile(tmp_path, 1, 6)
    path, _ = admit(first)
    for n in range(2, 7):
        admit(profile(tmp_path, n))
    with pytest.raises(RuntimeError, match='slots are occupied'):
        admit(profile(tmp_path, 7))
    locks.update(path, first['device'], 'ota_transfer_ok_postflash_unverified')
    admit(profile(tmp_path, 7))
    assert path.exists()
    with pytest.raises(RuntimeError, match='Target IEEE already'):
        admit(first, 'duplicate')


@pytest.mark.parametrize('bad', [True, False, None, -1, 1, 2, '0', 3.0])
def test_invalid_independent_limits_rejected(tmp_path, bad):
    with pytest.raises(ValueError):
        locks.require_profile_authority(profile(tmp_path, 1, bad))
    with pytest.raises(ValueError):
        locks.fleet_slot_limit({'parallel_ota_max': bad})


def test_default_and_pacing(tmp_path):
    p = profile(tmp_path, 1)
    assert locks.configure_independent_profile(p, {'parallel_ota_policy':'independent'})
    assert p['parallel_ota_max'] == 10
    assert p['response_delay_ms'] == 6000
    assert locks.fleet_worker_count(locks.fleet_slot_limit({}), 100) == 10
    assert locks.fleet_worker_count(0, 100) == 100
    assert locks.fleet_worker_count(8, 100) == 8
    assert locks.fleet_response_delay_ms(0, 1) == 1800
    assert locks.fleet_response_delay_ms(1800, 8) == 4800
    assert locks.fleet_response_delay_ms(2400, 100) == 10000
    assert locks.fleet_response_delay_ms(9000, 2) == 9000
    with pytest.raises(ValueError):
        locks.fleet_response_delay_ms(10001)
    assert locks.require_profile_authority(p).name.endswith('.slot-'+p['ieee']+'.json')
    p['source_rejoin_strategy'] = 'auto'
    with pytest.raises(ValueError, match='source-rejoin'):
        locks.require_profile_authority(p)


def test_explicit_and_independent_policies_remain_separate(tmp_path):
    p = profile(tmp_path, 1)
    p['parallel_ota_policy'] = 'explicit'
    with pytest.raises(ValueError):
        locks.require_profile_authority(p)
    p['parallel_ota_policy'] = 'independent'
    p['postflash_role'] = 'Router'
    with pytest.raises(ValueError, match='same-role'):
        locks.require_profile_authority(p)


def test_pir_unlimited_batch_starts_all_workers(tmp_path):
    import json
    from zg204zl_targeted_ota import run_many
    site = tmp_path / 'site.json'
    site.write_text(json.dumps({'parallel_ota_policy':'independent','parallel_ota_max':0}))
    profiles = [tmp_path / f'profile-{n}.json' for n in range(12)]
    ieees = [f'0x00124b000000{n:04x}' for n in range(12)]
    barrier = threading.Barrier(12)
    def runner(_site, path, ieee):
        barrier.wait(timeout=15)
        if path == profiles[0]:
            raise RuntimeError('sensor asleep')
    result = run_many(site, profiles, ieees, runner=runner)
    assert sum(r['status']=='verified' for r in result) == 11
    assert next(r for r in result if r['ieee']==ieees[0])['status'] == 'failed'


def test_pir_bounded_worker_pool_accepts_more_targets_than_limit(tmp_path):
    import json
    from zg204zl_targeted_ota import run_many
    site = tmp_path / 'site.json'
    site.write_text(json.dumps({'parallel_ota_policy':'independent','parallel_ota_max':3}))
    profiles = [tmp_path / f'p-{n}.json' for n in range(9)]
    ieees = [f'0x00124b000000{n:04x}' for n in range(9)]
    lock = threading.Lock()
    barrier = threading.Barrier(3)
    active = maximum = 0
    def runner(*_args):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        barrier.wait(timeout=15)
        with lock:
            active -= 1
    result = run_many(site, profiles, ieees, runner=runner)
    assert maximum == 3
    assert len(result) == 9 and all(r['status']=='verified' for r in result)


def test_default_ten_slot_pool_refills_without_losing_ownership(tmp_path):
    site = {'parallel_ota_policy':'independent'}
    profiles = [profile(tmp_path, n) for n in range(1, 12)]
    for i, p in enumerate(profiles):
        p['device'] = ('PIR' if i < 5 else 'BSEED') + str(i)
        assert locks.configure_independent_profile(p, site)
    barrier = threading.Barrier(11)
    def attempt(p):
        barrier.wait(timeout=15)
        try:
            return p, admit(p)
        except RuntimeError as error:
            assert 'slots are occupied' in str(error)
            return p, None
    with ThreadPoolExecutor(max_workers=11) as pool:
        results = list(pool.map(attempt, profiles))
    occupied = [(p, r) for p, r in results if r is not None]
    waiting = [p for p, r in results if r is None]
    assert len(occupied) == 10 and len(waiting) == 1
    assert sorted(r[1]['active_slots_at_admission'] for _, r in occupied) == list(range(1, 11))
    finished, (path, _) = occupied[0]
    locks.update(path, finished['device'], 'ota_transfer_ok_postflash_unverified')
    _, record = admit(waiting[0])
    assert record['active_slots_at_admission'] == 10
    assert path.exists()
    with pytest.raises(RuntimeError, match='Target IEEE already'):
        admit(finished, 'duplicate')
