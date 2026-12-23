"""Fail-closed one-device Zigbee2MQTT OTA campaign. No images or credentials in git.

First run --mode preflight, then --mode check (with a one-entry index),
then --mode flash. Never run two OTA campaigns at once.
"""
# Live checks use explicit exceptions. Retain the conservative optimized-mode
# refusal as defense in depth before imports, I/O or MQTT.
if not __debug__:
    raise RuntimeError('OTA runner requires Python without -O or PYTHONOPTIMIZE')

import argparse
import binascii
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import struct
import sys
import threading
import time
import urllib.request
import uuid

import paho.mqtt.client as mqtt
import yaml

DEFAULT_CHECK_TIMEOUT_SECONDS = 90  # Z2M may take 60 seconds to report a device OTA-query failure.
_LIVE_STATUS_LOCK = threading.Lock()
_TERMINAL_LIVE_PHASES = frozenset((
    'ota_transfer_ok_postflash_unverified', 'update_error',
    'update_timeout_or_unconfirmed', 'preflight_abort',
))



def unexpected_active_updates(active_names, inventory, allowed_ieees, target_ieee):
    """Return the active OTA identities that must still block a new flash.

    Only devices named by the campaign profile's explicit concurrent_ota_ieees
    allowlist may update in parallel. The target itself is never exempt, and a
    name that cannot be resolved to an allowed IEEE always blocks.
    """
    allowed = {str(ieee).lower() for ieee in allowed_ieees}
    if str(target_ieee).lower() in allowed:
        raise ValueError('The OTA target cannot be listed as a concurrent device')
    by_name = {}
    for item in inventory or []:
        if isinstance(item, dict) and item.get('friendly_name'):
            by_name[item['friendly_name']] = str(item.get('ieee_address', '')).lower()
    blocking = []
    for name in active_names:
        ieee = by_name.get(name, str(name).lower())
        if not (ieee in allowed and ieee in {str(i).lower() for i in allowed_ieees}):
            blocking.append(name)
    return blocking

def timestamp():
    return dt.datetime.now().astimezone().isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def matches_response(message, token, device, ieee):
    tx = message.get('transaction')
    target = (message.get('data') or {}).get('id')
    return (tx == token and target in (None, device, ieee)) if tx is not None else target in (device, ieee)


def wait_for_check_result(event, seconds):
    if not (seconds >= 70):
        raise AssertionError('Check monitor must outlast Zigbee2MQTT 60-second response timeout')
    return event.wait(seconds)


def new_campaign_allowed(previous):
    # Legacy update_ok is only a transfer result; it must not permit another flash.
    return not previous or previous.get('phase') in (
        'postflash_accepted', 'postflash_software_verified_network_released',
        'installed_image_reconciled',
        'source_unchanged_reconciled', 'preflight_abort')


def archive_prior_check(work):
    prior = work / 'LAST_CHECK.json'
    if not prior.exists(): return None
    archive = work / ('CHECK_ARCHIVE_' + uuid.uuid4().hex + '.json')
    prior.replace(archive)
    return archive


def write_live_status(work, **fields):
    """Atomically persist the latest OTA state for detached/status-only views.

    This file is observational only. ACTIVE_LOCK.json and the shared network
    lock remain the campaign authorities.
    """
    path = Path(work) / 'LIVE_STATUS.json'
    # MQTT callbacks and terminal writes run on separate threads. Serialize the
    # entire read/modify/replace so observations cannot lose a terminal result.
    with _LIVE_STATUS_LOCK:
        current = {}
        if path.is_file():
            try:
                current = json.loads(path.read_text(encoding='utf8'))
            except (ValueError, OSError):
                current = {}
        if not isinstance(current, dict):
            current = {}
        if 'token' in fields and fields['token'] != current.get('token'):
            current = {}  # Never attach an earlier transaction's error/result.
        if (current.get('phase') in _TERMINAL_LIVE_PHASES and
                fields.get('phase') in ('ota_running', 'device_state')):
            fields['phase'] = current['phase']
        current.update(fields)
        current['observed_at'] = timestamp()
        # Unique temporary files also avoid collisions with another observer
        # process; the campaign/network locks still determine OTA ownership.
        tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            tmp.write_text(json.dumps(current, indent=2, default=str) + '\n', encoding='utf8')
            tmp.replace(path)
        except OSError as error:
            # A status reader or Windows file scanner can temporarily block
            # replace. This snapshot must never stop the MQTT callback.
            print(f'OTA status snapshot not saved: {error}', file=sys.stderr, flush=True)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return current


def ota_transport_phase(response):
    if response.get('status') == 'ok': return 'ota_transfer_ok_postflash_unverified'
    if response.get('status') == 'error': return 'update_error'
    return 'update_timeout_or_unconfirmed'



def validate_nonpm_native_ota_image(image, expected_version):
    """Fail closed on corrupt 512K-layout BSEED non-PM Client images."""
    if not (62 + 32 <= len(image) <= 208 * 1024):
        raise AssertionError('Non-PM OTA image length outside conservative 512K slot limit')
    sub_type, sub_len = struct.unpack_from('<HI', image, 56)
    if not (sub_type == 0 and sub_len == len(image) - 62):
        raise AssertionError('Non-PM OTA sub-element length/type mismatch')
    native = image[62:]
    if not (native[6:8] == b']\x02'):
        raise AssertionError('Non-PM Telink OTA magic missing')
    if not (struct.unpack_from('<I', native, 8)[0] == 1414286923):
        raise AssertionError('Non-PM Telink startup flag missing')
    if not (struct.unpack_from('<I', native, 2)[0] == expected_version):
        raise AssertionError('Non-PM embedded version differs from OTA header')
    if not (struct.unpack_from('<I', native, 24)[0] == len(native)):
        raise AssertionError('Non-PM embedded firmware length mismatch')
    if not (struct.unpack_from('<I', native, len(native) - 4)[0] == binascii.crc32(native[:-4]) ^ 4294967295):
        raise AssertionError('Non-PM embedded CRC mismatch')
    return True


def verify_image(args):
    image = Path(args.image).read_bytes()
    if not (len(image) > 64 and digest(image) == args.sha256):
        raise AssertionError('Image SHA/size mismatch')
    header = struct.unpack_from('<I5HIH32sI', image)
    if not (header[0] == 200208670 and header[2] == 56 and (header[9] == len(image))):
        raise AssertionError('Invalid OTA header')
    if not ((header[4], header[5], header[6]) == (args.manufacturer_code, args.image_type, args.file_version)):
        raise AssertionError('Wrong OTA identity')
    if header[5] in (43556, 65024):
        from bseed_pm_release import require_pm_ota_size
        require_pm_ota_size(len(image))
    native = image
    native_header = header
    if args.native_image:
        native = Path(args.native_image).read_bytes()
        native_header = struct.unpack_from('<I5HIH32sI', native)
        if not (len(native) > 64 and native_header[0] == 200208670 and native_header[2] == 56 and native_header[9] == len(native)):
            raise AssertionError('Invalid native OTA image')
        if not (image[56:] == native[56:]):
            raise AssertionError('Transport wrapper payload differs from native firmware')
    if getattr(args, 'non_pm', False):
        validate_nonpm_native_ota_image(native, native_header[6])
    with urllib.request.urlopen(args.url, timeout=12) as reply:
        if not (reply.status == 200 and digest(reply.read()) == args.sha256):
            raise AssertionError('HTTP image mismatch')
    return image, header


RELAY_GET_ATTEMPTS = 3
RELAY_GET_WAIT_SECONDS = 7


def update_payload(ieee, url, token, max_block_bytes, response_delay_ms=None, request_timeout_ms=600000):
    if not (10 <= max_block_bytes <= 100):
        raise AssertionError('OTA maximum data size must be 10..100 bytes')
    if not (response_delay_ms is None or 0 <= response_delay_ms <= 10000):
        raise AssertionError('OTA response delay must be 0..10000 ms')
    if not (60000 <= request_timeout_ms <= 3600000):
        raise AssertionError('OTA request timeout must be 60000..3600000 ms')
    payload = {'id': ieee, 'url': url, 'transaction': token, 'image_block_request_timeout': request_timeout_ms, 'default_maximum_data_size': max_block_bytes}
    if response_delay_ms:
        payload['image_block_response_delay'] = response_delay_ms
    return payload


def validate_relay_preflight(relay, key, expected, *, require_read=False):
    if key not in relay:
        if require_read:
            raise AssertionError('Fresh stock relay baseline missing; refusing OTA')
        return False
    if relay[key] != expected:
        raise AssertionError('Relay state not verified by read-only GET')
    return True


def validate_metering_preflight(relay, *, non_pm, model, manufacturer, role, max_reported_watts,
                               nonpm_router_transition=False, ts0726=False):
    """Preserve strict model/board identity; return wattage for telemetry ONLY.

    No positive load, missing meter, stale value or high wattage prevents OTA.
    Historical max_reported_watts is never an admission threshold.
    """
    if non_pm and ts0726:
        raise AssertionError('Conflicting metering exceptions')
    if ts0726:
        if not ((model, manufacturer, role) in (('TS0726-3-BS', 'iedhxgyi', 'Router'),
                                                ('TS0726', '_TZ3002_iedhxgyi', 'Router'))):
            raise AssertionError('TS0726 exception only for BSEED TS0726-3-BS Router')
        return relay.get('power') if type(relay.get('power')) in (int, float) and math.isfinite(relay['power']) else None
    if non_pm:
        if not (model == 'TS011F-BS' and manufacturer == 'o1jzcxou' and
                (role == 'EndDevice' or (role == 'Router' and nonpm_router_transition))):
            raise AssertionError('Non-PM exception only for BSEED TS011F-BS Client')
        return relay.get('power') if type(relay.get('power')) in (int, float) and math.isfinite(relay['power']) else None
    power = relay.get('power')
    if type(power) not in (int, float) or not math.isfinite(power):
        return None
    return power  # advisory only: may be >100 W or a negative meter glitch


def independently_fresh_pm_sample(data, *, baseline_ms, request_ms, received_ms):
    """A composite MQTT message is not proof of a new ZCL meter report.

    The converter's stamp is emitted only from an actual incoming power report.
    The new stamp must strictly advance beyond the baseline seen before
    requesting the read; bounded wall-clock skew alone never grants freshness.
    """
    stamp = data.get('bseed_pm_sample_time_ms')
    watts = data.get('bseed_pm_sample_power_w')
    if not (type(stamp) in (int, float) and type(watts) in (int, float) and
            math.isfinite(stamp) and math.isfinite(watts) and
            stamp > (baseline_ms or 0) and
            request_ms - 5000 <= stamp <= received_ms + 5000):
        return None
    return {'power': watts, 'sample_time_ms': stamp}


def load_confirmation(args, campaign):
    """Human attestation, or the canonical campaign's fresh verified-OFF record (flash only)."""
    if args.confirm_load_unplugged:
        return True
    record = getattr(args, 'relay_off_record', None)
    if not record:
        return False
    if args.mode != 'flash' or campaign is None:
        raise ValueError('A relay-OFF record is accepted only for a canonical campaign flash')
    import bseed_relay_auto_off
    if not (bseed_relay_auto_off.enabled(campaign) and bseed_relay_auto_off.proof(campaign) == 'relay_off'):
        raise ValueError('Relay-OFF record requires an auto_relay_off profile without a meter proof')
    if Path(record).resolve() != bseed_relay_auto_off.record_path(campaign).resolve():
        raise ValueError('Relay-OFF record is not this campaign\'s record')
    if not bseed_relay_auto_off.verified_off_record(campaign, record):
        raise ValueError('Relay-OFF record is missing, foreign or older than 15 minutes')
    return True


def arguments():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode', choices=['preflight', 'check', 'flash'], required=True)
    for key in ('device', 'ieee', 'manufacturer', 'model', 'role', 'image', 'sha256', 'url', 'mqtt-config', 'broker', 'workdir'):
        p.add_argument('--' + key, required=True)
    p.add_argument('--manufacturer-code', type=lambda x: int(x, 0), required=True)
    p.add_argument('--image-type', type=lambda x: int(x, 0), required=True)
    p.add_argument('--file-version', type=lambda x: int(x, 0), required=True)
    p.add_argument('--native-image')
    p.add_argument('--campaign-profile', help='Canonical private profile required for check/flash')
    p.add_argument('--confirm-ieee', help='AVATTO flash requires the exact target IEEE')
    p.add_argument('--index-url', help='Single-entry OTA JSON index URL; required for read-only --mode check')
    p.add_argument('--expect-relay', choices=['ON', 'OFF'], required=True)
    p.add_argument('--relay-get-key', choices=['state','state_relay'], default='state')
    p.add_argument('--max-reported-watts', type=float, default=1.0)
    p.add_argument('--waive-preflash-pm', action='store_true', help='Exact approved PM socket: do not require fresh meter sample; keep relay read, image, and lock gates')
    p.add_argument('--pm-preflash-physical-unloaded', action='store_true', help='Exact custom PM board only: defer live metering to postflash; require physically unloaded attestation for flash')
    p.add_argument('--non-pm', action='store_true', help='Strict non-PM TS011F-BS Client exception; never use for PM devices')
    p.add_argument('--ts0726', action='store_true', help='Strict TS0726-3-BS Router exception (no metering hardware); never use for PM devices')
    p.add_argument('--hardware-evidence', help='Private exact-board recovery readback attestation, non-PM flash only')
    p.add_argument('--relay-off-record', help='Flash: the campaign\'s fresh verified-OFF auto_relay_off record; '
                   'replaces --confirm-load-unplugged for sockets whose meter cannot prove zero watts')
    p.add_argument('--confirm-load-unplugged', action='store_true', help='Operator has just physically verified no appliance attached; required for PM physical-proof flash')
    p.add_argument('--preflash-build')
    p.add_argument('--preflash-relay-physical-mode')
    p.add_argument('--timeout-seconds', type=int, default=2400)
    p.add_argument('--check-timeout-seconds', type=int, default=DEFAULT_CHECK_TIMEOUT_SECONDS)
    p.add_argument('--max-block-bytes', type=int, default=50, help='OTA per-request maximum; conservative 50-byte default for fragile meshes')
    p.add_argument('--response-delay-ms', type=int, default=None, help='Paced OTA profile for sleepy EndDevice clients: minimum ms between server block responses (Z2M image_block_response_delay); omit for server default')
    p.add_argument('--request-timeout-ms', type=int, default=600000, help='Per-block server wait for the next client request (Z2M image_block_request_timeout); raise for paced transfers so retry storms are not funeraled early')
    return p.parse_args()


def require_physical_preflight_board(args, campaign):
    """Physical unplugged proof replaces the live meter only on proven PM routes."""
    if not getattr(args, 'pm_preflash_physical_unloaded', False):
        return
    if getattr(args, 'non_pm', False) or getattr(args, 'ts0726', False):
        raise ValueError('Physical PM preflight is for the BSEED PM board only')
    if (args.manufacturer, args.model) == ('b28wrpvx', 'TS011F-BS-PM'):
        return
    # Stock PM socket -> custom Client: the canonical campaign was already
    # validated by load_profile and require_increasing (native + wrapper proof).
    if (campaign is not None and campaign.get('stock_client_conversion') is True and
            (args.manufacturer, args.model) == ('_TZ3000_b28wrpvx', 'TS011F')):
        return
    raise ValueError('Physical PM preflight requires the exact custom PM board or a '
                     'stock PM Client conversion profile')


def needs_canonical_campaign(mode, profile_path):
    # A pending-source preflight MUST attach the exact signed-off campaign.
    # Direct preflight without a profile remains valid only outside pending.
    return mode in ('check', 'flash') or (mode == 'preflight' and bool(profile_path))


def main():
    args = arguments()
    campaign = None
    avatto = None
    avatto_source_version = None
    if needs_canonical_campaign(args.mode, args.campaign_profile):
        if not args.campaign_profile:
            raise ValueError('Use the canonical campaign with a private profile for check/flash')
        from bseed_ota_campaign import load_profile
        from bseed_socket_version_policy import require_increasing, number
        campaign = load_profile(args.campaign_profile)
        for key, value in (('device', args.device), ('ieee', args.ieee), ('manufacturer', args.manufacturer),
                           ('model', args.model), ('preflash_role', args.role), ('sha256', args.sha256),
                           ('expect_relay', args.expect_relay), ('url', args.url), ('index_url', args.index_url)):
            if campaign.get(key) != value:
                raise ValueError('Runner differs from canonical profile: ' + key)
        for key, value in (('image', args.image), ('workdir', args.workdir)):
            if Path(campaign[key]).resolve() != Path(value).resolve():
                raise ValueError('Runner path differs from canonical profile: ' + key)
        native_arg = getattr(args, 'native_image', None)
        if campaign.get('native_image'):
            if not native_arg or Path(campaign['native_image']).resolve() != Path(native_arg).resolve():
                raise ValueError('Runner path differs from canonical profile: native_image')
        elif native_arg:
            raise ValueError('Runner supplied native_image absent from canonical profile')
        for key, value in (('manufacturer_code', args.manufacturer_code), ('image_type', args.image_type),
                           ('file_version', args.file_version)):
            if number(campaign[key]) != value:
                raise ValueError('Runner tuple differs from canonical profile: ' + key)
        if args.non_pm != (campaign.get('non_pm') is True):
            raise ValueError('Runner board mode differs from canonical profile')
        if getattr(args, 'pm_preflash_physical_unloaded', False) != (campaign.get('pm_preflash_load_proof') == 'physically_unloaded'):
            raise ValueError('Runner PM load proof differs from canonical profile')
        from bseed_socket_version_policy import split_manufacturer as _split_board
        if getattr(args, 'ts0726', False) != (_split_board(campaign.get('manufacturer', ''))[0] == 'iedhxgyi'):
            raise ValueError('Runner TS0726 mode differs from canonical profile')
        if args.non_pm and getattr(args, 'ts0726', False):
            raise ValueError('Runner metering exceptions are mutually exclusive')
        policy = require_increasing(campaign)
        if 'avatto_variant' in campaign:
            from avatto_ota import validate_profile, verify_recovery, verify_served_index
            avatto = validate_profile(campaign)
            avatto_source_version = policy['source_version']
            if (args.broker, Path(args.mqtt_config).resolve()) != (
                    campaign['broker'], Path(campaign['mqtt_config']).resolve()):
                raise ValueError('AVATTO runner MQTT settings differ from the private profile')
            if args.mode == 'flash':
                if args.confirm_ieee != args.ieee:
                    raise ValueError('AVATTO flash requires the exact target IEEE confirmation')
                verify_recovery(campaign, avatto)
            if args.mode in ('check', 'flash'):
                verify_served_index(campaign)
        from bseed_pm_meter_waiver import validate as validate_meter_waiver
        if args.waive_preflash_pm != validate_meter_waiver(campaign):
            raise ValueError('PM waiver command/profile mismatch')
    if args.waive_preflash_pm and campaign is None:
        raise ValueError('PM waiver requires canonical campaign profile')
    require_physical_preflight_board(args, campaign)
    load_confirmed = load_confirmation(args, campaign)
    if getattr(args, 'confirm_ieee', None) and (not avatto or args.mode != 'flash'):
        raise ValueError('--confirm-ieee is only used for an AVATTO flash')
    if args.mode == 'flash' and not avatto:
        from bseed_operator_load_policy import require_preserve_state_for_flash
        require_preserve_state_for_flash(campaign)
    if (args.mode == 'flash' and getattr(args, 'pm_preflash_physical_unloaded', False)
            and not load_confirmed and not __import__('bseed_operator_load_policy').connected_load_authorized(campaign)):
        raise ValueError('Legacy PM physical-proof OTA requires preserve-state replan')
    cross_role = campaign is not None and campaign['preflash_role'] != campaign['postflash_role']
    source_profile = campaign
    if not (10 <= args.max_block_bytes <= 100):
        raise AssertionError('OTA maximum data size must be 10..100 bytes')
    response_delay_ms = getattr(args, 'response_delay_ms', None)
    request_timeout_ms = getattr(args, 'request_timeout_ms', 600000)
    if not (response_delay_ms is None or 0 <= response_delay_ms <= 10000):
        raise AssertionError('OTA response delay must be 0..10000 ms')
    if not (60000 <= request_timeout_ms <= 3600000):
        raise AssertionError('OTA request timeout must be 60000..3600000 ms')
    if not (args.check_timeout_seconds >= 70):
        raise AssertionError('OTA check wait must outlast Zigbee2MQTT 60-second device timeout')
    if args.non_pm and args.mode == 'flash':
        from bseed_nonpm_recovery_gate import verify_recovery, verify_transition_recovery
        recovery_gate = verify_transition_recovery if cross_role else verify_recovery
        if (args.max_block_bytes != campaign.get('block_bytes') or
                args.hardware_evidence != str(campaign.get('recovery_evidence', '')) or
                args.preflash_build != campaign.get('preflash_build') or
                args.preflash_relay_physical_mode != campaign.get('preflash_relay_physical_mode')):
            raise ValueError('Runner recovery inputs differ from canonical profile')
        recovery_gate(campaign, confirm_unloaded=load_confirmed)
    elif args.hardware_evidence or (load_confirmed and not (
            args.mode == 'flash' and getattr(args, 'pm_preflash_physical_unloaded', False))):
        raise ValueError('Hardware recovery evidence is non-PM-only; physical PM confirmation requires pinned flash')
    verify_image(args)
    work = Path(args.workdir); work.mkdir(parents=True, exist_ok=True)
    if args.mode == 'check':
        archive_prior_check(work)
    if args.non_pm and args.mode in ('check', 'flash'):
        from bseed_nonpm_link_gate import verify_record
        if not (args.preflash_build and args.preflash_relay_physical_mode):
            raise AssertionError('Missing pinned Client build/policy')
        evidence = work / 'LATEST_LINK_GATE.json'
        if not (evidence.is_file()):
            raise AssertionError('Missing mandatory non-PM link gate; run campaign --mode link-gate')
        gate_profile = dict(device=args.device, ieee=args.ieee, sha256=args.sha256, preflash_build=args.preflash_build)
        after = None
        if args.mode == 'flash':
            checked = work / 'LAST_CHECK.json'
            if not (checked.is_file()):
                raise AssertionError('OTA availability check missing')
            after = json.loads(checked.read_text(encoding='utf8'))['timestamp']
        verify_record(json.loads(evidence.read_text(encoding='utf8')), gate_profile, after=after)
    lock = work / 'ACTIVE_LOCK.json'
    old = json.loads(lock.read_text()) if lock.exists() else {}
    pending = old.get('phase') == 'source_verified_candidate_pending'
    if pending:
        if args.mode not in ('preflight', 'check') or campaign is None:
            raise AssertionError('Candidate-pending forbids flash; fresh exact check is required')
        from bseed_network_campaign_lock import read_lock as read_network_lock
        from bseed_ota_campaign import network_lock_path as shared_network_lock_path
        owner = read_network_lock(shared_network_lock_path(source_profile, required=True))
        if not owner or (owner.get('token'), owner.get('device'), owner.get('ieee'), owner.get('image_sha256'),
                         owner.get('phase')) != (old.get('token'), args.device, args.ieee, args.sha256,
                                                 'source_verified_candidate_pending'):
            raise AssertionError('Candidate-pending requires original intact network lock')
        if (old.get('device'), old.get('ieee'), old.get('sha256')) != (
                args.device, args.ieee, args.sha256):
            raise AssertionError('Candidate-pending work lock identity mismatch')
    elif not new_campaign_allowed(old):
        raise AssertionError('Previous OTA incomplete, failed, or not postflash-accepted; inspect device and reconcile lock manually before another campaign')
    if args.mode == 'check':
        if not (args.index_url):
            raise AssertionError('check requires one-entry index URL')
    config = yaml.safe_load(Path(args.mqtt_config).read_text(encoding='utf-8'))['mqtt']
    base = config.get('base_topic', 'zigbee2mqtt')
    token = 'bseed-ota-' + uuid.uuid4().hex
    state = {'inventory': None, 'info': None, 'bridge': None, 'relay': None,
             'check': None, 'result': None, 'sent': False,
             'network_updates': {}, 'pm_baseline_stamp': None, 'pm_fresh': None,
             'pm_request_started_ms': None, 'avatto_queries': set()}
    ready = threading.Event(); changed = threading.Event(); answered = threading.Event(); fresh_relay = threading.Event()
    log_path = work / ('ota_' + token + '.jsonl')
    def log(event, value):
        item = {'when': timestamp(), 'event': event, 'value': value}
        with log_path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(item, default=str) + '\n')
        print(event, json.dumps(value, default=str)[:1100], flush=True)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=token)
    client.username_pw_set(config.get('user', ''), config.get('password', ''))
    req = base + '/bridge/request/device/ota_update/' + ('check' if args.mode == 'check' else 'update')
    resp = base + '/bridge/response/device/ota_update/' + ('check' if args.mode == 'check' else 'update')
    def on_connect(c, u, flags, reason, props):
        if reason.is_failure: return
        topics = [(base + '/' + suffix, 1) for suffix in (
            'bridge/devices', 'bridge/info', 'bridge/state',
            args.device, 'bridge/logging')]
        # Retained top-level device states are a secondary network-wide OTA
        # observation. The atomic shared network lock remains the authority.
        topics.append((base + '/+', 1))
        topics.append((resp, 1))
        c.subscribe(topics); ready.set()
    def on_message(c, u, message):
        try: data = json.loads(message.payload)
        except (ValueError, UnicodeDecodeError): return
        topic = message.topic
        tail = topic.removeprefix(base + '/')
        if isinstance(data, dict) and '/' not in tail:
            update = data.get('update')
            if isinstance(update, dict) and update.get('state') == 'updating':
                state['network_updates'][tail] = True
            else:
                state['network_updates'].pop(tail, None)
            changed.set()
        if topic == base + '/bridge/devices':
            state['inventory'] = data; changed.set()
        elif topic == base + '/bridge/info':
            state['info'] = data; changed.set()
        elif topic == base + '/bridge/state':
            state['bridge'] = data.get('state') if isinstance(data, dict) else data; changed.set()
        elif topic == base + '/' + args.device:
            if isinstance(data, dict):
                if not message.retain:
                    state['relay'] = data; fresh_relay.set()
                    if state['pm_request_started_ms'] is not None:
                        sample = independently_fresh_pm_sample(
                            data, baseline_ms=state['pm_baseline_stamp'],
                            request_ms=state['pm_request_started_ms'],
                            received_ms=time.time() * 1000)
                        if sample is not None:
                            state['pm_fresh'] = sample
                            changed.set()
                update_state = data.get('update')
                if isinstance(update_state, dict):
                    write_live_status(
                        work, device=args.device, ieee=args.ieee,
                        token=token if state['sent'] else None,
                        phase='ota_running' if update_state.get('state') == 'updating' else 'device_state',
                        update=update_state,
                    )
                if state['sent'] and not message.retain:
                    log('device_state', {k: data.get(k) for k in ('state', 'state_relay', 'power', 'current', 'voltage', 'update')})
                changed.set()
        elif topic == resp and state['sent']:
            if not matches_response(data, token, args.device, args.ieee):
                log('ignored_foreign_response', {'target': (data.get('data') or {}).get('id'), 'transaction': data.get('transaction')}); return
            if avatto and (data.get('transaction') != token or (data.get('status') == 'ok'
                           and (data.get('data') or {}).get('id') != args.ieee)):
                return
            state['result'] = data; log('target_response', data); answered.set()
        elif topic == base + '/bridge/logging' and state['sent']:
            text = str(data.get('message', ''))
            if avatto and args.mode == 'check' and not message.retain:
                from avatto_ota import parse_query
                try:
                    query = parse_query(text, args.ieee)
                except (ValueError, KeyError, TypeError):
                    query = None
                if query is not None:
                    state['avatto_queries'].add(query)
                    changed.set()
            if 'MQTT publish:' not in text and (args.device in text or 'ota' in text.lower()):
                log('z2m_log', {'level': data.get('level'), 'message': text[:400]})
    client.on_connect = on_connect; client.on_message = on_message
    network_lock_path = None
    network_lock_owned = False
    client.connect(args.broker, 1883, 10); client.loop_start()
    try:
        if not (ready.wait(10)):
            raise AssertionError('MQTT subscription failed')
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and not all(state[k] is not None for k in ('inventory', 'info', 'bridge')):
            changed.wait(1); changed.clear()
        if not (state['bridge'] == 'online'):
            raise AssertionError('Bridge not online')
        if not (isinstance(state['inventory'], list) and isinstance(state['info'], dict)):
            raise AssertionError('Missing bridge inventory/info')
        matches = [d for d in state['inventory'] if d.get('ieee_address') == args.ieee]
        if not (len(matches) == 1):
            raise AssertionError('IEEE missing or duplicated')
        d = matches[0]
        if not (d.get('friendly_name') == args.device):
            raise AssertionError('Friendly name does not match IEEE')
        if not ((d.get('manufacturer'), d.get('model_id'), d.get('type')) == (args.manufacturer, args.model, args.role)):
            raise AssertionError('Identity/role mismatch')
        if not (d.get('interview_state') == 'SUCCESSFUL'):
            raise AssertionError('Device interview incomplete')
        historical_stale_basic = False
        if campaign and campaign.get('preflash_build') and d.get('software_build_id') != campaign['preflash_build']:
            from bseed_pm_historical_workroom_source import is_expected_stale_inventory
            if not is_expected_stale_inventory(campaign, d):
                raise ValueError('Live source build differs from version-policy baseline')
            historical_stale_basic = True  # Still must pass fresh ZDO and OTA source checks.
        if not (state['info'].get('permit_join') is False):
            raise AssertionError('Permit join unexpectedly open')
        log('inventory_ok', {k: d.get(k) for k in ('friendly_name', 'ieee_address', 'manufacturer', 'model_id', 'type', 'software_build_id')})
        stock_router = bool(campaign and campaign.get('stock_router_conversion') is True)
        if stock_router:
            from bseed_ota_campaign import stock_router_conversion
            stock_router_conversion(campaign)
        avatto_observation = None
        if avatto:
            from avatto_ota import live_snapshot
            avatto_observation = live_snapshot(campaign, avatto)
            log('avatto_live_source_verified', {'ieee': args.ieee, 'role': avatto_observation['role'],
                                               'relays': avatto_observation['relays']})
        # Read-only relay GET. Clear the freshness flag first: an earlier
        # non-retained message must not end the wait with no relay value. A
        # weak route can drop one GET, so re-send it (at most 3, within 20 s).
        state['relay'] = None
        fresh_relay.clear()
        for _ in range(0 if avatto else RELAY_GET_ATTEMPTS):
            client.publish(base + '/' + args.device + '/get', json.dumps({args.relay_get_key: ''}), qos=1).wait_for_publish(5)
            until = time.monotonic() + RELAY_GET_WAIT_SECONDS
            while time.monotonic() < until and not (fresh_relay.is_set() and
                                                    args.relay_get_key in (state['relay'] or {})):
                changed.wait(0.5); changed.clear()
            if args.relay_get_key in (state['relay'] or {}):
                break
            log('relay_get_retry', {'key': args.relay_get_key})
        relay = state['relay'] or {}
        # Stock Router conversion needs this sample for its postflash
        # comparison across the converter change from state to state_relay.
        if avatto:
            pass  # The raw observation above read every relay endpoint.
        elif not validate_relay_preflight(relay, args.relay_get_key, args.expect_relay,
                                          require_read=stock_router):
            log('relay_get_unverified', {'key': args.relay_get_key, 'expected': args.expect_relay})
        if args.non_pm:
            from bseed_nonpm_relay_policy import BALCONY_LEGACY_POLICY, relay_policy_matches
            if args.preflash_relay_physical_mode == BALCONY_LEGACY_POLICY:
                if campaign is None or not relay_policy_matches(relay, campaign):
                    raise AssertionError('Exact v8 Router legacy-null relay policy not verified')
            elif not (relay.get('relay_physical_mode') == args.preflash_relay_physical_mode):
                raise AssertionError('Non-PM relay policy changed')
        if not avatto and not ((relay.get('device') or {}).get('ieeeAddr') == args.ieee):
            raise AssertionError('Fresh MQTT response IEEE mismatch')
        if historical_stale_basic:
            from bseed_zdo_live import read_node_descriptor
            from bseed_pm_historical_workroom_source import require_fresh_historical_source
            zdo = read_node_descriptor(args.mqtt_config, args.broker, args.ieee,
                                       d['network_address'], timeout=20)
            source = require_fresh_historical_source(campaign, d, relay, zdo)
            log('historical_stale_basic_wire_verified', source)
        if pending or (old.get('phase') == 'source_unchanged_reconciled' and args.mode == 'flash'):
            fresh_id = relay.get('device') or {}
            from bseed_source_build import source_build_matches
            if campaign and (fresh_id.get('type') != campaign['preflash_role'] or
                             not source_build_matches(campaign, fresh_id.get('softwareBuildID'))):
                raise AssertionError('Fresh target source firmware/role changed since source reconciliation')

        meter_input = relay
        if (campaign and campaign.get('require_pm') is True and not stock_router and
                not getattr(args, 'pm_preflash_physical_unloaded', False) and
                not args.waive_preflash_pm):
            # Force an actual PM ZCL read. A fresh relay GET containing cached
            # "power":0 is NOT fresh load evidence. The converter stamps raw
            # measurement arrivals, rather than unrelated composite updates.
            prior_stamp = relay.get('bseed_pm_sample_time_ms')
            state['pm_baseline_stamp'] = prior_stamp if type(prior_stamp) in (int, float) else 0
            state['pm_request_started_ms'] = time.time() * 1000
            state['pm_fresh'] = None
            client.publish(base + '/' + args.device + '/get',
                           json.dumps({'power': ''}), qos=1).wait_for_publish(5)
            meter_deadline = time.monotonic() + 16
            while time.monotonic() < meter_deadline and state['pm_fresh'] is None:
                changed.wait(min(0.3, max(0, meter_deadline - time.monotonic())))
                changed.clear()
            if state['pm_fresh'] is None:
                # Source identity/OTA guards remain mandatory, but watts are
                # deliberately NOT a transfer-admission condition.
                log('pm_telemetry_unavailable_advisory', {'device': args.device})
                meter_input = {}
            else:
                meter_input = {'power': state['pm_fresh']['power']}
        if stock_router:
            power = None
            load_proof = 'stock_meter_advisory_not_independently_fresh'
        elif args.waive_preflash_pm:
            # The operator has accepted unknown load; never misrepresent cached
            # telemetry as a fresh measurement or a 0 W preflight.
            power = None
            load_proof = 'operator_waived_unknown_power'
        elif getattr(args, 'pm_preflash_physical_unloaded', False):
            # No guessed zero watts. The flash-only human physical-unloaded
            # attestation replaces live PM input; postflash metering is mandatory.
            power = None
            load_proof = 'physically_unloaded_confirmed' if args.mode == 'flash' else 'requires_physical_confirmation_at_flash'
        else:
            power = validate_metering_preflight(meter_input, non_pm=args.non_pm, model=args.model,
                manufacturer=args.manufacturer, role=args.role, max_reported_watts=args.max_reported_watts,
                nonpm_router_transition=(args.role == 'Router' and
                    (cross_role or (campaign is not None and
                     campaign.get('non_pm') is True and
                     campaign.get('preflash_role') == 'Router' and
                     campaign.get('postflash_role') == 'Router' and
                     campaign.get('manufacturer') == 'o1jzcxou' and
                     campaign.get('model') == 'TS011F-BS'))),
                ts0726=getattr(args, 'ts0726', False))
            load_proof = 'fresh_pm' if campaign and campaign.get('require_pm') is True else 'board_specific_nonpm'
        if not (not (relay.get('update') or {}).get('state') == 'updating'):
            raise AssertionError('Device OTA already running')
        log('preflight_ok', {'relay': relay.get(args.relay_get_key), 'relay_get_key': args.relay_get_key,
                             'load_proof': load_proof, 'reported_power_w': power, 'fresh_pm_sample': state['pm_fresh'],
                             'voltage_v': relay.get('voltage'), 'image_sha256': args.sha256, 'mode': args.mode})
        if args.mode == 'preflight': return
        if args.mode == 'check':
            query_log = None
            if avatto and 'avatto_query_log' in campaign:
                from avatto_ota import QueryLog
                query_log = QueryLog(campaign['avatto_query_log'])
            payload = {'id': args.ieee, 'url': args.index_url, 'transaction': token}
            state['sent'] = True
            client.publish(req, json.dumps(payload), qos=1).wait_for_publish(5)
            if not (wait_for_check_result(answered, args.check_timeout_seconds)):
                raise AssertionError('Read-only OTA index check timed out before a Zigbee2MQTT result')
            result = state['result'] or {}
            if not (result.get('status') == 'ok' and result.get('data', {}).get('update_available') is True):
                raise AssertionError('OTA check did not offer an update')
            if not (result['data'].get('source') == args.url):
                raise AssertionError('OTA index offered a different image URL')
            if pending and (result.get('transaction') != token or
                            (result.get('data') or {}).get('id') != args.ieee):
                raise AssertionError('Deferred check must return exact transaction and IEEE')
            record = {'device': args.device, 'ieee': args.ieee, 'sha256': args.sha256,
                      'timestamp': time.time(), 'transaction': token, 'response': result}
            if avatto:
                query = (args.manufacturer_code, args.image_type, avatto_source_version)
                if query_log is None:
                    deadline = time.monotonic() + 6
                    while not state['avatto_queries'] and time.monotonic() < deadline:
                        changed.wait(0.3); changed.clear()
                    queries = state['avatto_queries']
                else:
                    queries = query_log.queries(args.ieee)
                if queries != {query}:
                    raise AssertionError('No exact AVATTO source Query Next Image tuple from live check')
                record.update(avatto_observation=avatto_observation, avatto_query=list(query),
                              index_url=args.index_url)
            (work / 'LAST_CHECK.json').write_text(json.dumps(record, indent=2), encoding='utf-8')
            log('check_passed_no_flash', {'status': result['status'], 'data': result.get('data')})
            return
        record = json.loads((work / 'LAST_CHECK.json').read_text(encoding='utf-8'))
        if not (record['device'] == args.device and record['ieee'] == args.ieee and (record['sha256'] == args.sha256)):
            raise AssertionError('Wrong OTA check record')
        if not (time.time() - record['timestamp'] < 1800):
            raise AssertionError('OTA check is older than 30 minutes')
        if not (record['response'].get('status') == 'ok'):
            raise AssertionError('Previous OTA check did not succeed')
        if avatto and (record.get('avatto_observation') != avatto_observation or
                       record.get('index_url') != args.index_url or
                       record.get('avatto_query') != [args.manufacturer_code, args.image_type, avatto_source_version] or
                       (record['response'].get('data') or {}).get('source') != args.url):
            raise AssertionError('AVATTO source state or single-entry index changed since check')
        if old.get('phase') == 'source_unchanged_reconciled':
            reconciled_at = old.get('reconciled_at')
            if (not reconciled_at or record['timestamp'] <=
                    dt.datetime.fromisoformat(reconciled_at).timestamp()):
                raise AssertionError('Flash requires a post-reconciliation OTA check')
        if not (args.mode == 'flash'):
            raise AssertionError()

        # Give retained top-level device states a short bounded window to arrive,
        # then fail closed if any device on the network is already updating.
        changed.wait(1.5); changed.clear()
        inventory_updating = [
            item.get('friendly_name') or item.get('ieee_address')
            for item in state['inventory']
            if isinstance(item, dict)
            and isinstance(item.get('update'), dict)
            and item['update'].get('state') == 'updating'
        ]
        active_updates = sorted(set(
            list(state['network_updates']) + inventory_updating))
        active_updates = unexpected_active_updates(
            active_updates, state['inventory'],
            source_profile.get('concurrent_ota_ieees') or [], args.ieee)
        if active_updates:
            raise RuntimeError(
                'Another Zigbee OTA is active on this network: ' +
                ', '.join(active_updates))

        from bseed_network_campaign_lock import (
            acquire as acquire_network_lock,
            update as update_network_lock,
            MULTI_SLOTS,
        )
        from bseed_ota_campaign import network_lock_path as shared_network_lock_path
        network_lock_path = shared_network_lock_path(source_profile, required=True)
        coordinator = (state['info'].get('coordinator') or {}).get('ieee_address')
        if not coordinator or source_profile['network_id'] != coordinator:
            raise ValueError('Network lock identity must match the live coordinator IEEE')
        acquire_network_lock(
            network_lock_path,
            network_id=source_profile['network_id'],
            token=token,
            device=args.device,
            ieee=args.ieee,
            image_sha256=args.sha256,
            parallel_allowed_ieees=(
                source_profile.get('concurrent_ota_ieees') or []
                if source_profile.get('parallel_ota_max', 1) in (2, *MULTI_SLOTS) else None),
            parallel_ota_max=source_profile.get('parallel_ota_max', 1),
            peer_work_locks=source_profile.get('peer_work_locks'),
            work_lock_path=str(lock),
            legacy_peer_work_lock=source_profile.get('legacy_peer_work_lock'),
            active_peer_work_lock=source_profile.get('active_peer_work_lock'),
            completed_peer_work_lock=source_profile.get('completed_peer_work_lock'),
        )
        network_lock_owned = True

        if source_profile.get('require_pm') is True:
            from bseed_pm_telemetry_guard import begin
            begin(source_profile, token)  # Acknowledged before any OTA request; failures leave telemetry suppressed.
        campaign = {'device': args.device, 'ieee': args.ieee, 'sha256': args.sha256, 'phase': 'preflight', 'token': token, 'started': timestamp(),
                    'network_lock': str(network_lock_path),
                    'preflash_state': {k:relay.get(k) for k in ('state','state_relay','energy','relay_physical_mode')},
                    'relay_get_key':args.relay_get_key}
        if avatto:
            campaign['avatto_preflash'] = avatto_observation
        if old:
            (work / ('LOCK_ARCHIVE_' + token + '.json')).write_text(json.dumps(old, indent=2), encoding='utf-8')
        with lock.open('x' if not lock.exists() else 'w', encoding='utf-8') as handle:
            json.dump(campaign, handle, indent=2)
        campaign['phase'] = 'ota_running'; lock.write_text(json.dumps(campaign, indent=2), encoding='utf-8')
        update_network_lock(network_lock_path, token, 'ota_running')
        payload = update_payload(args.ieee, args.index_url if avatto else args.url, token,
                                 args.max_block_bytes, response_delay_ms, request_timeout_ms)
        state['sent'] = True
        pub = client.publish(req, json.dumps(payload), qos=1)
        if not (pub.rc == mqtt.MQTT_ERR_SUCCESS):
            raise AssertionError('OTA publish failed')
        pub.wait_for_publish(5)
        if not (pub.is_published()):
            raise AssertionError('OTA publish not confirmed')
        log('ota_request_sent', {'ieee': args.ieee, 'image_sha256': args.sha256, 'transaction': token, 'default_maximum_data_size': args.max_block_bytes, 'image_block_response_delay': response_delay_ms, 'image_block_request_timeout': request_timeout_ms})
        write_live_status(
            work, device=args.device, ieee=args.ieee, token=token,
            phase='ota_running', image_sha256=args.sha256,
            request_timeout_ms=request_timeout_ms,
            block_bytes=args.max_block_bytes,
        )
        deadline = time.monotonic() + args.timeout_seconds
        while not answered.wait(15) and time.monotonic() < deadline:
            log('ota_pending', {'elapsed_seconds': int(args.timeout_seconds - max(0, deadline - time.monotonic()))})
        result = state['result'] or {}
        campaign['phase'] = ota_transport_phase(result)
        campaign['response'] = result; campaign['completed'] = timestamp()
        lock.write_text(json.dumps(campaign, indent=2), encoding='utf-8')
        completion = {'completed': campaign['completed']}
        if campaign['phase'] == 'ota_transfer_ok_postflash_unverified':
            from bseed_network_campaign_lock import POSTFLASH_LEASE_SECONDS, POSTFLASH_WATCH_FIELD
            completion[POSTFLASH_WATCH_FIELD] = POSTFLASH_LEASE_SECONDS
        update_network_lock(network_lock_path, token, campaign['phase'], **completion)
        log('ota_final', {'phase': campaign['phase'], 'response': result})
        write_live_status(
            work, device=args.device, ieee=args.ieee, token=token,
            phase=campaign['phase'], response=result,
        )
        if campaign['phase'] != 'ota_transfer_ok_postflash_unverified':
            raise RuntimeError('OTA not confirmed; inspect log/lock before any retry')
        from bseed_ota_lease_retirement import start as start_lease_retirement
        try:
            log('postflash_lease_watch', start_lease_retirement(source_profile, token))
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            log('postflash_lease_watch_failed_keep_ownership', repr(error))
        log('postflash_pending', 'OTA service returned OK; verify firmware build, interview, role, relay and meter separately')
    except BaseException as error:
        if args.mode == 'flash' and 'campaign' in locals() and campaign.get('phase') == 'ota_running':
            campaign['phase'] = 'update_timeout_or_unconfirmed'
            campaign['exception'] = repr(error)
            campaign['completed'] = timestamp()
            lock.write_text(json.dumps(campaign, indent=2), encoding='utf-8')
        if network_lock_owned:
            from bseed_network_campaign_lock import (
                release_preflight_abort,
                update as update_network_lock_on_error,
            )
            if not state['sent']:
                update_network_lock_on_error(
                    network_lock_path, token, 'preflight_abort',
                    exception=repr(error))
                release_preflight_abort(network_lock_path, token)
                network_lock_owned = False
            else:
                phase = ('campaign' in locals() and
                         isinstance(campaign, dict) and
                         campaign.get('phase')) or 'update_timeout_or_unconfirmed'
                update_network_lock_on_error(
                    network_lock_path, token, phase,
                    exception=repr(error))
        write_live_status(
            work, device=args.device, ieee=args.ieee, token=token,
            phase=(campaign.get('phase') if isinstance(locals().get('campaign'), dict)
                   else 'preflight_abort'),
            error=repr(error), ota_was_sent=state['sent'],
        )
        log('campaign_error', {'error': repr(error), 'ota_was_sent': state['sent']})
        raise
    finally:
        client.loop_stop(); client.disconnect()


if __name__ == '__main__':
    main()
