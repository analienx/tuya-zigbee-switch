"""Network-wide OTA ownership is independent of campaign workdirs."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'helper_scripts'))

from bseed_network_campaign_lock import (
    acquire,
    authority_path,
    read_lock,
    ownership_diagnosis,
    POSTFLASH_LEASE_SECONDS,
    POSTFLASH_WATCH_FIELD,
    release_accepted,
    release_software_verified,
    release_preflight_abort,
    release_reconciled,
    release_source_unchanged,
    require_profile_authority,
    resolve_retired_postflash,
    retire_idle_postflash,
    retired_postflash_path,
    role_recovery_window,
    update,
)


def profile(tmp_path, work_name):
    return {
        'workdir': str(tmp_path / work_name),
        'network_lock_dir': str(tmp_path / 'shared-network-authority'),
        'network_id': 'zigbee-pan-00124b0001abcdef',
        'network_lock_shared': True,
    }


def test_two_workdirs_and_targets_share_one_atomic_network_owner(tmp_path):
    first = profile(tmp_path, 'work-a')
    second = profile(tmp_path, 'work-b')
    path_a = require_profile_authority(first)
    path_b = require_profile_authority(second)
    assert path_a == path_b
    assert path_a != Path(first['workdir']) / 'ACTIVE_LOCK.json'

    acquire(path_a, network_id=first['network_id'], token='one',
            device='SocketA', ieee='0x00124b0000000001',
            image_sha256='a' * 64)
    with pytest.raises(RuntimeError, match='already has campaign ownership'):
        acquire(path_b, network_id=second['network_id'], token='two',
                device='SocketB', ieee='0x00124b0000000002',
                image_sha256='b' * 64)

    record = read_lock(path_a)
    assert record['token'] == 'one'
    assert record['device'] == 'SocketA'


@pytest.fixture
def pending_postflash(tmp_path):
    p = profile(tmp_path, 'work-a')
    p.update(device='SocketA', ieee='0x00124b0000000001', sha256='a' * 64)
    path = require_profile_authority(p)
    acquire(path, network_id=p['network_id'], token='one', device=p['device'],
            ieee=p['ieee'], image_sha256=p['sha256'])
    now = datetime.now(timezone.utc)
    completed = (now - timedelta(minutes=5)).isoformat()
    phase = 'ota_transfer_ok_postflash_unverified'
    update(path, 'one', phase, completed=completed)
    work = Path(p['workdir']) / 'ACTIVE_LOCK.json'
    work.parent.mkdir()
    record = {**p, 'phase': phase, 'token': 'one', 'completed': completed, 'network_lock': str(path),
              'response': {'status': 'ok', 'transaction': 'one', 'data': {'id': p['ieee']}}}
    work.write_text(json.dumps(record), encoding='utf-8')
    proof = {'observed_at': now.isoformat(), 'network_id': p['network_id'],
             'ieee': p['ieee'], 'ota_state': 'idle', 'permit_join': False,
             'network_ota_active': False, 'live_role': 'EndDevice'}
    return path, p, work, proof, now


@pytest.mark.parametrize('observed', [{'live_role': 'EndDevice'}, {'live_role': None, 'target_availability': 'offline'}])
def test_five_minute_retirement_releases_network_and_keeps_exact_device_hold(pending_postflash, observed):
    path, p, work, proof, now = pending_postflash
    kwargs = {'profile': p, 'work_path': work, 'token': 'one', 'proof': {**proof, **observed}}
    assert not retire_idle_postflash(path, now=now - timedelta(seconds=1), **kwargs)
    before = work.read_bytes()
    assert retire_idle_postflash(path, now=now, **kwargs)
    assert work.read_bytes() == before
    assert not path.exists()
    retired = retired_postflash_path(path, p['ieee'])
    assert read_lock(retired)['token'] == 'one'
    assert not retire_idle_postflash(path, now=now, **kwargs)
    with pytest.raises(RuntimeError, match='unverified retired'):
        acquire(path, network_id=p['network_id'], token='two', device=p['device'],
                ieee=p['ieee'], image_sha256=p['sha256'])
    acquire(path, network_id=p['network_id'], token='other', device='SocketB',
            ieee='0x00124b0000000002', image_sha256='b' * 64)
    resolve_retired_postflash(path, p['ieee'], 'one')
    assert not retired.exists()
    assert read_lock(path)['token'] == 'other'


@pytest.mark.parametrize('change', [{'ota_state': 'updating'}, {'permit_join': True},
                                    {'network_ota_active': True}, {'live_role': None}])
def test_retirement_requires_live_idle_network(pending_postflash, change):
    path, p, work, proof, now = pending_postflash
    with pytest.raises(ValueError, match='fresh, idle network'):
        retire_idle_postflash(path, profile=p, work_path=work, token='one',
                             proof={**proof, **change}, now=now)
    assert path.exists()


def test_never_retires_failed_or_unconfirmed_transport(pending_postflash):
    path, p, work, proof, now = pending_postflash
    update(path, 'one', 'update_timeout_or_unconfirmed')
    assert not retire_idle_postflash(path, profile=p, work_path=work,
                                     token='one', proof=proof, now=now)
    assert path.exists()


def test_watched_single_owner_recovery_blocks_retirement(pending_postflash):
    path, p, work, proof, now = pending_postflash
    update(path, 'one', 'ota_transfer_ok_postflash_unverified',
           **{POSTFLASH_WATCH_FIELD: POSTFLASH_LEASE_SECONDS})
    with role_recovery_window(p):
        assert not retire_idle_postflash(path, profile=p, work_path=work,
                                         token='one', proof=proof, now=now)
    assert retire_idle_postflash(path, profile=p, work_path=work,
                                 token='one', proof=proof, now=now)


def test_failed_or_unverified_campaign_retains_network_ownership(tmp_path):
    p = profile(tmp_path, 'work-a')
    path = require_profile_authority(p)
    acquire(path, network_id=p['network_id'], token='one',
            device='SocketA', ieee='0x00124b0000000001',
            image_sha256='a' * 64)

    for phase in ('ota_running', 'update_error',
                  'update_timeout_or_unconfirmed',
                  'ota_transfer_ok_postflash_unverified'):
        update(path, 'one', phase)
        with pytest.raises(RuntimeError):
            release_accepted(path, 'one')
        assert path.exists()

    update(path, 'one', 'postflash_accepted')
    assert release_accepted(path, 'one')
    assert not path.exists()


def test_installed_image_reconciled_has_its_own_nonacceptance_release(tmp_path):
    p = profile(tmp_path, 'work-a')
    path = require_profile_authority(p)
    acquire(path, network_id=p['network_id'], token='one',
            device='SocketA', ieee='0x00124b0000000001',
            image_sha256='a' * 64)
    with pytest.raises(RuntimeError):
        release_reconciled(path, 'one')
    update(path, 'one', 'installed_image_reconciled')
    with pytest.raises(RuntimeError):
        release_accepted(path, 'one')
    assert release_reconciled(path, 'one')
    assert not path.exists()


def test_source_unchanged_reconciled_has_its_own_release(tmp_path):
    p = profile(tmp_path, 'work-a')
    path = require_profile_authority(p)
    acquire(path, network_id=p['network_id'], token='one',
            device='SocketA', ieee='0x00124b0000000001',
            image_sha256='a' * 64)
    with pytest.raises(RuntimeError):
        release_source_unchanged(path, 'one')
    update(path, 'one', 'source_unchanged_reconciled')
    with pytest.raises(RuntimeError):
        release_accepted(path, 'one')
    assert release_source_unchanged(path, 'one')
    assert not path.exists()


def test_preflight_abort_is_only_nonacceptance_release(tmp_path):
    p = profile(tmp_path, 'work-a')
    path = require_profile_authority(p)
    acquire(path, network_id=p['network_id'], token='one',
            device='SocketA', ieee='0x00124b0000000001',
            image_sha256='a' * 64)
    with pytest.raises(RuntimeError):
        release_preflight_abort(path, 'one')
    update(path, 'one', 'preflight_abort')
    assert release_preflight_abort(path, 'one')
    assert not path.exists()


def test_authority_configuration_fails_closed(tmp_path):
    p = profile(tmp_path, 'work-a')
    for key in ('network_id', 'network_lock_dir'):
        bad = dict(p)
        bad.pop(key)
        with pytest.raises(ValueError):
            require_profile_authority(bad)
    bad = dict(p, network_lock_shared=False)
    with pytest.raises(ValueError, match='shared'):
        require_profile_authority(bad)
    bad = dict(p, network_lock_dir=p['workdir'])
    with pytest.raises(ValueError, match='independent'):
        require_profile_authority(bad)


def test_terminal_transport_is_not_hardware_acceptance_or_permission(tmp_path):
    p = profile(tmp_path, 'work-a')
    path = require_profile_authority(p)
    acquire(path, network_id=p['network_id'], token='one',
            device='SocketA', ieee='0x00124b0000000001',
            image_sha256='a' * 64)
    update(path, 'one', 'ota_transfer_ok_postflash_unverified')
    original = path.read_bytes()
    diagnosis = ownership_diagnosis(read_lock(path))
    assert diagnosis['network_ownership'] == 'held'
    assert diagnosis['transport_state'] == 'completed'
    assert diagnosis['hardware_acceptance'] == 'unverified'
    assert diagnosis['release_authorized'] is False
    assert diagnosis['next_step'] == 'review_terminalization_and_preserve_failed_acceptance'
    assert path.read_bytes() == original
    with pytest.raises(RuntimeError):
        release_accepted(path, 'one')


def test_diagnosis_never_releases_or_authorizes_unknown_states(tmp_path):
    p = profile(tmp_path, 'work-a')
    path = require_profile_authority(p)
    assert ownership_diagnosis(None)['network_ownership'] == 'unclaimed'
    acquire(path, network_id=p['network_id'], token='one',
            device='SocketA', ieee='0x00124b0000000001',
            image_sha256='a' * 64)
    for phase in ('ota_running', 'update_error', 'update_timeout_or_unconfirmed',
                  'postflash_candidate', 'postflash_accepted',
                  'source_unchanged_reconciled', 'unexpected'):
        update(path, 'one', phase)
        baseline = path.read_bytes()
        d = ownership_diagnosis(read_lock(path))
        assert d['network_ownership'] == 'held'
        assert d['release_authorized'] is False
        assert d['phase'] == phase
        assert path.read_bytes() == baseline


def test_software_verified_lease_uses_separate_no_hardware_acceptance_phase(tmp_path):
    p = profile(tmp_path, 'work-a')
    path = require_profile_authority(p)
    acquire(path, network_id=p['network_id'], token='one',
            device='SocketA', ieee='0x00124b0000000001', image_sha256='a' * 64)
    update(path, 'one', 'ota_transfer_ok_postflash_unverified')
    with pytest.raises(RuntimeError, match='may not release'):
        release_software_verified(path, 'one')
    update(path, 'one', 'postflash_candidate')
    with pytest.raises(RuntimeError, match='may not release'):
        release_software_verified(path, 'one')
    update(path, 'one', 'postflash_software_verified_network_released',
           hardware_acceptance=False, physical_acceptance=False)
    diagnosis = ownership_diagnosis(read_lock(path))
    assert diagnosis['hardware_acceptance'] == 'not_hardware_accepted'
    assert diagnosis['release_authorized'] is False
    with pytest.raises(RuntimeError):
        release_accepted(path, 'one')
    assert release_software_verified(path, 'one')
    assert not path.exists()
