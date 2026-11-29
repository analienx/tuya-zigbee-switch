"""Target and validate a same-role AVATTO OTA using the shared campaign runner."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shlex
import struct
import subprocess
import time
from urllib.parse import urlsplit
from urllib.request import urlopen
import uuid

from avatto_release import (LEGACY_BUILD, LEGACY_VERSION, OTA_DIR, ROOT, candidate, digest,
                            legacy_wrapper, load_registry, read_json, verify_artifact, write_json)
from bseed_ota_identity import IdentityError, parse_ota_header
from bseed_socket_version_policy import number


BASIC_ATTRS = (4, 5, 6, 0x4000)
DEVICE_CONFIG_ATTR = 0xff00
SWITCH_ATTRS = (0, 0x10, 0xff00, 0xff01, 0xff02, 0xff03, 0xff04, 0xff05)
COMMON_MODES = {'prepare', 'preflight', 'check', 'flash', 'status', 'reinterview',
                'postflash', 'accept-hardware'}


def target_for(profile, registry):
    name = profile.get('avatto_variant')
    if name not in registry['variants']:
        raise IdentityError('Expected a registered AVATTO board and role')
    return candidate(name, registry)


def validate_profile(profile, registry=None):
    registry = load_registry() if registry is None else registry
    target = target_for(profile, registry)
    pinned = {'manufacturer': target['manufacturer'], 'model': target['model'],
              'preflash_role': target['role'], 'postflash_role': target['role'],
              'postflash_build': target['build'], 'require_pm': False,
              'relay_state_policy': 'preserve', 'auto_relay_off': False}
    if any(profile.get(key) != value for key, value in pinned.items()):
        raise IdentityError('AVATTO requires an exact board/build and unchanged role')
    if profile.get('require_pm') is not False or profile.get('auto_relay_off') is not False:
        raise IdentityError('AVATTO metering and automatic relay-OFF flags must be false')
    if (profile.get('postflash_manufacturer', target['manufacturer']),
            profile.get('postflash_model', target['model'])) != (target['manufacturer'], target['model']):
        raise IdentityError('AVATTO preserves Basic manufacturer and model across OTA')
    if any(profile.get(key) for key in ('non_pm', 'force_test_transition', 'preserve_device_state',
                                        'post_ota_configure', 'operator_waive_preflash_pm',
                                        'concurrent_ota_ieees', 'parallel_role_transition')):
        raise IdentityError('AVATTO does not use BSEED socket, FORCE, relay restore or parallel paths')
    if profile.get('parallel_ota_max', 1) != 1:
        raise IdentityError('AVATTO canaries run one device at a time')
    if not re.fullmatch(r'0x[0-9a-f]{16}', profile['ieee']):
        raise IdentityError('AVATTO requires one full lowercase target IEEE')
    states = profile.get('avatto_relay_states', {})
    if (not isinstance(states, dict) or set(states) != set(map(str, target['relay_endpoints']))
            or not all(state in ('ON', 'OFF') for state in states.values())):
        raise IdentityError('AVATTO requires a pinned ON/OFF state for every relay endpoint')
    if profile['expect_relay'] != states[str(target['relay_endpoints'][0])]:
        raise IdentityError('AVATTO primary relay baseline differs from endpoint states')
    for key in ('url', 'index_url', 'avatto_probe_index_url'):
        url = urlsplit(profile.get(key, ''))
        if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
            raise IdentityError(f'AVATTO requires an HTTP(S) artifact URL in {key}')
        if key != 'url' and not profile[key].endswith('.json'):
            raise IdentityError('Zigbee2MQTT requires .json for an explicit OTA index')
    if len({profile['url'], profile['index_url'], profile['avatto_probe_index_url']}) != 3:
        raise IdentityError('AVATTO needs distinct artifact, campaign and read-only probe URLs')
    if 'avatto_query_log' in profile:
        path = profile['avatto_query_log']
        if not isinstance(path, str) or not re.fullmatch(r'/[A-Za-z0-9_./-]+\.log', path) or '..' in path.split('/'):
            raise IdentityError('AVATTO query log must be an absolute HA log file path')
    return target


def verify_campaign(profile, registry=None):
    registry = load_registry() if registry is None else registry
    target = validate_profile(profile, registry)
    revision = registry['variants'][target['name']]['versions']
    source = profile.get('preflash_build')
    legacy = target['role'] == 'Router' and source == LEGACY_BUILD
    if legacy:
        source_type, source_version = target['legacy_type'], LEGACY_VERSION
    else:
        earlier = [item for item in revision[:-1] if item['build'] == source and 'seal' in item]
        if len(earlier) != 1:
            raise IdentityError('Unknown or unsealed AVATTO source build, or non-increasing version')
        source_type, source_version = target['type'], earlier[0]['version']
    if not source_version < target['version']:
        raise IdentityError('AVATTO requires an increasing OTA version')
    if (number(profile['manufacturer_code']), number(profile['image_type']), number(profile['file_version'])) != (
            target['manufacturer_code'], source_type, target['version']):
        raise IdentityError('AVATTO transport identity differs from this exact board and source')
    image = Path(profile['image']).read_bytes()
    if digest(image) != profile['sha256']:
        raise IdentityError('AVATTO campaign SHA-256 mismatch')
    verify_artifact(image, target, legacy=legacy, require_seal=True)
    if legacy:
        if not profile.get('native_image') or not profile.get('native_sha256'):
            raise IdentityError('AVATTO legacy migration requires the sealed native artifact')
        native = Path(profile['native_image']).read_bytes()
        if digest(native) != profile['native_sha256'] or legacy_wrapper(native, target, require_seal=True) != image:
            raise IdentityError('AVATTO legacy wrapper differs from the sealed native payload')
    elif profile.get('native_image'):
        raise IdentityError('AVATTO native updates use the native image directly')
    return target, image, source_version


def index_entry(profile, registry=None):
    target, image, source_version = verify_campaign(profile, registry)
    return {'manufacturerCode': target['manufacturer_code'], 'manufacturerName': [target['manufacturer']],
            'modelId': target['model'], 'imageType': number(profile['image_type']),
            'minFileVersion': source_version, 'maxFileVersion': source_version,
            'fileVersion': target['version'], 'fileName': Path(profile['image']).name,
            'fileSize': len(image), 'sha512': digest(image, 'sha512'), 'url': profile['url']}


def read_index(url):
    with urlopen(url, timeout=12) as response:
        return json.loads(response.read(65536))


def verify_served_index(profile):
    if read_index(profile['index_url']) != [index_entry(profile)]:
        raise IdentityError('Served AVATTO index differs from the exact campaign entry')


def verify_recovery(profile, target):
    path = Path(profile.get('avatto_recovery', '')).expanduser().resolve()
    if path.is_relative_to(ROOT) or not path.is_file():
        raise IdentityError('Exact-board SWire recovery evidence must be a private file')
    record = json.loads(path.read_text(encoding='utf-8'))
    expected = {'ieee': profile['ieee'], 'board': target['board'],
                'role': target['role'], 'candidate_sha256': profile['sha256'],
                'load_safe_verified': True}
    if any(record.get(key) != value for key, value in expected.items()) or record['load_safe_verified'] is not True:
        raise IdentityError('AVATTO recovery or operator load evidence is missing or foreign')
    if record.get('method') == 'operator-authorized-romasku-reference':
        verify_romasku_reference(profile, target, record)
        return
    if record.get('method') != 'TLSR8258-SWire' or record.get('swire_recovery_verified') is not True:
        raise IdentityError('AVATTO SWire recovery evidence is missing')
    backup = Path(record['backup']).expanduser().resolve()
    if backup.is_relative_to(ROOT) or not backup.is_file() or backup.stat().st_size != 0x80000:
        raise IdentityError('AVATTO requires a private full 512 KiB SWire backup')
    if digest(backup.read_bytes()) != record.get('backup_sha256'):
        raise IdentityError('AVATTO SWire backup hash differs from the recovery receipt')


def verify_romasku_reference(profile, target, record):
    """Exact initial one-gang Router migration authorized without unit backup."""
    if (target['name'], profile.get('preflash_role'), profile.get('preflash_build')) != (
            '1g-router', 'Router', LEGACY_BUILD):
        raise IdentityError('Romasku reference is restricted to the initial ZWSM16-1 Router migration')
    authority = record.get('operator_authority')
    if record.get('without_unit_backup') is not True or not isinstance(authority, str) or not authority.strip():
        raise IdentityError('Romasku reference requires explicit operator authority without unit backup')
    path = Path(record['romasku_reference']).expanduser().resolve()
    if not path.is_file() or path.is_relative_to(ROOT):
        raise IdentityError('Romasku reference must be staged privately outside the repository')
    suffix = f"/{target['board']}/tlc_switch-{LEGACY_BUILD}.zigbee"
    rows = [row for row in read_json(OTA_DIR / 'index_router.json')
            if row.get('url', '').endswith(suffix) and target['manufacturer'] in row.get('manufacturerName', [])]
    data = path.read_bytes()
    if len(rows) != 1 or (len(data), digest(data, 'sha512')) != (rows[0]['fileSize'], rows[0]['sha512']):
        raise IdentityError('Romasku reference differs from the exact released board image')
    header = parse_ota_header(data)
    if (header['manufacturer_code'], header['image_type'], header['file_version']) != (
            target['manufacturer_code'], target['legacy_type'], LEGACY_VERSION):
        raise IdentityError('Romasku recovery reference has the wrong legacy identity')


def raw_request(bridge, device, **params):
    return bridge.request('action', {'action': 'raw', 'params': {
        'ieee_address': device['ieee_address'], 'network_address': device['network_address'],
        'disable_response': False, **params}}, 24)


def decode_read(response, device, endpoint, cluster, attributes):
    reply = response.get('data') or {}
    if response.get('status') != 'ok' or (reply.get('clusterID'), reply.get('endpoint')) != (cluster, endpoint):
        raise IdentityError(f'AVATTO endpoint {endpoint}, cluster {cluster:#x}: live read failed')
    if reply.get('address') not in (device['network_address'], device['ieee_address']) or reply.get('wasBroadcast'):
        raise IdentityError('AVATTO raw response is from a foreign address or broadcast')
    frame = bytes((reply.get('data') or {}).get('data', []))
    if len(frame) < 3 or frame[0] & 0x0f != 0x08 or frame[2] != 1:
        raise IdentityError('AVATTO requires a standard, server-to-client ZCL Read Attributes response')
    offsets = {0x10: 1, 0x18: 1, 0x19: 2, 0x20: 1, 0x21: 2, 0x23: 4, 0x30: 1, 0x31: 2}
    pos, values = 3, {}
    while pos < len(frame):
        if pos + 4 > len(frame):
            raise IdentityError('Truncated AVATTO attribute response')
        attr, status, kind = struct.unpack_from('<HBB', frame, pos)
        pos += 4
        if status != 0 or attr not in attributes or attr in values:
            raise IdentityError(f'Unexpected AVATTO attribute {attr:#x}, status {status:#x}')
        if kind in (0x42, 0x44):
            prefix = 1 if kind == 0x42 else 2
            length = int.from_bytes(frame[pos:pos + prefix], 'little')
            pos += prefix
            if pos + length > len(frame):
                raise IdentityError('Truncated AVATTO string')
            values[attr] = frame[pos:pos + length].decode('ascii')
        else:
            length = offsets.get(kind)
            if length is None or pos + length > len(frame):
                raise IdentityError(f'Invalid AVATTO attribute type {kind:#x}')
            values[attr] = int.from_bytes(frame[pos:pos + length], 'little')
        pos += length
    if values.keys() != set(attributes):
        raise IdentityError('Incomplete AVATTO attribute response')
    return values


def live_read(bridge, device, endpoint, cluster, attributes):
    response = raw_request(bridge, device, dst_endpoint=endpoint, profile_id=0x0104,
                           cluster_key=cluster, zcl={'frame_type': 0, 'direction': 0,
                           'command_key': 'read', 'payload': [{'attrId': attr} for attr in attributes]})
    return decode_read(response, device, endpoint, cluster, attributes)


def read_bindings(bridge, device):
    rows, total = [], None
    deadline = time.monotonic() + 65
    while total is None or len(rows) < total:
        if time.monotonic() >= deadline:
            raise TimeoutError('AVATTO binding table read did not finish')
        reply = raw_request(bridge, device, profile_id=0, cluster_key=0x33, zdo_params=[len(rows)])
        payload = reply.get('data')
        if reply.get('status') != 'ok' or not isinstance(payload, list) or len(payload) != 2 or payload[0] != 0:
            raise IdentityError('AVATTO binding table read failed')
        page = payload[1]
        length, entries = page.get('bindingTableEntries'), page.get('entryList')
        if (type(length) is not int or not 0 <= length <= 255 or
                (total is not None and length != total) or page.get('startIndex') != len(rows) or
                not isinstance(entries, list) or len(rows) + len(entries) > length or
                (len(rows) < length and not entries)):
            raise IdentityError('Incomplete or changing AVATTO binding table')
        total = length
        rows.extend(entries)
    return sorted(rows, key=lambda row: json.dumps(row, sort_keys=True))


def reporting(bridge, device, endpoint, cluster, attribute):
    request = {'id': device['ieee_address'], 'endpoint': endpoint, 'cluster': cluster,
               'configs': [{'attribute': attribute, 'direction': 0}]}
    response = bridge.request('device/reporting/read', request, 24)
    result = response.get('data') or {}
    if (response.get('status'), result.get('id'), result.get('endpoint'), result.get('cluster')) != (
            'ok', request['id'], endpoint, cluster) or not isinstance(result.get('configs'), list):
        raise IdentityError(f'AVATTO reporting read failed on endpoint {endpoint}, {cluster}')
    return result['configs']


def pin_topology(config, target):
    if not config.endswith(';'):
        raise IdentityError('Incomplete AVATTO configuration')
    tokens = config[:-1].split(';')
    wiring = tokens[:2] + [token for token in tokens[2:] if not re.fullmatch(r'(?:i[0-9]+|D[0-9]+|M)', token)]
    if wiring != target['config'][:-1].split(';'):
        raise IdentityError('AVATTO live pin configuration differs from the expected module')


def observe(bridge, profile, target, *, postflash=False):
    from bseed_z2m_device_state import target_entry
    from bseed_zdo_live import parse_node_descriptor

    device = target_entry(bridge.inventory, profile['ieee'], profile['device'])
    nwk = device['network_address']
    zdo = parse_node_descriptor(raw_request(bridge, device, profile_id=0, cluster_key=2,
                                            zdo_params=[nwk]), nwk)
    rx_on = zdo['rx_on_when_idle']
    if zdo['role'] != target['role'] or not (rx_on is True or (type(rx_on) is int and rx_on == 1)):
        raise IdentityError('AVATTO live role/receiver capability differs from this profile')
    basic = live_read(bridge, device, 1, 0, BASIC_ATTRS)
    build = target['build'] if postflash else profile['preflash_build']
    if (basic[4], basic[5], basic[0x4000]) != (target['manufacturer'], target['model'], build):
        raise IdentityError('AVATTO live Basic manufacturer, model or build mismatch')
    if postflash and basic[6] != target['date']:
        raise IdentityError('AVATTO live build date mismatch')
    # Legacy firmware cannot fit its long configuration and all identity attributes
    # in a single Basic response. Request the configuration on its own.
    config = live_read(bridge, device, 1, 0, (DEVICE_CONFIG_ATTR,))[DEVICE_CONFIG_ATTR]
    pin_topology(config, target)

    endpoints = target['relay_endpoints']
    relay, switches, reports = {}, {}, {}
    for ep in range(1, endpoints[0]):
        switches[str(ep)] = {str(key): value for key, value in
                             live_read(bridge, device, ep, 7, SWITCH_ATTRS).items()}
        reports[str(ep)] = reporting(bridge, device, ep, 'genMultistateInput', 'presentValue')
    for ep in endpoints:
        values = live_read(bridge, device, ep, 6, (0, 0x4003))
        if values[0] not in (0, 1):
            raise IdentityError('AVATTO relay returned an invalid On/Off value')
        state = 'ON' if values[0] else 'OFF'
        if state != profile['avatto_relay_states'][str(ep)]:
            raise IdentityError(f'AVATTO relay EP{ep} differs from the preserved state')
        relay[str(ep)] = {'state': state, 'startup': values[0x4003], 'groups': bridge.membership(device, ep)}
        reports[str(ep)] = reporting(bridge, device, ep, 'genOnOff', 'onOff')
    return {'ieee': device['ieee_address'], 'nwk': nwk, 'role': zdo['role'], 'basic': config,
            'relays': relay, 'switches': switches, 'bindings': read_bindings(bridge, device),
            'reporting': reports}


def live_snapshot(profile, target):
    from bseed_z2m_device_state import Bridge
    bridge = Bridge(profile['mqtt_config'], profile['broker'])
    try:
        bridge.start()
        return observe(bridge, profile, target)
    finally:
        bridge.stop()


def parse_query(message, ieee):
    marker = f'Checking OTA {ieee} upgrade image availability, current='
    if marker not in message:
        return None
    result = json.loads(message.split(marker, 1)[1])
    query = tuple(result[key] for key in ('manufacturerCode', 'imageType', 'fileVersion'))
    if not all(type(value) is int for value in query):
        raise IdentityError('AVATTO OTA query has a malformed identity')
    return query


class QueryLog:
    """Read only the OTA query lines appended to the active HA log during a check."""

    def __init__(self, path):
        self.path = shlex.quote(path)
        identity, inode, size = self.read(f"stat -Lc '%d %i %s' {self.path}").split()
        self.identity, self.inode, self.offset = int(identity), int(inode), int(size)

    @staticmethod
    def read(command):
        return subprocess.check_output(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
                                        'ha', command], timeout=10, encoding='utf-8', errors='replace')

    def queries(self, ieee):
        deadline = time.monotonic() + 6
        while True:
            result = self.read(f"test \"$(stat -Lc '%d %i' {self.path})\" = '{self.identity} {self.inode}' && "
                               f"test \"$(stat -Lc '%s' {self.path})\" -ge {self.offset} && "
                               f"tail -c +{self.offset + 1} {self.path} | head -c 1048577")
            if len(result.encode('utf-8')) > 1048576:
                raise IdentityError('AVATTO live query log advanced beyond the bounded check window')
            matches = {query for line in result.splitlines() if (query := parse_query(line, ieee)) is not None}
            if matches or time.monotonic() >= deadline:
                return matches
            time.sleep(0.3)


def require_interview(work, lock, target):
    for path in sorted(work.glob('postota_interview_*.json'), reverse=True):
        proof = json.loads(path.read_text(encoding='utf-8'))
        if (proof.get('campaign_token'), proof.get('candidate_sha256'), proof.get('target')) != (
                lock['token'], lock['sha256'], lock['ieee']):
            continue
        if (proof.get('result') == 'build_refreshed_postflash_unverified'
                and proof.get('fresh_inventory_observed') is True
                and (proof.get('after') or {}).get('software_build_id') == target['build']):
            return path.name
    raise IdentityError('AVATTO postflash requires a successful fresh interview for this transfer')


def campaign_mutation_lock(profile):
    from bseed_network_campaign_lock import _coordinator_mutex
    return _coordinator_mutex(Path(profile['workdir']) / 'AVATTO_CAMPAIGN.json')


def record_software_candidate(profile):
    from bseed_ota_campaign import record_postflash_candidate
    postflash(profile)
    with campaign_mutation_lock(profile):
        record_postflash_candidate(profile)


def postflash(profile):
    from bseed_z2m_device_state import Bridge

    class QueryBridge(Bridge):
        def on_connect(self, client, user, flags, reason, properties):
            if not reason.is_failure:
                client.subscribe(self.base + '/bridge/logging', qos=1)
            super().on_connect(client, user, flags, reason, properties)

        def on_message(self, client, user, message):
            if message.topic == self.base + '/bridge/logging' and not message.retain and self.listening:
                try:
                    value = parse_query(json.loads(message.payload).get('message', ''), profile['ieee'])
                except (ValueError, KeyError, TypeError):
                    return
                if value is not None:
                    self.queries.add(value)
                    self.wake.set()
            else:
                super().on_message(client, user, message)

    target = validate_profile(profile)
    work = Path(profile['workdir'])
    lock = json.loads((work / 'ACTIVE_LOCK.json').read_text(encoding='utf-8'))
    if (lock.get('ieee'), lock.get('sha256')) != (profile['ieee'], profile['sha256']) or \
            lock.get('phase') not in ('ota_transfer_ok_postflash_unverified', 'postflash_candidate'):
        raise IdentityError('AVATTO postflash requires the exact completed transfer lock')
    interview = require_interview(work, lock, target)
    before = lock['avatto_preflash']
    if read_index(profile['avatto_probe_index_url']) != []:
        raise IdentityError('AVATTO native-identity probe requires a separate empty OTA index')
    bridge = QueryBridge(profile['mqtt_config'], profile['broker'])
    bridge.queries, bridge.listening = set(), False
    evidence = {'interview': interview}
    try:
        bridge.start()
        evidence['after'] = observe(bridge, profile, target, postflash=True)
        if before != evidence['after']:
            raise IdentityError('AVATTO retained configuration, binding, reporting or relay state changed')
        log = QueryLog(profile['avatto_query_log']) if 'avatto_query_log' in profile else None
        bridge.listening = log is None
        result = bridge.request('device/ota_update/check', {'id': profile['ieee'],
                                'url': profile['avatto_probe_index_url']}, 80)
        if result.get('status') != 'ok' or (result.get('data') or {}).get('update_available') is not False:
            raise IdentityError('AVATTO query probe unexpectedly offered an update or failed')
        if log is None:
            bridge.wait_for(lambda: bool(bridge.queries), 6, 'No fresh native AVATTO OTA query in bridge logs')
        queries = bridge.queries if log is None else log.queries(profile['ieee'])
        query = (target['manufacturer_code'], target['type'], target['version'])
        if queries != {query}:
            raise IdentityError('AVATTO native Query Next Image tuple is wrong')
        evidence.update(ota_query=query, software_candidate=True)
    finally:
        bridge.stop()
        evidence.update(at=datetime.now(timezone.utc).isoformat(), ieee=profile['ieee'],
                        sha256=profile['sha256'], token=lock['token'])
        write_json(work / ('avatto_postflash_' + uuid.uuid4().hex + '.json'), evidence)


def accept_hardware(profile, receipt_path):
    from bseed_ota_campaign import network_lock_path
    from bseed_network_campaign_lock import (ACCEPTED_PHASE, read_lock, release_accepted,
                                             resolve_retired_postflash, retired_postflash_owner, update)

    target = validate_profile(profile)
    path = Path(receipt_path).expanduser().resolve()
    if not path.is_file() or path.is_relative_to(ROOT):
        raise IdentityError('AVATTO hardware acceptance needs a private operator receipt')
    receipt_bytes = path.read_bytes()
    receipt = json.loads(receipt_bytes)
    work = Path(profile['workdir'])
    work_lock = work / 'ACTIVE_LOCK.json'
    lock = json.loads(work_lock.read_text(encoding='utf-8'))
    token = lock.get('token')
    if ((lock.get('ieee'), lock.get('sha256'), lock.get('device')) !=
            (profile['ieee'], profile['sha256'], profile['device'])
            or not token or lock.get('phase') not in ('postflash_candidate', ACCEPTED_PHASE)):
        raise IdentityError('AVATTO hardware acceptance requires this exact software candidate')
    expected = {'ieee': profile['ieee'], 'sha256': profile['sha256'], 'token': token,
                'variant': target['name'], 'build': target['build']}
    checks = ('physical_relay_verified', 'direct_and_group_bindings_verified',
              'role_recovery_verified', 'soak_requirements_met')
    if (any(receipt.get(key) != value for key, value in expected.items())
            or any(receipt.get(check) is not True for check in checks)):
        raise IdentityError('AVATTO hardware evidence is incomplete or belongs to another campaign')
    proof_name = receipt.get('postflash_evidence', '')
    if not re.fullmatch(r'avatto_postflash_[a-f0-9]{32}\.json', proof_name):
        raise IdentityError('AVATTO acceptance requires a named software proof from this workdir')
    software = json.loads((work / proof_name).read_text(encoding='utf-8'))
    if ((software.get('ieee'), software.get('sha256'), software.get('token')) != (
            profile['ieee'], profile['sha256'], token) or software.get('software_candidate') is not True):
        raise IdentityError('AVATTO software evidence is incomplete or belongs to another campaign')
    receipt_hash = digest(receipt_bytes)
    network_path = network_lock_path(profile, required=True)
    authority = read_lock(network_path) or {}
    retired = None
    if authority.get('token') != token:
        retired = retired_postflash_owner(network_path, profile['ieee'], token)
        if retired:
            authority = retired
    if lock.get('phase') == ACCEPTED_PHASE:
        if lock.get('hardware_receipt_sha256') != receipt_hash:
            raise IdentityError('AVATTO campaign already holds a different acceptance receipt')
        if authority.get('token') != token:
            return
    if ((authority.get('ieee'), authority.get('image_sha256'), authority.get('token')) != (
            profile['ieee'], profile['sha256'], token) or
            (not retired and authority.get('phase') not in ('postflash_candidate', ACCEPTED_PHASE))):
        raise IdentityError('AVATTO shared lock does not match this accepted device')
    if not retired and authority.get('phase') == 'postflash_candidate':
        update(network_path, token, ACCEPTED_PHASE, expected_phase='postflash_candidate',
               hardware_receipt_sha256=receipt_hash)
    elif not retired and authority.get('hardware_receipt_sha256') != receipt_hash:
        raise IdentityError('AVATTO shared lock already records another receipt')
    pending = work_lock.with_name('ACCEPTANCE_' + uuid.uuid4().hex + '.json')
    lock.update(phase=ACCEPTED_PHASE, hardware_receipt_sha256=receipt_hash)
    write_json(pending, lock)
    pending.replace(work_lock)
    if retired:
        resolve_retired_postflash(network_path, profile['ieee'], token)
        return
    try:
        release_accepted(network_path, token)
    except RuntimeError:
        if (read_lock(network_path) or {}).get('token') == token:
            raise
