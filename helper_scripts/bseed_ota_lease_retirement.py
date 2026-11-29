"""Retire an idle shared OTA lease after five minutes of pending postflash verification."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from bseed_network_campaign_lock import (PENDING_POSTFLASH, POSTFLASH_LEASE_SECONDS,
                                         read_lock, retire_idle_postflash)


ROOT = Path(__file__).resolve().parents[1]
POLL_SECONDS = 15
MAX_WATCH_SECONDS = 1800
WORKERS = {
    'bseed_ota_campaign.py', 'bseed_targeted_z2m_ota.py',
    'bseed_ota_resume_supervisor.py', 'bseed_z2m_postota_reinterview.py',
    'bseed_z2m_metadata_refresh.py', 'bseed_z2m_rejoin_window.py',
    'bseed_pm_provision.py', 'bseed_z2m_postflash_verify.py',
}


def start(profile, token):
    from bseed_ota_campaign import network_lock_path
    path = network_lock_path(profile, required=True)
    work = Path(profile['workdir'])
    options = {'stdin': subprocess.DEVNULL, 'stderr': subprocess.STDOUT, 'cwd': ROOT}
    if os.name == 'nt':
        options['creationflags'] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options['start_new_session'] = True
    with (work / f'POSTFLASH_LEASE_WATCH_{token}.log').open('a', encoding='utf-8') as log:
        worker = subprocess.Popen(
            [sys.executable, '-u', __file__, '--profile', profile['_profile_path'], '--token', token],
            stdout=log, **options)
    return {'pid': worker.pid, 'authority': path.name, 'deadline_seconds': POSTFLASH_LEASE_SECONDS}


def verification_busy(profile):
    import psutil

    directory = os.path.normcase(str(Path(profile['workdir']).resolve()))
    for process in psutil.process_iter(['cmdline']):
        argv = process.info.get('cmdline') or []
        # Bound to this exact work directory. Long-running queues and other
        # devices are covered separately by the coordinator and MQTT checks.
        if any(Path(word).name in WORKERS for word in argv) and any(
                directory in os.path.normcase(word) for word in argv):
            return True
    return False


def observe_idle(profile):
    from bseed_z2m_device_state import Bridge, target_entry
    from bseed_zdo_live import parse_node_descriptor

    class OtaBridge(Bridge):
        online = None
        availability = None

        def __init__(self, *args):
            super().__init__(*args)
            self.updates = {}

        def on_connect(self, client, user, flags, reason, properties):
            if not reason.is_failure:
                client.subscribe([(self.base + '/+', 1), (self.base + '/bridge/state', 1),
                                  (self.base + '/' + profile['device'] + '/availability', 1)])
            super().on_connect(client, user, flags, reason, properties)

        def on_message(self, client, user, message):
            topic = message.topic.removeprefix(self.base + '/')
            if topic == profile['device'] + '/availability':
                try:
                    availability = json.loads(message.payload)
                except (ValueError, UnicodeDecodeError):
                    availability = None
                self.availability = availability.get('state') if isinstance(availability, dict) else availability
            if '/' not in topic or topic == 'bridge/state':
                try:
                    value = json.loads(message.payload)
                except (ValueError, UnicodeDecodeError):
                    return
                if topic == 'bridge/state':
                    self.online = value.get('state') if isinstance(value, dict) else value
                elif isinstance(value, dict) and isinstance(value.get('update'), dict):
                    self.updates[topic] = value['update']
                self.wake.set()
            super().on_message(client, user, message)

        def on_disconnect(self, *_):
            self.online = None

    bridge = OtaBridge(profile['mqtt_config'], profile['broker'])
    bridge.client.on_disconnect = bridge.on_disconnect
    try:
        bridge.start()
        bridge.wait_for(lambda: bridge.online is not None and profile['device'] in bridge.updates,
                        10, 'Bridge and target OTA state are required for lease retirement')
        target = target_entry(bridge.inventory, profile['ieee'], profile['device'])
        address = target['network_address']
        live_role = None
        try:
            result = bridge.request('action', {'action': 'raw', 'params': {
                'ieee_address': profile['ieee'], 'network_address': address,
                'profile_id': 0, 'cluster_key': 2, 'zdo_params': [address],
                'disable_response': False}}, 24)
            live_role = parse_node_descriptor(result, address)['role']
        except (TimeoutError, ValueError):
            if bridge.availability != 'offline':
                raise
        time.sleep(3)  # Allow retained peer OTA states to settle before sampling.
        info = bridge.info
        coordinator = (info.get('coordinator') or {}).get('ieee_address')
        if bridge.online != 'online' or coordinator != profile['network_id']:
            raise ValueError('Expected coordinator is unavailable')
        updates = list(bridge.updates.values()) + [row['update'] for row in bridge.inventory
                                                   if isinstance(row.get('update'), dict)]
        return {'observed_at': datetime.now(timezone.utc).isoformat(), 'network_id': coordinator,
                'ieee': profile['ieee'], 'ota_state': bridge.updates[profile['device']].get('state'),
                'permit_join': info.get('permit_join'),
                'network_ota_active': any(row.get('state') in ('updating', 'scheduled') for row in updates),
                'live_role': live_role, 'target_availability': bridge.availability,
                'inventory_role': target.get('type'),
                'inventory_build': target.get('software_build_id')}
    finally:
        bridge.stop()


def watch(profile, token):
    from bseed_ota_campaign import network_lock_path

    path = network_lock_path(profile, required=True)
    work = Path(profile['workdir']) / 'ACTIVE_LOCK.json'
    until = time.monotonic() + MAX_WATCH_SECONDS
    while time.monotonic() < until:
        owner = read_lock(path)
        if owner is None or owner.get('token') != token or owner.get('phase') not in PENDING_POSTFLASH:
            return
        completed = datetime.fromisoformat(owner['completed'])
        age = (datetime.now(timezone.utc) - completed).total_seconds()
        if age < POSTFLASH_LEASE_SECONDS:
            time.sleep(min(POLL_SECONDS, POSTFLASH_LEASE_SECONDS - age))
            continue
        if not verification_busy(profile):
            try:
                proof = observe_idle(profile)
                idle = (proof['ota_state'], proof['permit_join'], proof['network_ota_active']) == (
                    'idle', False, False)
                if idle and not verification_busy(profile) and retire_idle_postflash(
                        path, profile=profile, work_path=work, token=token, proof=proof):
                    print('POSTFLASH_LEASE_RETIRED_UNVERIFIED', flush=True)
                    return
                if not idle:
                    print('POSTFLASH_LEASE_HELD_FOR_ACTIVE_OR_UNKNOWN_NETWORK', flush=True)
            except (OSError, ValueError, RuntimeError, TimeoutError) as error:
                print('POSTFLASH_LEASE_HELD', type(error).__name__, str(error), flush=True)
        time.sleep(POLL_SECONDS)
    print('POSTFLASH_LEASE_WATCH_EXPIRED_WITHOUT_SAFE_RETIREMENT', flush=True)


def main():
    from bseed_ota_campaign import load_profile

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', required=True)
    parser.add_argument('--token', required=True)
    args = parser.parse_args()
    watch(load_profile(args.profile), args.token)


if __name__ == '__main__':
    main()
