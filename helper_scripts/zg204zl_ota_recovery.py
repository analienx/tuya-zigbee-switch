"""Read-only reconciliation of an interrupted ZG-204ZL OTA.

A successful live read of the target image closes the campaign; a source
read alone never permits replay. Require a transaction-correlated terminal
error (or a fresh inactive OTA observation), a quiet observation window and
the exact same lease. This module does not publish an OTA update.
"""
import json
import os
import time
from pathlib import Path

from bseed_network_campaign_lock import (
    read_lock, update, now_iso, release_accepted, release_source_unchanged,
)
from zg204zl_z2m_refresh import basic_request, select_target, verify_live_identity, MODEL

ACTIVE = frozenset(('updating', 'scheduled', 'scheduled_downgrade'))
INACTIVE = frozenset(('idle', 'available'))
RECONCILABLE = frozenset(('update_error', 'update_timeout_or_unconfirmed',
                         'ota_running', 'ota_transfer_ok_postflash_unverified'))


def atomic(path, value):
    path = Path(path)
    tmp = path.with_name(path.name + '.' + str(os.getpid()) + '.tmp')
    tmp.write_text(json.dumps(value, indent=2) + '\n', encoding='utf8')
    tmp.replace(path)


def exact_owner(profile, authority, receipt):
    owner = read_lock(authority)
    expected = (profile['device'], profile['ieee'], profile['sha256'])
    if (receipt.get('device'), receipt.get('ieee'), receipt.get('sha256')) != expected:
        raise ValueError('Recovery receipt identity differs')
    if not owner or (owner.get('device'), owner.get('ieee'),
                     owner.get('image_sha256')) != expected:
        raise ValueError('Recovery lease identity differs')
    if (not receipt.get('token') or owner.get('token') != receipt['token'] or
            owner.get('phase') != receipt.get('phase') or
            Path(receipt['network_lock']).resolve() != Path(authority).resolve() or
            owner.get('network_id') != profile['network_id']):
        raise ValueError('Recovery lease token, phase or coordinator differs')
    return owner


def terminal_error(receipt):
    reply = receipt.get('response') or {}
    # Older runner's transaction equals lease token. New attempts may record
    # a separate exact transaction. A timeout is not terminal evidence.
    expected = receipt.get('flash_transaction', receipt.get('token'))
    target = (reply.get('data') or {}).get('id')
    return (receipt.get('phase') == 'update_error' and
            reply.get('transaction') == expected and reply.get('status') == 'error' and
            target in (None, receipt.get('ieee')))


def reconcile(bridge, profile, receipt, authority, *, quiet_seconds=45,
              clock=time.monotonic):
    """Call only after the previous writer has stopped.

    Return 'installed', 'source', or 'pending'. Never convert a completed
    transfer into a new flash. Never treat silence or a retained idle alone
    as proof that an unknown transport stopped.
    """
    exact_owner(profile, authority, receipt)
    if receipt['phase'] not in RECONCILABLE:
        raise ValueError('Campaign is not eligible for recovery')
    deadline = clock() + 12
    while bridge.info is None:
        bridge.next_message(deadline)
    if ((bridge.info.get('coordinator') or {}).get('ieee_address') != profile['network_id']
            or bridge.info.get('permit_join') is not False):
        raise ValueError('Recovery coordinator or join state differs')
    target = select_target(bridge.inventory, profile['ieee'])
    if (target.get('friendly_name'), target.get('model_id')) != (profile['device'], MODEL):
        raise ValueError('Recovery target identity differs')
    name = profile['device']
    seen_idle = False
    seen_active = False
    deadline = clock() + quiet_seconds
    while clock() < deadline:
        try:
            topic, body, retained = bridge.next_message(deadline)
        except TimeoutError:
            break
        if topic == 'device/' + name and isinstance(body, dict):
            state = (body.get('update') or {}).get('state')
            if state in ACTIVE:
                seen_active = True
            if not retained and state in INACTIVE:
                seen_idle = True
    if seen_active or (bridge.updates.get(name) or {}).get('state') in ACTIVE:
        return 'pending'
    target = select_target(bridge.inventory, profile['ieee'])
    address = target['network_address']
    try:
        basic = bridge.request('action', basic_request(profile['ieee'], address, 6000), 9)
    except TimeoutError:
        return 'pending'
    if basic.get('status') != 'ok':
        return 'pending'
    if (bridge.updates.get(name) or {}).get('state') in ACTIVE:
        return 'pending'
    try:
        verify_live_identity(basic, address, expected_build=profile['postflash_build'])
        installed = True
    except RuntimeError:
        # A third version or malformed response cannot authorize replay.
        verify_live_identity(basic, address, expected_build=profile['preflash_build'])
        installed = False
    if not installed and (receipt['phase'] == 'ota_transfer_ok_postflash_unverified'
                          or not (terminal_error(receipt) or seen_idle)):
        return 'pending'
    exact_owner(profile, authority, receipt)
    phase = 'postflash_accepted' if installed else 'source_unchanged_reconciled'
    record = dict(receipt, phase=phase, reconciled_at=now_iso(),
                  live_basic=basic, verified_build=(profile['postflash_build'] if installed
                                                   else profile['preflash_build']),
                  acceptance_scope='live_boot' if installed else 'source_unchanged',
                  hardware_qualification=False)
    work = Path(profile['workdir'])
    atomic(work / 'RECOVERY_EVIDENCE.json', record)
    atomic(work / 'ACTIVE_LOCK.json', record)
    update(authority, receipt['token'], phase, reconciled_at=record['reconciled_at'])
    (release_accepted if installed else release_source_unchanged)(authority, receipt['token'])
    return 'installed' if installed else 'source'
