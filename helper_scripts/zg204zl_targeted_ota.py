"""Run one same-image-type ZG-204ZL OTA using a private site and target profile."""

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
from bseed_network_campaign_lock import acquire, now_iso, release_accepted, update
from bseed_ota_campaign import network_lock_path
from bseed_targeted_z2m_ota import update_payload, verify_image
from zg204zl_z2m_refresh import (
    Bridge, MODEL, basic_request, select_target, verify_live_identity,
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
                progress = None if retained or not isinstance(ota, dict) else ota.get('progress')
                if isinstance(progress, (int, float)) and int(progress) // 10 > self.progress:
                    self.progress = int(progress) // 10
                    print(f'OTA progress {progress:.1f}%', flush=True)
        return topic, body, retained

    def observe_network(self, network_id):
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
        states = list(self.updates.values())
        states += [d.get('update') or {} for d in self.inventory]
        if any(state.get('state') in ACTIVE for state in states):
            raise RuntimeError('An OTA is active or scheduled on this coordinator')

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


def matching_offer(reply, ieee, url, installed, source):
    offer = reply.get('data') or {}
    return (reply.get('status') == 'ok' and offer.get('id') == ieee
            and offer.get('update_available') is True and offer.get('source') == url
            and installed == source)


def read_profile(site_path, profile_path):
    site = json.loads(outside_repo(site_path, 'site').read_text(encoding='utf8'))
    profile = json.loads(outside_repo(profile_path, 'profile').read_text(encoding='utf8'))
    manifest = json.loads(outside_repo(profile['manifest'], 'manifest').read_text(encoding='utf8'))
    if (manifest.get('board'), manifest.get('chip')) != ('ZG-204ZL-3.0', 'TLSR8258F512ET32'):
        raise ValueError('Expected the hosted manifest for the ZG-204ZL-3.0 target board')
    source, destination = map(build_version, (profile['preflash_build'], profile['postflash_build']))
    ota_type = int(manifest['manufacturer_code'], 0), int(manifest['image_type'], 0)
    if (source >= destination or ota_type != SUPPORTED_OTA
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
        for directory, _, filenames in os.walk(path, onerror=failed):
            if 'ACTIVE_LOCK.json' in filenames:
                yield Path(directory) / 'ACTIVE_LOCK.json'


def ensure_no_prior_target_lock(site, profile):
    roots = [site['campaign_root'], *site.get('lock_search_roots', []), profile['workdir']]
    for lock in campaign_locks(roots):
        record = json.loads(lock.read_text(encoding='utf8'))
        if record.get('ieee') == profile['ieee'] or record.get('device') == profile['device']:
            if record.get('phase') not in ('postflash_accepted', 'preflight_abort',
                                            'source_unchanged_reconciled'):
                raise RuntimeError('A previous campaign still holds this target')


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
        bridge.observe_network(site['network_id'])
        target = select_target(bridge.inventory, ieee)
        if ((target.get('friendly_name'), target.get('model_id'), target.get('software_build_id'),
             target.get('interview_state')) !=
                (device, MODEL, profile['preflash_build'], 'SUCCESSFUL') or
                'genOta' not in target.get('endpoints', {}).get('1', {}).get('clusters', {}).get('output', [])):
            raise ValueError('Live source device identity or OTA endpoint differs from the profile')

        publisher.upload_image()
        verify_image(SimpleNamespace(image=profile['image'], native_image=None,
                     sha256=profile['sha256'], url=url, file_version=destination,
                     manufacturer_code=SUPPORTED_OTA[0], image_type=SUPPORTED_OTA[1]))
        entry = dict(manufacturerCode=SUPPORTED_OTA[0], imageType=SUPPORTED_OTA[1],
                     fileVersion=destination, modelId=MODEL, manufacturerName=['Sonoff'],
                     fileSize=len(image), sha512=hashlib.sha512(image).hexdigest(), url=url)
        work.mkdir(parents=True, exist_ok=True)
        write_once(Path(profile['index_output']), (json.dumps([entry], indent=2) + '\n').encode())
        publisher.upload_index()
        check = bridge.request_ota(CHECK, {'id': ieee, 'url': root + '/index.json'}, token + '-check', 95)
        installed = bridge.updates.get(device, {}).get('installed_version')
        if not matching_offer(check, ieee, url, installed, source):
            raise RuntimeError('The device did not confirm the expected source version and OTA offer')
        write_once(work / 'LAST_CHECK.json', (json.dumps(check, indent=2) + '\n').encode())
        bridge.observe_network(site['network_id'])
        acquire(authority, network_id=site['network_id'], token=token, device=device,
                ieee=ieee, image_sha256=profile['sha256'])
        record('ota_running')
        print(f'Started one OTA for {device}', flush=True)
        try:
            reply = bridge.request_ota(FLASH, update_payload(ieee, root + '/index.json', token, 48),
                                       token, 1800)
        except (TimeoutError, RuntimeError) as error:
            record('update_timeout_or_unconfirmed', error=str(error))
            # Zigbee2MQTT may still own the transfer after the observer times out.
            publisher.created = False
            raise
        if not ota_result(reply, ieee, source, destination):
            record('update_error', response=reply)
            raise RuntimeError('OTA did not return the exact expected completed transfer')
        record('ota_transfer_ok_postflash_unverified', response=reply)
        print('Transfer complete. Checking the running firmware.', flush=True)
        deadline = time.monotonic() + 180
        while time.monotonic() + 9 < deadline:
            address = select_target(bridge.inventory, ieee)['network_address']
            try:
                basic = bridge.request('action', basic_request(ieee, address, 6000), 9)
                verify_live_identity(basic, address, expected_build=profile['postflash_build'])
            except (TimeoutError, RuntimeError):
                continue
            record('postflash_accepted', live_basic=basic, verified_build=profile['postflash_build'],
                   acceptance_scope='live_boot', hardware_qualification=False)
            release_accepted(authority, token)
            print(f'Live firmware verified: {device} {profile["postflash_build"]}', flush=True)
            return
        raise TimeoutError('Transfer completed but live firmware verification is still pending')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site', required=True)
    parser.add_argument('--profile', required=True)
    parser.add_argument('--confirm-ieee', required=True)
    args = parser.parse_args()
    run(args.site, args.profile, args.confirm_ieee)


if __name__ == '__main__':
    main()

