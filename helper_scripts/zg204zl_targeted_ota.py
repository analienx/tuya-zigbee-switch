"""Run independent same-image-type ZG-204ZL OTAs using private profiles."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from bseed_canary import HaPublisher, outside_repo, write_once
from bseed_network_campaign_lock import (
    acquire, now_iso, release_accepted, update, read_lock,
    configure_independent_profile, independent_policy, independent_peer_ieees,
    fleet_slot_limit, fleet_worker_count, fleet_response_delay_ms,
)
from bseed_ota_campaign import network_lock_path
from bseed_targeted_z2m_ota import update_payload, verify_image, unexpected_active_updates, write_live_status
from zg204zl_ota_retry import OtaTargetAsleep, qualify, discover_offer_source, source_build, transient_nonresponse
from zg204zl_ota_recovery import reconcile, atomic
from zg204zl_z2m_refresh import (
    Bridge, BridgeUnavailable, MODEL, basic_request, select_target, verify_live_identity,
)

CHECK = 'device/ota_update/check'
FLASH = 'device/ota_update/update'
ACTIVE = {'updating', 'scheduled', 'scheduled_downgrade'}
SUPPORTED_OTA = (0x1141, 0x0232)


class OtaBridge(Bridge):
    def __init__(self, path, target):
        super().__init__(path)
        self.target = target
        self.info = None
        self.updates = {}
        self.sensor_state = {}
        self.progress = -1
        self.receipt = None
        self.work = None

    def _connect(self, client, user_data, flags, reason, properties):
        if reason.is_failure:
            return super()._connect(client, user_data, flags, reason, properties)
        topics = ('bridge/state', 'bridge/devices', 'bridge/info',
                  'bridge/response/action', f'bridge/response/{CHECK}',
                  f'bridge/response/{FLASH}', '+')
        client.subscribe([(f'{self.base}/{topic}', 1) for topic in topics])

    def _message(self, client, user_data, message):
        topic = message.topic.removeprefix(self.base + '/')
        if topic.startswith('bridge/'):
            return super()._message(client, user_data, message)
        try:
            value = json.loads(message.payload)
        except (ValueError, UnicodeDecodeError):
            return
        if isinstance(value, dict) and (topic == self.target or 'update' in value):
            self.events.put((f'device/{topic}', value, message.retain))

    def next_message(self, deadline):
        topic, body, retained = super().next_message(deadline)
        if topic == 'info':
            self.info = body
        if topic.startswith('device/'):
            name = topic.removeprefix('device/')
            ota = body.get('update')
            if isinstance(ota, dict):
                self.updates[name] = ota
            if name == self.target:
                self.sensor_state.update(body)
                if (not retained and self.receipt and self.receipt.get('phase') == 'ota_running'
                        and isinstance(ota, dict) and ota.get('state') == 'updating'):
                    write_live_status(self.work, device=self.target, ieee=self.receipt['ieee'],
                                      token=self.receipt['token'], phase='ota_running', update=ota)
                progress = None if retained or not isinstance(ota, dict) else ota.get('progress')
                if isinstance(progress, (int, float)) and int(progress) // 10 > self.progress:
                    self.progress = int(progress) // 10
                    print(f'OTA progress {progress:.1f}%', flush=True)
        return topic, body, retained

    def observe_network(self, network_id, profile):
        deadline = time.monotonic() + 8
        while self.info is None:
            self.next_message(deadline)
        deadline = time.monotonic() + 2
        while True:
            try:
                self.next_message(deadline)
            except TimeoutError:
                break
        if ((self.info.get('coordinator') or {}).get('ieee_address') != network_id
                or self.info.get('permit_join') is not False):
            raise RuntimeError('Coordinator identity or closed joining could not be verified')
        active = {name for name, state in self.updates.items() if state.get('state') in ACTIVE}
        active |= {d.get('friendly_name') or d.get('ieee_address') for d in self.inventory
                   if (d.get('update') or {}).get('state') in ACTIVE}
        allowed = independent_peer_ieees(profile) if independent_policy(profile) else []
        if unexpected_active_updates(active, self.inventory, allowed, profile['ieee']):
            raise RuntimeError('An unowned, duplicate or scheduled OTA conflicts with this campaign')
        if any(state.get('state') in ('scheduled', 'scheduled_downgrade')
               for state in [*self.updates.values(), *(d.get('update') or {} for d in self.inventory)]):
            raise RuntimeError('Unmanaged scheduled OTA conflicts with this campaign')

    def request_ota(self, path, payload, token, timeout):
        sent = self.client.publish(f'{self.base}/bridge/request/{path}',
                                   json.dumps(dict(payload, transaction=token)),
                                   qos=1, retain=False)
        sent.wait_for_publish(5)
        if not sent.is_published():
            raise TimeoutError('Broker acknowledgement is unconfirmed')
        deadline = time.monotonic() + timeout
        while True:
            topic, reply, retained = self.next_message(deadline)
            if topic == f'response/{path}' and not retained and reply.get('transaction') == token:
                return reply


def build_version(build):
    if not isinstance(build, str) or not re.fullmatch(r'3001-[0-9a-f]{4}', build):
        raise ValueError('Expected a native ZG-204ZL software build ID')
    return (int(build[5:], 16) << 16) | 0x3001


def ota_result(reply, ieee, source, destination):
    data = reply.get('data') or {}
    return (reply.get('status') == 'ok' and data.get('id') == ieee
            and (data.get('from') or {}).get('file_version') == source
            and (data.get('to') or {}).get('file_version') == destination)


def matching_candidate_offer(reply, ieee, url):
    offer = reply.get('data') or {}
    return (reply.get('status') == 'ok' and offer.get('id') == ieee
            and offer.get('update_available') is True and offer.get('source') == url
            and offer.get('downgrade') is not True)


def matching_offer(reply, ieee, url, installed, source):
    return matching_candidate_offer(reply, ieee, url) and installed == source


def read_profile(site_path, profile_path):
    site = json.loads(outside_repo(site_path, 'site').read_text(encoding='utf8'))
    profile = json.loads(outside_repo(profile_path, 'profile').read_text(encoding='utf8'))
    manifest = json.loads(outside_repo(profile['manifest'], 'manifest').read_text(encoding='utf8'))
    if (manifest.get('board'), manifest.get('chip')) != ('ZG-204ZL-3.0', 'TLSR8258F512ET32'):
        raise ValueError('Expected the hosted manifest for the ZG-204ZL-3.0 target board')
    destination = build_version(profile['postflash_build'])
    source = None  # resolved from the target-specific live offer, not historical metadata
    ota_type = int(manifest['manufacturer_code'], 0), int(manifest['image_type'], 0)
    if (ota_type != SUPPORTED_OTA
            or int(manifest['file_version'], 0) != destination or
            manifest['ota']['sha256'] != profile['sha256']):
        raise ValueError('Expected a sealed forward OTA of the same sensor image type')
    if not re.fullmatch(r'[A-Za-z0-9_-]+', profile['device']):
        raise ValueError('Expected a simple Zigbee2MQTT device name')
    work = outside_repo(profile['workdir'], 'workdir')
    image = outside_repo(profile['image'], 'image')
    data = image.read_bytes()
    if (len(data), hashlib.sha256(data).hexdigest(),
            hashlib.sha256(data[62:]).hexdigest()) != (
                manifest['ota']['bytes'], profile['sha256'], manifest['native']['sha256']):
        raise ValueError('Local image does not match the hosted OTA and native digests')
    profile.update(network_id=site['network_id'], network_lock_dir=site['network_lock_dir'],
                   network_lock_shared=True, image=str(image), index_output=str(work / 'index.json'))
    profile.update(preflash_role='EndDevice', postflash_role='EndDevice',
                   block_bytes=48, response_delay_ms=1800)
    configure_independent_profile(profile, site)
    return site, profile, data, source, destination


def campaign_locks(roots):
    paths = {outside_repo(root, 'lock search root') for root in roots}
    paths = sorted(path for path in paths if path.is_dir() and not (set(path.parents) & paths))
    rg = shutil.which('rg')
    if rg and paths:
        result = subprocess.run(
            [rg, '--files', '--hidden', '--no-ignore', '-g', 'ACTIVE_LOCK.json', '--', *paths],
            capture_output=True, encoding='utf8', timeout=60, check=False,
        )
        if result.returncode not in (0, 1):
            raise RuntimeError('Could not inspect every prior OTA lock directory')
        yield from map(Path, result.stdout.splitlines())
        return

    def failed(error):
        raise error

    for path in paths:
        for directory, dirs, filenames in os.walk(path, onerror=failed, followlinks=False):
            isjunction = getattr(os.path, 'isjunction', lambda _p: False)
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(directory, d))
                       and not isjunction(os.path.join(directory, d))]
            if 'ACTIVE_LOCK.json' in filenames:
                yield Path(directory) / 'ACTIVE_LOCK.json'


def ensure_no_prior_target_lock(site, profile):
    roots = [site['campaign_root'], *site.get('lock_search_roots', []), profile['workdir']]
    if profile.get('supervisor_root'):
        roots.append(profile['supervisor_root'])
    for lock in campaign_locks(roots):
        record = json.loads(lock.read_text(encoding='utf8'))
        if record.get('ieee') == profile['ieee'] or record.get('device') == profile['device']:
            if record.get('phase') not in ('postflash_accepted', 'preflight_abort',
                                            'source_unchanged_reconciled'):
                raise RuntimeError('A previous campaign still holds this target')


class RetryableQualification(RuntimeError):
    """The read-only query ended without a usable result; no transfer was sent."""


def verify_published_image(args, *, sleep=time.sleep):
    for delay in (2, 5, None):
        try:
            return verify_image(args)
        except TimeoutError as error:
            if delay is None:
                raise RetryableQualification('Timed out fetching the staged OTA image') from error
            sleep(delay)


def run(site_path, profile_path, confirm_ieee):
    site, profile, image, source, destination = read_profile(site_path, profile_path)
    ieee, device = profile['ieee'], profile['device']
    if confirm_ieee != ieee or not re.fullmatch(r'0x[0-9a-f]{16}', ieee):
        raise ValueError('Exact target IEEE confirmation required')
    ensure_no_prior_target_lock(site, profile)
    work = Path(profile['workdir'])
    authority = network_lock_path(profile, required=True)
    if authority.exists():
        raise RuntimeError('The coordinator has an existing OTA owner')
    token = 'zg204zl-ota-' + uuid.uuid4().hex
    # Keep the offer scoped to this request. Do not configure a global index.
    publish = {**profile, 'postflash_build': profile['postflash_build'] + '-' + token[-12:]}
    folder = f'{device}-{publish["postflash_build"]}'
    root = site['publish']['url_base'].rstrip('/') + '/' + folder
    if urlsplit(root).scheme not in ('http', 'https'):
        raise ValueError('Expected the private site HTTP publisher')
    url = root + '/firmware.ota'
    lock = work / 'ACTIVE_LOCK.json'
    receipt = {'device': device, 'ieee': ieee, 'sha256': profile['sha256'],
               'token': token, 'network_lock': str(authority), 'image_url': url}

    def record(phase, **evidence):
        receipt.update(phase=phase, updated_at=now_iso(), **evidence)
        temp = work / (token + '.tmp')
        temp.write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf8')
        temp.replace(lock)
        update(authority, token, phase, **evidence)

    with OtaBridge(site_path, device) as bridge, HaPublisher(site, publish) as publisher:
        bridge.start()
        bridge.work, bridge.receipt = work, receipt
        bridge.observe_network(site['network_id'], profile)
        target = select_target(bridge.inventory, ieee)
        if ((target.get('friendly_name'), target.get('model_id'),
             target.get('interview_state')) != (device, MODEL, 'SUCCESSFUL') or
                'genOta' not in target.get('endpoints', {}).get('1', {}).get('clusters', {}).get('output', [])):
            raise ValueError('Live source device identity or OTA endpoint differs from the profile')

        publisher.upload_image()
        verify_published_image(SimpleNamespace(image=profile['image'], native_image=None,
                               sha256=profile['sha256'], url=url, file_version=destination,
                               manufacturer_code=SUPPORTED_OTA[0], image_type=SUPPORTED_OTA[1]))
        entry = dict(manufacturerCode=SUPPORTED_OTA[0], imageType=SUPPORTED_OTA[1],
                     fileVersion=destination, modelId=MODEL, manufacturerName=['Sonoff'],
                     fileSize=len(image), sha512=hashlib.sha512(image).hexdigest(), url=url)
        work.mkdir(parents=True, exist_ok=True)
        write_once(Path(profile['index_output']), (json.dumps([entry], indent=2) + '\n').encode())
        publisher.upload_index()
        def probe():
            address = select_target(bridge.inventory, ieee)['network_address']
            try:
                reply = bridge.request('action', basic_request(ieee, address, 6000), 9)
            except TimeoutError:
                return False
            body = reply.get('data') or {}
            return (reply.get('status') == 'ok' and
                    (body.get('address'), body.get('endpoint'), body.get('clusterID')) == (address, 1, 0))

        def save_attempt(attempt, reply):
            write_once(work / ('CHECK_ATTEMPT_' + str(attempt) + '.json'),
                       (json.dumps(reply, indent=2) + '\n').encode())

        try:
            check = qualify(bridge, target=device, ieee=ieee, index_url=root + '/index.json',
                            token=token, probe=probe, save=save_attempt, require_probe=True,
                            attempts=profile.get('check_attempts', 12),
                            budget_seconds=profile.get('check_budget_seconds', 1800))
        except OtaTargetAsleep as error:
            raise RetryableQualification(str(error)) from error
        if transient_nonresponse(check):
            raise RetryableQualification('Device did not respond within the qualification budget')
        if not matching_candidate_offer(check, ieee, url):
            raise RuntimeError('The device did not confirm the exact expected OTA offer')
        source = discover_offer_source(bridge, device, url, destination)
        if source is None:
            raise RetryableQualification('Exact offer arrived but matching OTA state was not published')
        profile['preflash_build'] = source_build(source, destination)
        original = json.loads(Path(profile_path).read_text(encoding='utf8'))
        original['preflash_build'] = profile['preflash_build']
        atomic(Path(profile_path), original)
        atomic(work / 'SOURCE_EVIDENCE.json', {'build':profile['preflash_build'],
               'file_version':source,'offer':check,'update':bridge.updates[device]})
        print('Live source selected '+profile['preflash_build'], flush=True)
        write_once(work / 'LAST_CHECK.json', (json.dumps(check, indent=2) + '\n').encode())
        bridge.observe_network(site['network_id'], profile)
        admission = acquire(authority, network_id=site['network_id'], token=token, device=device,
                ieee=ieee, image_sha256=profile['sha256'],
                parallel_ota_max=profile.get('parallel_ota_max', 1),
                parallel_ota_policy=profile.get('parallel_ota_policy', 'explicit'),
                work_lock_path=lock)
        record('ota_running')
        print(f'Started one OTA for {device}', flush=True)
        try:
            parallel = independent_policy(profile)
            delay = fleet_response_delay_ms(profile['response_delay_ms'], admission['active_slots_at_admission']) if parallel else None
            payload = update_payload(ieee, root + '/index.json', token, profile['block_bytes'],
                                     response_delay_ms=delay,
                                     request_timeout_ms=1800000 if parallel else 600000)
            reply = bridge.request_ota(FLASH, payload, token, 14400 if parallel else 1800)
        except (TimeoutError, RuntimeError) as error:
            record('update_timeout_or_unconfirmed', error=str(error))
            # Zigbee2MQTT may still own the transfer after the observer times out.
            publisher.created = False
            raise
        if not ota_result(reply, ieee, source, destination):
            record('update_error', response=reply)
            publisher.created = False  # keep exact candidate available until reconciliation
            raise RuntimeError('OTA did not return the exact expected completed transfer')
        record('ota_transfer_ok_postflash_unverified', response=reply)
        publisher.created = False
        print('Transfer complete. Checking the running firmware.', flush=True)
        deadline = time.monotonic() + 180
        while time.monotonic() + 9 < deadline:
            address = select_target(bridge.inventory, ieee)['network_address']
            try:
                basic = bridge.request('action', basic_request(ieee, address, 6000), 9)
                verify_live_identity(basic, address, expected_build=profile['postflash_build'])
            except BridgeUnavailable:
                raise
            except (TimeoutError, RuntimeError):
                continue
            record('postflash_accepted', live_basic=basic, verified_build=profile['postflash_build'],
                   acceptance_scope='live_boot', hardware_qualification=False)
            release_accepted(authority, token)
            publisher.created = True
            print(f'Live firmware verified: {device} {profile["postflash_build"]}', flush=True)
            return
        raise TimeoutError('Transfer completed but live firmware verification is still pending')


def supervise(site_path, profile_path, confirm_ieee, *, max_attempts=8,
              recovery_seconds=3600, sleep=time.sleep, clock=time.monotonic):
    """Retry independently after a stopped attempt, never replay a live OTA.

    A campaign owner protects this supervisor's durable attempt journal.
    Per-attempt leases remain authoritative across all devices and hosts.
    """
    if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
        raise ValueError('Transfer attempt budget must be 1..20')
    if not 60 <= recovery_seconds <= 14400:
        raise ValueError('Recovery budget must be 60..14400 seconds')
    site, profile, _, _, _ = read_profile(site_path, profile_path)
    if profile['ieee'] != confirm_ieee:
        raise ValueError('Exact target IEEE confirmation required')
    root = Path(profile['workdir'])
    root.mkdir(parents=True, exist_ok=True)
    guard = root / 'PIR_RETRY_OWNER.json'
    journal = root / 'PIR_RETRY_JOURNAL.json'
    token = uuid.uuid4().hex
    # Never auto-remove an orphaned supervisor owner after a crash.
    with guard.open('x', encoding='utf8') as file:
        json.dump({'token':token, 'pid':os.getpid(), 'ieee':confirm_ieee}, file)
    def persist(**fields):
        state.update(fields, updated_at=now_iso())
        atomic(journal, state)

    def wait_for_bridge(cfg, receipt=None, authority=None):
        end = clock() + recovery_seconds
        while clock() < end:
            try:
                with OtaBridge(site_path, cfg['device']) as bridge:
                    bridge.start()
                    if receipt is None:
                        return 'online'
                    persist(state='reconciling', phase=receipt.get('phase'), reason=None)
                    result = reconcile(bridge, cfg, receipt, authority)
            except (BridgeUnavailable, TimeoutError) as error:
                persist(state='waiting_for_bridge', reason=str(error))
                result = 'pending'
            if result != 'pending':
                return result
            sleep(min(60, max(0, end-clock())))
        if receipt is not None:
            raise RuntimeError('Transfer remains unconfirmed; original lease preserved')
        raise BridgeUnavailable('Zigbee2MQTT did not return within the recovery window.')

    def recover(cfg, receipt):
        authority = network_lock_path(cfg, required=True)
        if receipt.get('phase') in ('postflash_accepted', 'source_unchanged_reconciled'):
            if read_lock(authority) is not None:
                raise RuntimeError('Terminal receipt still has an unresolved lease')
            if (receipt.get('ieee'), receipt.get('device'), receipt.get('sha256')) != (
                    cfg['ieee'], cfg['device'], cfg['sha256']):
                raise ValueError('Terminal receipt identity differs')
            return 'installed' if receipt['phase'] == 'postflash_accepted' else 'source'
        return wait_for_bridge(cfg, receipt, authority)
    try:
        state = (json.loads(journal.read_text(encoding='utf8')) if journal.exists() else
                 {'ieee':confirm_ieee,'sha256':profile['sha256'],'attempts':0})
        if (state.get('ieee'), state.get('sha256')) != (confirm_ieee,profile['sha256']):
            raise ValueError('Retry journal identity differs')
        # A previous invocation may have completed or stopped on a live lease.
        prior = Path(state['profile']) if state.get('profile') else Path(profile_path)
        _, previous, _, _, _ = read_profile(site_path, prior)
        if (previous['ieee'], previous['device'], previous['sha256']) != (
                profile['ieee'], profile['device'], profile['sha256']):
            raise ValueError('Previous attempt identity differs')
        lock = Path(previous['workdir']) / 'ACTIVE_LOCK.json'
        if lock.exists():
            if recover(previous, json.loads(lock.read_text(encoding='utf8'))) == 'installed':
                persist(state='installed')
                return
        elif read_lock(network_lock_path(previous, required=True)) is not None:
            raise RuntimeError('Prior lease exists without exact work receipt')
        if state.get('state') == 'blocked':
            if lock.exists() or state.get('reason') != 'Zigbee2MQTT is offline.':
                raise RuntimeError('Previous permanent failure requires explicit investigation')
            # Older runners recorded a pre-transfer outage as permanent.
            persist(state='waiting_for_bridge')
        if state.get('state') == 'waiting_for_bridge':
            wait_for_bridge(previous)
            persist(state='retry_wait', reason=None)
        raw = json.loads(Path(profile_path).read_text(encoding='utf8'))
        for number in range(int(state.get('attempts',0))+1, max_attempts+1):
            attempt = root / ('attempt-%02d-%s' % (number, uuid.uuid4().hex[:8]))
            attempt.mkdir()
            attempt_profile = attempt / 'profile.json'
            atomic(attempt_profile, dict(raw, workdir=str(attempt), supervisor_root=str(root)))
            persist(state='attempting', attempts=number, profile=str(attempt_profile))
            try:
                run(site_path, attempt_profile, confirm_ieee)
                persist(state='installed')
                return
            except (RuntimeError, ValueError, TimeoutError) as error:
                _, cfg, _, _, _ = read_profile(site_path, attempt_profile)
                lock = attempt / 'ACTIVE_LOCK.json'
                if lock.exists():
                    if recover(cfg,json.loads(lock.read_text(encoding='utf8'))) == 'installed':
                        persist(state='installed')
                        return
                elif read_lock(network_lock_path(cfg, required=True)) is not None:
                    persist(state='blocked', reason='lease_without_receipt')
                    raise
                elif isinstance(error, BridgeUnavailable):
                    persist(state='waiting_for_bridge', reason=str(error))
                    wait_for_bridge(cfg)
                elif not isinstance(error, RetryableQualification):
                    persist(state='blocked', reason=str(error))
                    raise
                persist(state='retry_wait', reason=str(error))
            if number < max_attempts:
                sleep(min(240,30 * 2**(number-1)))
        persist(state='retry_budget_exhausted')
        raise RuntimeError('OTA retry budget exhausted; no acceptance implied')
    finally:
        if json.loads(guard.read_text(encoding='utf8')).get('token') == token:
            guard.unlink()


def run_many(site_path, profiles, confirmations, *, runner=supervise):
    from concurrent.futures import ThreadPoolExecutor, as_completed
    site = json.loads(outside_repo(site_path, 'site').read_text(encoding='utf8'))
    slots = fleet_slot_limit(site)
    if (not independent_policy(site)
            or not profiles or len(profiles) != len(confirmations)
            or len(set(confirmations)) != len(confirmations)
            or not all(re.fullmatch(r'0x[0-9a-f]{16}', i) for i in confirmations)
            or len({Path(p).resolve() for p in profiles}) != len(profiles)):
        raise ValueError('Independent OTA batch needs distinct profiles and exact IEEE confirmations within site capacity')
    results = []
    with ThreadPoolExecutor(max_workers=fleet_worker_count(slots, len(profiles))) as pool:
        futures = {pool.submit(runner, site_path, path, ieee): ieee
                   for path, ieee in zip(profiles, confirmations)}
        for future in as_completed(futures):
            ieee = futures[future]
            try:
                future.result()
                results.append({'ieee': ieee, 'status': 'verified'})
            except Exception as error:
                results.append({'ieee': ieee, 'status': 'failed', 'reason': str(error)})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site', required=True)
    parser.add_argument('--profile', action='append', required=True)
    parser.add_argument('--confirm-ieee', action='append', required=True)
    args = parser.parse_args()
    if len(args.profile) == len(args.confirm_ieee) == 1:
        supervise(args.site, args.profile[0], args.confirm_ieee[0])
        return 0
    results = run_many(args.site, args.profile, args.confirm_ieee)
    print(json.dumps(results, indent=2), flush=True)
    return 0 if all(r['status'] == 'verified' for r in results) else 2


if __name__ == '__main__':
    raise SystemExit(main())

