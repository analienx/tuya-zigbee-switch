"""Profile-driven BSEED OTA maintenance entry point; no implicit flash/retry.

Use a PRIVATE profile outside git. `flash` requires exact IEEE typed a second time.
"""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = ('device', 'ieee', 'manufacturer', 'model', 'preflash_role',
            'image', 'sha256', 'url', 'mqtt_config', 'broker', 'workdir',
            'manufacturer_code', 'image_type', 'file_version', 'expect_relay',
            'index_url', 'index_output', 'template_index', 'postflash_role', 'postflash_build')


def validate_pm_mode(data):
    """Fail-closed hardware-class/mode check; runs inside load_profile.

    The PM/non-PM hardware class is derived from the validated board
    identity (manufacturer/model), never from require_pm itself. Custom
    PM campaigns must carry Boolean require_pm=true; custom non-PM
    campaigns must carry Boolean require_pm=false with non_pm=true. Custom
    TS0726 campaigns must carry Boolean require_pm=false; the version policy
    additionally restricts that board to Router-only sealed updates.
    Stock (_TZ3000_* and _TZ3002_*) and other boards keep their existing separate
    contracts and are only subject to the Boolean-type checks here.
    """
    for key in ('require_pm', 'non_pm'):
        if key in data and data[key] is not True and data[key] is not False:
            raise ValueError('Campaign flag %s must be an explicit Boolean' % key)
    manufacturer, model = data.get('manufacturer', ''), data.get('model', '')
    if not isinstance(manufacturer, str) or not isinstance(model, str):
        raise ValueError('Campaign manufacturer/model must be strings')
    custom = not manufacturer.startswith(('_TZ3000_', '_TZ3002_'))
    board = manufacturer.removeprefix('_TZ3000_').removeprefix('_TZ3002_')
    proof = data.get('pm_preflash_load_proof', 'meter')
    if proof not in ('meter', 'physically_unloaded'):
        raise ValueError('PM preflash load proof must be meter or physically_unloaded')
    if proof == 'physically_unloaded' and not ((custom and board == 'b28wrpvx' and
            model == 'TS011F-BS-PM' and data.get('require_pm') is True and
            data.get('non_pm') is not True) or stock_client_conversion(data)):
        raise ValueError('Physical PM preflash load proof only for exact custom PM socket '
                         'or a stock PM Client conversion')
    if custom and board == 'b28wrpvx':
        if model != 'TS011F-BS-PM' or data.get('require_pm') is not True or data.get('non_pm') is True:
            raise ValueError('Custom PM campaign b28wrpvx/TS011F-BS-PM requires matching board/model,'
                             ' explicit Boolean require_pm=true and no non-PM mode')
        return True
    if custom and board == 'o1jzcxou':
        if model != 'TS011F-BS' or data.get('non_pm') is not True or data.get('require_pm') is not False or data.get('preflash_build') is None or not data.get('preflash_relay_physical_mode'):
            raise ValueError('Non-PM requires explicit require_pm=false, preflash_build and preflash_relay_physical_mode')
        return False
    if custom and board == 'iedhxgyi':
        if model != 'TS0726-3-BS' or data.get('require_pm') is not False:
            raise ValueError('TS0726 campaign iedhxgyi/TS0726-3-BS requires matching board/model and explicit Boolean require_pm=false')
        return False
    return data.get('require_pm')


STOCK_PM_MANUFACTURER = '_TZ3000_b28wrpvx'
STOCK_PM_MODEL = 'TS011F'


def stock_client_conversion(data):
    """Validated stock PM socket -> custom PM mains Client in one OTA.

    Stock PM lacks a fresh-sample converter stamp. The default path uses
    verified relay OFF or physical unplugged proof. Two explicit 2026-11-22
    pinned ON-relay canaries instead accept operator-authorized unknown load,
    without a relay SET or fabricated meter data. Their exact native/wrapper
    hashes are checked in the loaded-canary authority and version policy.
    """
    value = data.get('stock_client_conversion')
    if value is None or value is False:
        return False
    if value is not True:
        raise ValueError('stock_client_conversion must be an explicit Boolean')
    from bseed_stock_client_loaded_canary import authorized as loaded_authorized
    loaded = loaded_authorized(data)
    expected = {'manufacturer': STOCK_PM_MANUFACTURER, 'model': STOCK_PM_MODEL,
                'preflash_role': 'Router', 'postflash_role': 'EndDevice', 'require_pm': True,
                'pm_preflash_load_proof': 'meter' if loaded else 'physically_unloaded'}
    for key, want in expected.items():
        if data.get(key) != want:
            raise ValueError('stock_client_conversion requires %s=%r' % (key, want))
    if data.get('non_pm') is True or data.get('force_test_transition') is True:
        raise ValueError('stock_client_conversion is a PM board, non-FORCE route')
    if not data.get('native_image') or not data.get('native_sha256'):
        raise ValueError('stock_client_conversion requires native_image and native_sha256')
    if data.get('preflash_build') not in (None, ''):
        raise ValueError('Stock firmware has no custom build; do not pin a preflash_build')
    return True


def stock_router_conversion(data):
    """General stock PM Router conversion, with exact sealed image and relay baseline."""
    selected = data.get('stock_router_conversion', False)
    if selected is False:
        return False
    if selected is not True:
        raise ValueError('stock_router_conversion must be Boolean')
    expected = {
        'manufacturer': STOCK_PM_MANUFACTURER, 'model': STOCK_PM_MODEL,
        'preflash_role': 'Router', 'postflash_role': 'Router',
        'image_type': 54179, 'require_pm': True, 'non_pm': False,
        'relay_state_policy': 'preserve', 'auto_relay_off': False,
        'operator_connected_load_risk_accepted': True,
        'relay_get_key': 'state', 'postflash_relay_get_key': 'state_relay',
        'pm_preflash_load_proof': 'meter',
        'postflash_manufacturer': 'b28wrpvx', 'postflash_model': 'TS011F-BS-PM',
    }
    for key, value in expected.items():
        if data.get(key) != value:
            raise ValueError('Stock Router conversion requires %s=%r' % (key, value))
    if (str(data.get('file_version')).lower() != '0xffffffff' or
            data.get('expect_relay') not in ('ON', 'OFF') or
            data.get('preflash_build') is not None or
            data.get('force_test_transition') is True or
            data.get('stock_client_conversion') is True or
            not data.get('native_image') or not data.get('native_sha256')):
        raise ValueError('Invalid stock Router conversion profile')
    return True


def load_profile(path):
    source = Path(path).expanduser().resolve()
    if source.is_relative_to(ROOT):
        raise ValueError('Private OTA profile must be outside the repository')
    data = json.loads(source.read_text(encoding='utf8'))
    missing = [key for key in REQUIRED if not data.get(key) and data.get(key) != 0]
    if missing: raise ValueError('Missing profile fields: ' + ', '.join(missing))
    if not str(data['ieee']).startswith('0x') or len(data['ieee']) != 18:
        raise ValueError('Expected full 0x-prefixed IEEE address')
    if data['postflash_role'] not in ('EndDevice', 'Router'):
        raise ValueError('Unexpected postflash role')
    if 'force_test_transition' in data and data['force_test_transition'] is not True and data['force_test_transition'] is not False:
        raise ValueError('force_test_transition must be an explicit Boolean')
    if data.get('force_test_transition') is True and (not data.get('native_image') or not data.get('native_sha256')):
        raise ValueError('force-test transition requires native_image and native_sha256')
    if 'stock_router_conversion' in data and data['stock_router_conversion'] is not True and \
            data['stock_router_conversion'] is not False:
        raise ValueError('stock_router_conversion must be an explicit Boolean')
    if data.get('stock_router_conversion') is True:
        if data.get('force_test_transition') is True:
            raise ValueError('stock_router_conversion and force_test_transition are mutually exclusive')
        if data.get('preflash_role') != 'Router' or data.get('postflash_role') != 'Router':
            raise ValueError('stock_router_conversion keeps the Router role unchanged')
        if not data.get('require_pm'):
            raise ValueError('stock_router_conversion is a PM-board-only path')
        if not str(data.get('manufacturer', '')).startswith(('_TZ3000_', '_TZ3002_')):
            raise ValueError('stock_router_conversion requires the stock manufacturer identity')
        if not data.get('native_image') or not data.get('native_sha256'):
            raise ValueError('stock_router_conversion requires native_image and native_sha256')
        if data.get('pm_settings_baseline'):
            raise ValueError('stock_router_conversion cannot carry a prior settings baseline')
    for key in ('image', 'mqtt_config', 'workdir', 'index_output', 'template_index'):
        data[key] = str(Path(data[key]).expanduser().resolve())
    if data.get('native_image'):
        data['native_image'] = str(Path(data['native_image']).expanduser().resolve())
    if data.get('network_lock_dir'):
        data['network_lock_dir'] = str(
            Path(data['network_lock_dir']).expanduser().resolve())
    if Path(data['index_output']).resolve().is_relative_to(ROOT):
        raise ValueError('Private OTA index must not be inside repository')
    if Path(data['workdir']).resolve().is_relative_to(ROOT):
        raise ValueError('Private logs and OTA lock must not be inside repository')
    if data.get('network_lock_dir') and Path(data['network_lock_dir']).is_relative_to(ROOT):
        raise ValueError('Network lock authority must not be inside repository')
    validate_pm_mode(data)
    stock_client_conversion(data)
    stock_router_conversion(data)
    import bseed_relay_auto_off
    bseed_relay_auto_off.validate(data)
    import bseed_relay_state_policy
    bseed_relay_state_policy.validate(data)
    from bseed_pm_meter_waiver import validate as validate_meter_waiver
    validate_meter_waiver(data)
    from bseed_ota_block_policy import check_block_bytes, default_block_bytes
    if data.get('block_bytes') is None:
        data['block_bytes'] = default_block_bytes(data)
    check_block_bytes(data)
    if preserve_state(data):
        relay_endpoints(data)
        post_ota_configure(data)
    join_total_seconds(data)  # also validates join_mode
    if (data.get('force_test_transition') is True and data.get('non_pm') is True and
            data.get('device') == 'BedroomSocketCabinetRight' and
            data.get('ieee') == '0xa4c13824a7005afb'):
        if int(data.get('block_bytes', 0)) != 32:
            raise ValueError('Bedroom non-PM FORCE canary requires 32-byte OTA blocks')
        if int(data.get('response_delay_ms', 0)) < 1200:
            raise ValueError('Bedroom non-PM FORCE canary requires at least 1200 ms response pacing')
        if int(data.get('request_timeout_ms', 0)) < 1800000:
            raise ValueError('Bedroom non-PM FORCE canary requires at least 1800000 ms per-request timeout')
        if int(data.get('monitor_seconds', 0)) < 14400:
            raise ValueError('Bedroom non-PM FORCE canary requires at least 14400 s overall monitor')
    data['_profile_path'] = str(source)
    return data


STATE_SNAPSHOT = 'DEVICE_STATE_SNAPSHOT.json'
from bseed_join_policy import DEFAULT_TOTAL_SECONDS as DEFAULT_JOIN_TOTAL_SECONDS


def _optional_boolean(profile, key):
    value = profile.get(key)
    if value is not None and value is not True and value is not False:
        raise ValueError(key + ' must be an explicit Boolean')
    return value


def preserve_state(profile):
    """Snapshot group membership before the OTA and restore it afterwards."""
    return _optional_boolean(profile, 'preserve_device_state') is True


def relay_endpoints(profile):
    """Relay (and Groups) endpoint before and after the image, per board layout."""
    from bseed_z2m_device_state import default_relay_endpoint
    before = profile.get('preflash_relay_endpoint')
    if before is None:
        before = default_relay_endpoint(profile['manufacturer'], profile['model'])
    after = profile.get('postflash_relay_endpoint')
    if after is None:
        after = default_relay_endpoint(profile.get('postflash_manufacturer') or 'custom',
                                       profile.get('postflash_model') or profile['model'])
    for value in (before, after):
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 240:
            raise ValueError('Relay endpoints must be integers 1..240')
    return before, after


def post_ota_configure(profile):
    """A role change erases the device's reporting setup while Zigbee2MQTT still
    lists it as configured. PM Clients get theirs from bseed_pm_provision."""
    value = _optional_boolean(profile, 'post_ota_configure')
    if value is not None:
        return value
    return ((profile['preflash_role'] != profile['postflash_role'] or
             stock_router_conversion(profile)) and profile['postflash_role'] == 'Router')


def join_total_seconds(profile):
    """Whole-campaign permit-join time. Network-wide windows default to, and
    may not exceed, MAX_NETWORK_WIDE_SECONDS; a larger value is refused when
    the profile loads instead of being cut silently when the window opens."""
    from bseed_join_policy import (DEFAULT_WINDOW_SECONDS, MAX_NETWORK_WIDE_SECONDS,
                                   MAX_SCOPED_TOTAL_SECONDS, MIN_WINDOW_SECONDS)
    network_wide = join_mode(profile, strict=False) == 'network-wide'
    value = profile.get('join_total_seconds', DEFAULT_JOIN_TOTAL_SECONDS)
    if (not isinstance(value, int) or isinstance(value, bool) or
            not MIN_WINDOW_SECONDS <= value <= MAX_SCOPED_TOTAL_SECONDS):
        raise ValueError('join_total_seconds must be an integer %d..%d'
                         % (MIN_WINDOW_SECONDS, MAX_SCOPED_TOTAL_SECONDS))
    if value < int(profile.get('join_seconds', DEFAULT_WINDOW_SECONDS)):
        raise ValueError('join_total_seconds must cover at least one join_seconds window')
    if network_wide and value > MAX_NETWORK_WIDE_SECONDS:
        raise ValueError('join_total_seconds may be at most %d for a network-wide window'
                         % MAX_NETWORK_WIDE_SECONDS)
    return value


JOIN_MODES = ('network-wide', 'scoped')


def join_mode(profile, strict=True):
    """How the post-OTA rejoin window is opened.

    Only a role migration (preflash_role != postflash_role) needs a fresh
    association and therefore a permit-join window at all; a same-role
    update rejoins with its retained key, so it has no join mode and may not
    request one.

    network-wide (default for role migrations): coordinator and every Router
    permit joining until one deadline, at most the rejoin tool's network-wide
    budget, closing at once on a foreign join. Owner experience 2026-11-18:
    windows scoped to one parent Router never got WindowLeft or CabinetL
    back; opening the whole network did. scoped: only the Router named by
    join_via permits joining (explicit opt-in).
    """
    if profile.get('preflash_role') == profile.get('postflash_role'):
        if profile.get('join_mode') is not None:
            raise ValueError('join_mode is only for a role migration that needs a fresh association')
        return None
    # A profile written for the old contract (join_via, no join_mode) meant
    # "scoped through this Router", which the owner no longer wants. Never
    # widen it silently and never keep it scoped silently: opening a window
    # needs an explicit choice (strict). Loading it for other modes (metadata,
    # postflash) still works, budgeted like a scoped profile.
    if profile.get('join_via') and profile.get('join_mode') is None:
        if strict:
            raise ValueError('Profile names join_via but no join_mode: set join_mode to '
                             '"network-wide" (owner default) or "scoped"')
        return 'scoped'
    mode = profile.get('join_mode', 'network-wide')
    if mode not in JOIN_MODES:
        raise ValueError('join_mode must be one of %s' % ', '.join(JOIN_MODES))
    if mode == 'scoped' and not profile.get('join_via'):
        raise ValueError('join_mode scoped requires a verified Router name: join_via')
    return mode


def state_snapshot_cmd(profile, evidence):
    before, _ = relay_endpoints(profile)
    return [sys.executable, '-u', str(ROOT/'helper_scripts/bseed_z2m_device_state.py'), 'snapshot',
            '--device', profile['device'], '--ieee', profile['ieee'],
            '--relay-endpoint', str(before), '--mqtt-config', profile['mqtt_config'],
            '--broker', profile['broker'], '--output', str(evidence)]


def state_restore_cmd(profile, confirmation, evidence):
    if confirmation != profile['ieee']:
        raise ValueError('Confirm exact IEEE to restore device state')
    _, after = relay_endpoints(profile)
    cmd = [sys.executable, '-u', str(ROOT/'helper_scripts/bseed_z2m_device_state.py'), 'restore',
           '--device', profile['device'], '--ieee', profile['ieee'], '--confirm-ieee', confirmation,
           '--relay-endpoint', str(after),
           '--snapshot', str(Path(profile['workdir']) / STATE_SNAPSHOT),
           '--mqtt-config', profile['mqtt_config'], '--broker', profile['broker'],
           '--output', str(evidence)]
    if post_ota_configure(profile):
        cmd.append('--configure')
    return cmd


def take_state_snapshot(profile):
    """Runs before any firmware write. A resumed campaign keeps its first,
    pre-OTA snapshot: a later one would record the already-lost state."""
    if not preserve_state(profile):
        print('STATE_PRESERVATION_DISABLED groups and reporting are not snapshotted', flush=True)
        return 0
    path = Path(profile['workdir']) / STATE_SNAPSHOT
    if path.exists():
        print('STATE_SNAPSHOT_REUSED', path, flush=True)
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    return subprocess.call(state_snapshot_cmd(profile, path))


def restore_device_state(profile, confirmation):
    if not preserve_state(profile):
        return 0
    if not (Path(profile['workdir']) / STATE_SNAPSHOT).is_file():
        print('STATE_SNAPSHOT_MISSING no pre-OTA snapshot to restore from', flush=True)
        return 3
    import uuid
    evidence = Path(profile['workdir']) / ('state_restore_' + uuid.uuid4().hex + '.json')
    print('PRIVATE_EVIDENCE', evidence, flush=True)
    return subprocess.call(state_restore_cmd(profile, confirmation, evidence))


def make_index(profile):
    image = Path(profile['image']).read_bytes()
    if hashlib.sha256(image).hexdigest() != profile['sha256']:
        raise ValueError('Image SHA256 mismatch; no OTA index generated')
    candidates = json.loads(Path(profile['template_index']).read_text(encoding='utf8'))
    if not isinstance(candidates, list): raise ValueError('Template index must be JSON list')
    matches = [item for item in candidates if item.get('manufacturerCode') == int(profile['manufacturer_code'])
               and item.get('imageType') == int(profile['image_type'])
               and profile['manufacturer'] in item.get('manufacturerName', [])]
    if len(matches) != 1: raise ValueError('Must identify exactly one matching template index entry')
    from bseed_targeted_z2m_ota import verify_image
    from types import SimpleNamespace
    image_args = SimpleNamespace(image=profile['image'], native_image=profile.get('native_image'),
                sha256=profile['sha256'], url=profile['url'],
                manufacturer_code=int(profile['manufacturer_code']), image_type=int(profile['image_type']),
                file_version=int(str(profile['file_version']), 0), non_pm=profile.get('non_pm') is True)
    _, header = verify_image(image_args)
    from bseed_socket_version_policy import require_increasing
    require_increasing(profile)
    entry = dict(matches[0])
    if profile.get('force_test_transition') is True:
        entry['fileVersion'] = image_args.file_version
    elif entry.get('fileVersion') != image_args.file_version:
        raise ValueError('Template entry version differs from signed-off OTA header')
    entry.update(fileName=Path(profile['image']).name, fileSize=len(image),
                 url=profile['url'], sha512=hashlib.sha512(image).hexdigest())
    destination = Path(profile['index_output'])
    destination.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps([entry], indent=2) + '\n'
    if destination.exists() and destination.read_text(encoding='utf8') != content:
        raise ValueError('Refusing to overwrite a different private index: ' + str(destination))
    destination.write_text(content, encoding='utf8')
    return {'file': str(destination), 'image_sha256': profile['sha256'],
            'image_size': len(image), 'manufacturer_code': header[4], 'image_type': header[5]}


def network_lock_path(profile, *, required=False):
    configured = any(profile.get(k) is not None for k in (
        'network_lock_dir', 'network_id', 'network_lock_shared'))
    if not (required or configured):
        return None
    from bseed_network_campaign_lock import require_profile_authority
    path = require_profile_authority(profile)
    if path.resolve().is_relative_to(ROOT):
        raise ValueError('Network lock authority must be private/outside repository')
    return path


def accept_candidate(profile):
    """postflash_candidate after post-reboot relay verification/recovery."""
    from bseed_stock_client_loaded_canary import restore_pinned_on_after_rejoin
    restore_pinned_on_after_rejoin(profile, "before_acceptance")
    from bseed_relay_postflash_restore import restore_preserved_on
    restore_preserved_on(profile, "before_acceptance")
    import bseed_relay_state_policy
    bseed_relay_state_policy.verify_after_flash(profile)
    record_postflash_candidate(profile)
    import bseed_relay_auto_off
    if bseed_relay_auto_off.enabled(profile):
        bseed_relay_auto_off.restore_after_acceptance(profile)


def auto_relay_off_then_check(profile):
    """Never disable socket power. Pinned stock canaries get a read-only OTA check."""
    import bseed_relay_auto_off
    if bseed_relay_auto_off.enabled(profile):
        raise ValueError('Automatic relay-OFF prohibited for OTA')
    from bseed_stock_client_loaded_canary import authorized as loaded_authorized
    return subprocess.call(runner_args(profile, 'check')) if loaded_authorized(profile) else 0


def verify_nonpm_link_after_final_check(profile, run=subprocess.call):
    """A fresh OTA check invalidates the earlier pre-check link gate.

    Re-run the full spaced, target-correlated link gate *after* the last check
    and before OTA admission. Failure is terminal and sends no OTA bytes.
    """
    if profile.get('non_pm') is not True:
        return 0
    command = [sys.executable, '-u',
               str(ROOT / 'helper_scripts/bseed_nonpm_link_gate.py'),
               '--profile', profile['_profile_path']]
    status = run(command)
    if status:
        print('POST_CHECK_LINK_GATE_FAILED_NO_FLASH', status, flush=True)
    return status


def load_confirmation(profile, human):
    """(confirmed, relay_off_record): the human attestation, or this flash's fresh verified-OFF record."""
    if human:
        return True, None
    import bseed_relay_auto_off
    if (bseed_relay_auto_off.enabled(profile) and bseed_relay_auto_off.proof(profile) == 'relay_off'
            and bseed_relay_auto_off.verified_off_record(profile)):
        return True, bseed_relay_auto_off.record_path(profile)
    return False, None


def record_postflash_candidate(profile):
    """Record software evidence without granting hardware acceptance or releasing
    network ownership. A passing postflash probe never authorizes another OTA."""
    from bseed_network_campaign_lock import read_lock, update
    work_lock = Path(profile['workdir']) / 'ACTIVE_LOCK.json'
    if not work_lock.is_file():
        raise RuntimeError('Campaign work lock missing at postflash acceptance')
    record = json.loads(work_lock.read_text(encoding='utf8'))
    token = record.get('token')
    if not token:
        raise RuntimeError('Campaign work lock missing token')
    if record.get('phase') not in (
            'ota_transfer_ok_postflash_unverified', 'postflash_candidate'):
        raise RuntimeError('Campaign is not eligible for postflash acceptance')
    network_path = network_lock_path(profile, required=True)
    network = read_lock(network_path)
    if not network or network.get('token') != token:
        raise RuntimeError('Network campaign lock token mismatch')
    for field, expected in (('device', profile['device']), ('ieee', profile['ieee']),
                            ('image_sha256', profile['sha256'])):
        if network.get(field) != expected:
            raise RuntimeError('Network campaign identity mismatch: ' + field)
    record['phase'] = 'postflash_candidate'
    record['candidate_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
    work_lock.write_text(json.dumps(record, indent=2), encoding='utf8')
    update(network_path, token, 'postflash_candidate',
           candidate_at=record['candidate_at'])
    return True


def runner_args(profile, mode, *, confirm_unloaded=False, relay_off_record=None):
    keys = [('device','device'), ('ieee','ieee'), ('manufacturer','manufacturer'),
            ('model','model'), ('preflash_role','role'), ('image','image'),
            ('sha256','sha256'), ('url','url'), ('mqtt_config','mqtt-config'),
            ('broker','broker'), ('workdir','workdir'),
            ('manufacturer_code','manufacturer-code'), ('image_type','image-type'),
            ('file_version','file-version'), ('expect_relay','expect-relay'),
            ('index_url','index-url')]
    cmd = [sys.executable, '-u', str(ROOT/'helper_scripts/bseed_targeted_z2m_ota.py'),
           '--mode', mode]
    for key, flag in keys: cmd.extend(['--' + flag, str(profile[key])])
    if profile.get('_profile_path'):
        cmd.extend(['--campaign-profile', profile['_profile_path']])
    if profile.get('native_image'):
        cmd.extend(['--native-image', str(profile['native_image'])])
    if profile.get('relay_get_key'):
        cmd.extend(['--relay-get-key', profile['relay_get_key']])
    if profile.get('max_reported_watts') is not None:
        cmd.extend(['--max-reported-watts', str(profile['max_reported_watts'])])
    if profile.get('operator_waive_preflash_pm') is True:
        cmd.append('--waive-preflash-pm')
    if profile.get('pm_preflash_load_proof') == 'physically_unloaded':
        cmd.append('--pm-preflash-physical-unloaded')
        if mode == 'flash' and confirm_unloaded:
            cmd.append('--confirm-load-unplugged')
    if mode == 'flash' and relay_off_record:
        cmd.extend(['--relay-off-record', str(relay_off_record)])
    if profile.get('non_pm') is True:
        cmd.append('--non-pm')
        if mode == 'flash':
            cmd.extend(['--hardware-evidence', str(profile.get('recovery_evidence', ''))])
            if confirm_unloaded: cmd.append('--confirm-load-unplugged')
        for key, flag in [('preflash_build','preflash-build'),('preflash_relay_physical_mode','preflash-relay-physical-mode')]:
            if key not in profile: raise ValueError('Non-PM link gate requires '+key)
            cmd.extend(['--'+flag,str(profile[key])])
    from bseed_socket_version_policy import split_manufacturer as _split_board
    if _split_board(profile.get('manufacturer', ''))[0] == 'iedhxgyi':
        if profile.get('non_pm') is True:
            raise ValueError('TS0726 campaigns must not set the socket non-PM mode')
        cmd.append('--ts0726')
    for key, flag in [('block_bytes','max-block-bytes'), ('check_timeout_seconds','check-timeout-seconds'),
                       ('monitor_seconds','timeout-seconds'), ('response_delay_ms','response-delay-ms'),
                       ('request_timeout_ms','request-timeout-ms')]:
        if key in profile: cmd.extend(['--' + flag, str(profile[key])])
    return cmd


def rejoin_cmd(profile, confirmation, evidence_path):
    from bseed_join_policy import DEFAULT_WINDOW_SECONDS
    stock_router = stock_router_conversion(profile)
    if profile['preflash_role'] == profile['postflash_role'] and not stock_router:
        raise ValueError('Rejoin window is only for an explicit cross-role OTA')
    total = join_total_seconds(profile)
    if stock_router:
        from bseed_join_policy import MAX_NETWORK_WIDE_SECONDS
        if total > MAX_NETWORK_WIDE_SECONDS:
            raise ValueError('Stock Router rejoin exceeds network-wide budget')
        via = ['--network-wide', '--from-role', 'Router', '--stock-router-profile',
               str(Path(profile['workdir']) / 'profile.json')]
    elif join_mode(profile) == 'scoped':
        via = ['--permit-via', profile['join_via']]
    else:
        via = ['--network-wide', '--from-role', profile['preflash_role']]
    return [sys.executable, '-u', str(ROOT/'helper_scripts/bseed_z2m_rejoin_window.py'),
            '--target', profile['device'], '--ieee', profile['ieee'],
            '--confirm-ieee', confirmation, *via,
            '--seconds', str(profile.get('join_seconds', DEFAULT_WINDOW_SECONDS)),
            '--total-seconds', str(total),
            '--expect-build', profile['postflash_build'], '--expect-role', profile['postflash_role'],
            '--mqtt-config', profile['mqtt_config'], '--broker', profile['broker'],
            '--campaign-lock', str(Path(profile['workdir'])/'ACTIVE_LOCK.json'),
            '--output', str(evidence_path)]


def metadata_cmd(profile, confirmation, evidence):
    cmd = [sys.executable, '-u', str(ROOT/'helper_scripts/bseed_z2m_metadata_refresh.py'),
            '--device', profile['device'], '--ieee', profile['ieee'], '--confirm-ieee', confirmation,
            '--expect-role', profile['postflash_role'], '--expect-build', profile['postflash_build'],
            '--mqtt-config', profile['mqtt_config'], '--broker', profile['broker'], '--output', str(evidence)]
    if stock_router_conversion(profile):
        cmd.extend(['--expect-manufacturer', profile['postflash_manufacturer'],
                    '--expect-model', profile['postflash_model']])
    return cmd


def postflash_cmd(profile, evidence):
    cmd = [sys.executable, '-u', str(ROOT/'helper_scripts/bseed_z2m_postflash_verify.py'),
            '--device', profile['device'], '--ieee', profile['ieee'],
            '--expect-role', profile['postflash_role'], '--expect-build', profile['postflash_build'],
            '--mqtt-config', profile['mqtt_config'], '--broker', profile['broker'],
            '--output', str(evidence), '--observe-seconds', str(profile.get('observe_seconds', 20))]
    if profile.get('require_pm'):
        cmd.append('--require-pm')
        if profile['postflash_role'] == 'Router':
            cmd.extend(['--pm-audit-seconds', pm_audit_seconds(profile), *pm_audit_ssh_options(profile)])
    from bseed_converter_gate import converter_copy
    converter = converter_copy(profile)
    if converter: cmd.extend(['--converter', converter])
    if profile.get('ota_version_check'): cmd.append('--ota-version-check')
    if profile['preflash_role']==profile['postflash_role']:
        cmd.extend(['--preflash-lock',str(Path(profile['workdir'])/'ACTIVE_LOCK.json'),
                    '--expected-image-sha256',str(profile['sha256']),
                    '--relay-get-key',str(profile.get('postflash_relay_get_key', profile.get('relay_get_key','state')))])
    if stock_router_conversion(profile):
        cmd.extend(['--preflash-relay-get-key', 'state'])
    return cmd




def reinterview_cmd(profile, confirmation, evidence):
    """Only after confirmed same-role OTA OK, never after an ABORT or role transition."""
    if profile['preflash_role'] != profile['postflash_role']:
        raise ValueError('Cross-role OTA follows scoped rejoin and metadata workflow')
    if confirmation != profile['ieee']:
        raise ValueError('Confirm exact IEEE for target-only post-OTA interview')
    lock = Path(profile['workdir']) / 'ACTIVE_LOCK.json'
    if stock_router_conversion(profile):
        from bseed_z2m_postota_reinterview import validate_campaign
        validate_campaign(json.loads(lock.read_text(encoding='utf8')),
                          profile['ieee'], profile['device'], profile['sha256'])
        # A reachable socket can still have the stock identity cached.
        return metadata_cmd(profile, confirmation, evidence)
    cmd=[sys.executable,'-u',str(ROOT/'helper_scripts/bseed_z2m_postota_reinterview.py')]
    for key,flag in [('device','device'),('ieee','ieee'),('manufacturer','manufacturer'),
                     ('model','model'),('postflash_role','expect-role'),('postflash_build','expect-build'),
                     ('mqtt_config','mqtt-config'),('broker','broker')]:
        cmd.extend(['--'+flag,str(profile[key])])
    for key,flag in [('postflash_manufacturer','manufacturer'),('postflash_model','model')]:
        if profile.get(key):
            cmd[cmd.index('--'+flag)+1]=str(profile[key])
    cmd.extend(['--image-sha256',str(profile['sha256'])])
    cmd.extend(['--confirm-ieee',confirmation,'--campaign-lock',
                str(lock),'--output',str(evidence),
                '--settle-seconds',str(profile.get('postota_settle_seconds',10))])
    return cmd


def provision_cmd(profile, confirmation, evidence):
    """Explicit per-device PM repair; returns a command, never runs implicitly on status."""
    if not profile.get('require_pm'): raise ValueError('Not a PM campaign')
    if profile['postflash_role'] != 'EndDevice':
        raise ValueError('Client-only PM provision: Router requires separate verified configuration')
    if confirmation != profile['ieee']: raise ValueError('Confirm exact IEEE to provision PM')
    if not profile.get('pm_ssh_host') or not profile.get('pm_ssh_key'):
        raise ValueError('PM campaign requires private pm_ssh_host and pm_ssh_key')
    cmd = [sys.executable, '-u', str(ROOT/'helper_scripts/bseed_pm_provision.py'),
           '--device', profile['device'], '--ieee', profile['ieee'],
           '--confirm-ieee', confirmation, '--expect-role', profile['postflash_role'],
           '--expect-build', profile['postflash_build'], '--mqtt-config', profile['mqtt_config'],
           '--broker', profile['broker'], '--ssh-host', profile['pm_ssh_host'],
           '--ssh-key', profile['pm_ssh_key'], '--output', str(evidence),
           '--max-writes', str(profile.get('pm_max_writes', 4)),
           '--observe-seconds', str(profile.get('pm_observe_seconds', 135)), '--apply']
    if profile.get('pm_allow_configure'): cmd.append('--allow-configure')
    if profile.get('pm_expected_idle'): cmd.append('--expect-idle')
    return cmd


def pm_audit_seconds(profile):
    seconds = profile.get('pm_audit_seconds', 85)
    if type(seconds) is not int or not 60 <= seconds <= 420:
        raise ValueError('PM audit requires 60..420 observation seconds')
    return str(seconds)


def pm_audit_ssh_options(profile):
    if not profile.get('pm_ssh_host') or not profile.get('pm_ssh_key'):
        raise ValueError('Private PM SSH settings required')
    options = ['--ssh-host', profile['pm_ssh_host'], '--ssh-key', profile['pm_ssh_key']]
    if profile.get('pm_settings_baseline'):
        options.extend(['--baseline', profile['pm_settings_baseline']])
    return options


def role_audit_cmd(profile, evidence):
    if not profile.get('require_pm'): raise ValueError('PM role audit requires a PM profile')
    cmd=[sys.executable,'-u',str(ROOT/'helper_scripts/bseed_pm_role_audit.py'),
         '--device',profile['device'],'--ieee',profile['ieee'],
         '--expect-role',profile['postflash_role'],'--expect-build',profile['postflash_build'],
         '--mqtt-config',profile['mqtt_config'],'--broker',profile['broker'],
         '--observe-seconds',pm_audit_seconds(profile),'--output',str(evidence),
         *pm_audit_ssh_options(profile)]
    return cmd



def verify_stock_router_wrapper(profile, router_entry):
    """Prove the stock-facing wrapper carries exactly the sealed native Router bytes.

    A brand-new stock device's own OTA client only ever requests its stock
    manufacturer/image-type/version tuple; it has no way to request the real
    custom identity, so the sealed native image must travel inside a wrapper
    that only changes the OTA header's image type and file version (never the
    payload) to that stock-accepted tuple. Byte-identical to the historical
    from_tuya.ota transform in make_bseed_ts011f_pm_v8.sh.
    """
    from bseed_ota_identity import parse_ota_header
    if not profile.get('native_image') or not Path(profile['native_image']).is_file():
        raise ValueError('Stock Router conversion requires the sealed native image file')
    native = Path(profile['native_image']).read_bytes()
    native_sha256 = hashlib.sha256(native).hexdigest()
    if native_sha256 != profile.get('native_sha256'):
        raise ValueError('Native image bytes differ from the declared native_sha256')
    native_header = parse_ota_header(native)
    if (native_sha256, native_header['image_type'], profile['postflash_build']) != (
            router_entry.get('sha256'), router_entry.get('imageType'), router_entry.get('build')):
        raise ValueError('Native Router image differs from the validated matrix')
    wrapper = Path(profile['image']).read_bytes()
    wrapper_header = parse_ota_header(wrapper)
    if hashlib.sha256(wrapper).hexdigest() != profile['sha256']:
        raise ValueError('Stock wrapper bytes differ from the declared sha256')
    if (wrapper_header['manufacturer_code'], wrapper_header['image_type'],
            wrapper_header['file_version']) != (
            native_header['manufacturer_code'], int(profile['image_type']),
            int(str(profile['file_version']), 0)):
        raise ValueError('Stock wrapper header does not match the declared transport tuple')
    if int(str(profile['file_version']), 0) != 0xFFFFFFFF:
        raise ValueError('Stock wrapper file version must be the max-version sentinel')
    if len(native) != len(wrapper) or native[56:] != wrapper[56:]:
        raise ValueError('Stock wrapper must preserve the entire sealed native payload')
    changed = [i for i in range(56) if native[i] != wrapper[i]]
    if changed != list(range(12, 18)):
        raise ValueError('Stock wrapper may only change the image-type/file-version header bytes')


def verified_router_pm_candidate(profile):
    """Allow only one same-role PM Router candidate proven by the cross-role binary matrix.

    Two admissible transports for the same sealed Router bytes. A Router
    already running custom firmware requests OTA under its own real identity,
    so `profile['image_type']`/`sha256` name the native image directly. A
    stock device has no way to request that real identity, so a first custom
    flash (`stock_router_conversion: true`) instead sends a wrapper under the
    stock-accepted tuple, verified byte-for-byte against the sealed native
    image by `verify_stock_router_wrapper`. Either way a settings baseline
    only makes sense once the device has already run custom firmware once;
    a stock conversion must not fabricate one.
    """
    if profile.get('preflash_role') != 'Router' or profile.get('postflash_role') != 'Router':
        raise ValueError('Router PM candidate may not change Zigbee role')
    if stock_router_conversion(profile):
        from bseed_socket_version_policy import require_increasing
        result = require_increasing(profile)
        if result.get('source') != 'stock' or result.get('board') != 'b28wrpvx':
            raise ValueError('Stock Router candidate registry identity mismatch')
        return True
    path = profile.get('pm_router_matrix_evidence')
    if not path or not Path(path).is_file():
        raise ValueError('Router PM flash requires private cross-role build-matrix evidence')
    matrix = json.loads(Path(path).read_text(encoding='utf8'))
    if matrix.get('hardwareAcceptance') is not False or matrix.get('compiledBothRoles') is not True:
        raise ValueError('Missing validated build-only Router+Client matrix')
    roles = matrix.get('artifacts', [])
    if len(roles) != 2 or {x.get('role') for x in roles} != {'Router', 'EndDevice'}:
        raise ValueError('Both PM roles must appear in the matrix')
    router = next(x for x in roles if x['role'] == 'Router')
    stock = profile.get('stock_router_conversion') is True
    if stock:
        verify_stock_router_wrapper(profile, router)
    elif (router.get('sha256'), router.get('imageType'), router.get('build')) != (
            profile['sha256'], int(profile['image_type']), profile['postflash_build']):
        raise ValueError('Private Router candidate differs from validated matrix')
    if profile.get('relay_get_key') != 'state_relay' or not profile.get('require_pm'):
        raise ValueError('Router PM flash requires a verified relay endpoint and PM gate')
    required = ('pm_ssh_host', 'pm_ssh_key') if stock else (
        'pm_ssh_host', 'pm_ssh_key', 'pm_settings_baseline')
    for key in required:
        if not profile.get(key): raise ValueError('Router PM flash missing '+key)
    if stock and profile.get('pm_settings_baseline'):
        raise ValueError('A stock conversion has no genuine prior custom settings to baseline')
    if not stock and not Path(profile['pm_settings_baseline']).is_file():
        raise ValueError('Router PM preflash settings baseline is missing')
    if not Path(profile['pm_ssh_key']).is_file():
        raise ValueError('Router PM preflash key is missing')
    return True

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', required=True, help='Private JSON profile outside git')
    parser.add_argument('--mode', choices=['prepare', 'preflight', 'link-gate', 'qualify', 'check', 'flash', 'transition', 'transition-transfer', 'transition-finalize', 'rejoin', 'metadata', 'reconcile-installed', 'reconcile-source', 'abandon-source', 'provision-pm', 'audit-pm', 'postflash', 'reinterview', 'snapshot-state', 'restore-state', 'status'], required=True)
    parser.add_argument('--confirm-ieee', help='Required for flash, transition, rejoin, metadata, reconciliation, abandonment, provision-pm and restore-state; must match profile IEEE exactly')
    parser.add_argument('--confirm-sha256', help='Abandon-source only: exact failed candidate SHA-256')
    parser.add_argument('--confirm-load-unplugged', action='store_true', help='Flash/transition: operator just physically verified no appliance attached; required for non-PM and PM physical-proof route')
    args = parser.parse_args()
    profile = load_profile(args.profile)
    transfer_only = args.mode == 'transition-transfer'
    finalize_only = args.mode == 'transition-finalize'
    if transfer_only or finalize_only:
        if not profile.get('parallel_role_transition'):
            raise SystemExit('Split transition modes require an opted-in mixed role profile')
        from bseed_network_campaign_lock import require_profile_authority
        require_profile_authority(profile)
        args.mode = 'transition' if transfer_only else 'rejoin'
    if args.confirm_sha256 and args.mode != 'abandon-source':
        raise SystemExit('--confirm-sha256 is only valid for --mode abandon-source')
    physical_pm = profile.get('require_pm') is True and profile.get('pm_preflash_load_proof') == 'physically_unloaded'
    if args.confirm_load_unplugged and not (args.mode in ('flash', 'transition') and
            (profile.get('non_pm') is True or physical_pm)):
        raise SystemExit('--confirm-load-unplugged is only valid for non-PM or pinned PM physical-proof flash')
    import bseed_relay_auto_off
    auto_off = bseed_relay_auto_off.enabled(profile)
    if args.mode in ('flash', 'transition'):
        from bseed_operator_load_policy import require_preserve_state_for_flash
        require_preserve_state_for_flash(profile)
    if args.mode in ('flash', 'transition') and auto_off:
        raise SystemExit('Current operator policy forbids turning a relay OFF for OTA; migrate to a verified preserve-state profile')
    if (args.mode in ('flash', 'transition') and physical_pm and not args.confirm_load_unplugged
            and not __import__('bseed_operator_load_policy').connected_load_authorized(profile)):
        raise SystemExit('Legacy PM physical-proof campaign requires replan under preserve-state policy')
    if profile.get('require_pm') and profile['postflash_role'] == 'Router' and args.mode in ('flash','transition','rejoin'):
        if profile.get('force_test_transition') is True:
            if args.mode == 'flash':
                raise SystemExit('Force-test PM Router role change requires --mode transition')
        else:
            if args.mode != 'flash' and not (stock_router_conversion(profile) and args.mode == 'rejoin'):
                raise SystemExit('Router PM role transition requires an explicit force-test profile')
            verified_router_pm_candidate(profile)
        pm_audit_seconds(profile)
        pm_audit_ssh_options(profile)
    import bseed_converter_gate
    if bseed_converter_gate.required(profile, args.mode):
        try:
            bseed_converter_gate.require_deployed_converter(profile)
        except ValueError as error:
            print('DEPLOYED_CONVERTER_REFUSED', str(error), flush=True)
            raise SystemExit(4)
    work = Path(profile['workdir'])
    if args.mode == 'qualify':
        if args.confirm_ieee or profile.get('non_pm') is not True or profile.get('require_pm') is not False or profile['preflash_role'] not in ('EndDevice', 'Router'):
            raise SystemExit('Read-only qualification requires non-PM EndDevice profile and no flash confirmation')
        from bseed_targeted_z2m_ota import archive_prior_check
        work.mkdir(parents=True, exist_ok=True)
        archive_prior_check(work)  # Never reuse an earlier OTA check if this new sequence fails.
        gate = [sys.executable, '-u', str(ROOT/'helper_scripts/bseed_nonpm_link_gate.py'),
                '--profile', args.profile]
        for stage, command in [('link_gate_before', gate), ('ota_check', runner_args(profile, 'check')),
                               ('link_gate_after', gate)]:
            status = subprocess.call(command)
            if status:
                print('QUALIFICATION_STOPPED_NO_FLASH', stage, 'exit', status, flush=True)
                raise SystemExit(status)
        print('QUALIFICATION_PASSED_NO_FLASH', profile['device'], flush=True)
        return
    if args.mode == 'prepare':
        print(json.dumps(make_index(profile), indent=2))
        return
    if args.mode == 'link-gate':
        if profile.get('non_pm') is not True or profile['preflash_role'] not in ('EndDevice', 'Router'):
            raise SystemExit('Link gate is only for an explicit non-PM EndDevice campaign')
        cmd = [sys.executable, '-u', str(ROOT/'helper_scripts/bseed_nonpm_link_gate.py'),
               '--profile', args.profile]
        raise SystemExit(subprocess.call(cmd))
    if args.mode == 'status':
        for filename in ('LIVE_STATUS.json', 'ACTIVE_LOCK.json', 'LAST_CHECK.json'):
            f = work / filename
            print(filename, f.read_text(encoding='utf8') if f.exists() else 'not present')
        network = network_lock_path(profile)
        if network is not None:
            from bseed_network_campaign_lock import read_lock, ownership_diagnosis
            owner = read_lock(network)
            print('NETWORK_LOCK', network,
                  network.read_text(encoding='utf8') if owner is not None
                  else 'not present')
            print('NETWORK_LOCK_DIAGNOSIS',
                  json.dumps(ownership_diagnosis(owner), sort_keys=True))
        return
    if args.mode == 'reconcile-source':
        if args.confirm_ieee != profile['ieee']:
            raise SystemExit('Source reconciliation refused: confirm exact IEEE')
        cmd = [sys.executable, '-u', str(ROOT/'helper_scripts/bseed_ota_source_reconcile.py'),
               '--profile', args.profile, '--confirm-ieee', args.confirm_ieee]
        raise SystemExit(subprocess.call(cmd))
    if args.mode == 'abandon-source':
        if args.confirm_ieee != profile['ieee']:
            raise SystemExit('Failed-campaign abandonment refused: confirm exact IEEE')
        if args.confirm_sha256 != profile['sha256']:
            raise SystemExit('Failed-campaign abandonment refused: confirm exact candidate SHA-256')
        cmd = [sys.executable, '-u', str(ROOT/'helper_scripts/bseed_abandon_failed_campaign.py'),
               '--profile', args.profile, '--confirm-ieee', args.confirm_ieee,
               '--confirm-sha256', args.confirm_sha256,
               '--reason', 'operator_abandoned']
        raise SystemExit(subprocess.call(cmd))
    if args.mode == 'snapshot-state':
        if args.confirm_ieee:
            raise SystemExit('Read-only snapshot takes no --confirm-ieee')
        path = work / STATE_SNAPSHOT
        if path.exists():
            raise SystemExit('Pre-OTA snapshot already exists; never overwrite it: ' + str(path))
        work.mkdir(parents=True, exist_ok=True)
        raise SystemExit(subprocess.call(state_snapshot_cmd(profile, path)))
    if args.mode == 'restore-state':
        if args.confirm_ieee != profile['ieee']:
            raise SystemExit('State restore refused: confirm exact IEEE')
        if not (work / STATE_SNAPSHOT).is_file():
            raise SystemExit('State restore requires the pre-OTA snapshot in the workdir')
        import uuid
        evidence = work / ('state_restore_' + uuid.uuid4().hex + '.json')
        print('PRIVATE_EVIDENCE', evidence, flush=True)
        raise SystemExit(subprocess.call(state_restore_cmd(profile, args.confirm_ieee, evidence)))
    if args.mode == 'audit-pm':
        import uuid
        evidence = work / ('pm_role_audit_' + uuid.uuid4().hex + '.json')
        raise SystemExit(subprocess.call(role_audit_cmd(profile, evidence)))
    if args.mode == 'reconcile-installed':
        if args.confirm_ieee != profile['ieee']:
            raise SystemExit('Installed-image reconciliation refused: confirm exact IEEE')
        if profile['preflash_role'] != profile['postflash_role']:
            raise SystemExit('Installed-image reconciliation is only for a same-role timed-out campaign')
        lock_path = work / 'ACTIVE_LOCK.json'
        if not lock_path.is_file():
            raise SystemExit('Installed-image reconciliation requires the existing campaign lock')
        lock = json.loads(lock_path.read_text(encoding='utf8'))
        if (lock.get('device'), lock.get('ieee'), lock.get('sha256'), lock.get('phase')) != (
                profile['device'], profile['ieee'], profile['sha256'], 'update_timeout_or_unconfirmed'):
            raise SystemExit('Installed-image reconciliation requires this exact timed-out campaign')
        import uuid
        evidence = work / ('metadata_reconcile_' + uuid.uuid4().hex + '.json')
        print('PRIVATE_EVIDENCE', evidence, flush=True)
        status = subprocess.call(metadata_cmd(profile, args.confirm_ieee, evidence))
        if status:
            raise SystemExit(status)
        if profile.get('require_pm'):
            from bseed_pm_telemetry_guard import release_reconciled
            release_reconciled(profile, evidence)
        print('INSTALLED_IDENTITY_RECONCILED_NETWORK_LOCK_REMAINS_HELD',
              profile['ieee'], flush=True)
        return
    if args.mode == 'reinterview':
        if args.confirm_ieee != profile['ieee']:
            raise SystemExit('Target re-interview refused: confirm exact IEEE')
        import uuid
        evidence = work / ('postota_interview_' + uuid.uuid4().hex + '.json')
        print('PRIVATE_EVIDENCE', evidence, flush=True)
        status = subprocess.call(reinterview_cmd(profile, args.confirm_ieee, evidence))
        if status == 0 and profile.get('require_pm'):
            from bseed_pm_telemetry_guard import release
            release(profile, evidence)
        raise SystemExit(status)
    if args.mode == 'provision-pm':
        if args.confirm_ieee != profile['ieee']:
            raise SystemExit('Provision refused: confirm exact IEEE')
        import uuid
        evidence = work / ('pm_provision_' + uuid.uuid4().hex + '.json')
        raise SystemExit(subprocess.call(provision_cmd(profile, args.confirm_ieee, evidence)))
    if args.mode == 'postflash':
        import uuid
        evidence = work / ('postflash_' + uuid.uuid4().hex + '.json')
        cmd = postflash_cmd(profile, evidence)
        print('PRIVATE_EVIDENCE', evidence, flush=True)
        status = subprocess.call(cmd)
        if status == 0:
            accept_candidate(profile)
        raise SystemExit(status)
    if args.mode in ('transition', 'rejoin', 'metadata'):
        if args.confirm_ieee != profile['ieee']:
            raise SystemExit('Transition/rejoin/metadata refused: confirm exact target IEEE')
        stock_router = stock_router_conversion(profile)
        if profile['preflash_role'] == profile['postflash_role'] and not (stock_router and args.mode == 'rejoin'):
            raise SystemExit('Use normal flash for same-role firmware, not transition/rejoin/metadata')
        import uuid
        if args.mode == 'metadata':
            evidence = work / ('metadata_' + uuid.uuid4().hex + '.json')
            status = subprocess.call(metadata_cmd(profile, args.confirm_ieee, evidence))
            if status:
                raise SystemExit(status)
            if profile.get('require_pm'):
                from bseed_pm_telemetry_guard import release
                try:
                    release(profile, evidence)
                except ValueError as error:
                    print('TELEMETRY_GUARD_STAYS_ACTIVE', repr(error), flush=True)
                    raise SystemExit(3)
            return
        # Resolve the rejoin route *before* submitting a firmware image.
        planned_join = rejoin_cmd(profile, args.confirm_ieee, work / ('rejoin_' + uuid.uuid4().hex + '.json'))
        if profile.get('require_pm'):
            if profile['postflash_role'] == 'EndDevice':
                provision_cmd(profile, args.confirm_ieee, work / 'pm_prevalidated.json')
        if args.mode == 'transition':
            if transfer_only:
                from bseed_socket_migrate import check_role_transfer_topology
                check_role_transfer_topology(profile)
            if profile.get('non_pm') is True:
                from bseed_nonpm_recovery_gate import verify_transition_recovery
                # Shape first (no device write before the gate's other checks pass).
                verify_transition_recovery(profile, confirm_unloaded=args.confirm_load_unplugged or auto_off)
            checked = auto_relay_off_then_check(profile)
            if checked: raise SystemExit(checked)
            confirmed, relay_record = load_confirmation(profile, args.confirm_load_unplugged)
            if profile.get('non_pm') is True:
                verify_transition_recovery(profile, confirm_unloaded=confirmed)
            from bseed_operator_load_policy import connected_load_authorized
            if (profile.get('non_pm') is True or physical_pm) and not confirmed and not connected_load_authorized(profile):
                raise SystemExit('Legacy load-proof campaign must be replanned to preserve relays')
            snapshot_status = take_state_snapshot(profile)
            if snapshot_status:
                print('STATE_SNAPSHOT_FAILED_NO_FLASH', flush=True)
                raise SystemExit(snapshot_status)
            print('ONE_DEVICE_ROLE_TRANSITION', profile['ieee'], flush=True)
            flashed = subprocess.call(runner_args(profile, 'flash', confirm_unloaded=args.confirm_load_unplugged,
                                                  relay_off_record=relay_record))
            if flashed: raise SystemExit(flashed)  # Primitive never retries; supervised resume must reconcile first.
            if transfer_only:
                print('ROLE_TRANSFER_COMPLETE_RECOVERY_PENDING', profile['ieee'], flush=True)
                return
        from bseed_network_campaign_lock import role_recovery_window
        with role_recovery_window(profile):
            join_evidence = work / ('rejoin_' + uuid.uuid4().hex + '.json')
            joined = subprocess.call(rejoin_cmd(profile, args.confirm_ieee, join_evidence))
            if joined: raise SystemExit(joined)
            from bseed_stock_client_loaded_canary import restore_pinned_on_after_rejoin
            # A reboot may clear an ON relay even without any command from us.
            # Exact source/target role and firmware have been verified by rejoin.
            restore_pinned_on_after_rejoin(profile, "after_rejoin")
            from bseed_relay_postflash_restore import restore_preserved_on
            restore_preserved_on(profile, "after_rejoin")
            metadata_evidence = work / ('metadata_' + uuid.uuid4().hex + '.json')
            refreshed = subprocess.call(metadata_cmd(profile, args.confirm_ieee, metadata_evidence))
            if refreshed: raise SystemExit(refreshed)
            import bseed_relay_auto_off
            if bseed_relay_auto_off.enabled(profile):
                bseed_relay_auto_off.reassert_off_after_rejoin(profile)
            if profile.get('require_pm'):
                from bseed_pm_telemetry_guard import release
                release(profile, metadata_evidence)
            restored = restore_device_state(profile, args.confirm_ieee)
            if restored: raise SystemExit(restored)
            restore_pinned_on_after_rejoin(profile, "after_state_restore")
            restore_preserved_on(profile, "after_state_restore")
            if profile.get('require_pm'):
                if profile['postflash_role'] == 'EndDevice':
                    pm_evidence = work / ('pm_provision_' + uuid.uuid4().hex + '.json')
                    provisioned = subprocess.call(provision_cmd(profile, args.confirm_ieee, pm_evidence))
                    if provisioned: raise SystemExit(provisioned)
            if args.mode == 'transition' or finalize_only or stock_router:
                post_evidence = work / ('postflash_' + uuid.uuid4().hex + '.json')
                status = subprocess.call(postflash_cmd(profile, post_evidence))
                if status == 0:
                    accept_candidate(profile)
                raise SystemExit(status)
            return
    if args.mode == 'flash':
        if args.confirm_ieee != profile['ieee']:
            raise SystemExit('Flash refused: supply --confirm-ieee with the exact target IEEE')
        if profile['preflash_role'] != profile['postflash_role']:
            raise SystemExit('Cross-role flash refused: use --mode transition for scoped rejoin')
        if profile.get('non_pm') is True:
            from bseed_nonpm_recovery_gate import verify_recovery
            # Shape first (no device write before the gate's other checks pass).
            verify_recovery(profile, confirm_unloaded=args.confirm_load_unplugged or auto_off)
        elif args.confirm_load_unplugged and not physical_pm:
            raise SystemExit('Load confirmation requires the explicit PM physical-proof route')
        if profile.get('require_pm') and profile['postflash_role'] == 'EndDevice':
            provision_cmd(profile, args.confirm_ieee, work / 'pm_prevalidated.json')
        checked = auto_relay_off_then_check(profile)
        if checked: raise SystemExit(checked)
        link_status = verify_nonpm_link_after_final_check(profile)
        if link_status: raise SystemExit(link_status)
        confirmed, relay_record = load_confirmation(profile, args.confirm_load_unplugged)
        if profile.get('non_pm') is True:
            verify_recovery(profile, confirm_unloaded=confirmed)
            from bseed_operator_load_policy import connected_load_authorized
            if (profile.get('non_pm') is True or physical_pm) and not confirmed and not connected_load_authorized(profile):
                raise SystemExit('Legacy load-proof campaign must be replanned to preserve relays')
        snapshot_status = take_state_snapshot(profile)
        if snapshot_status:
            print('STATE_SNAPSHOT_FAILED_NO_FLASH', flush=True)
            raise SystemExit(snapshot_status)
        print('EXPLICIT_FLASH_TARGET', profile['ieee'], profile['device'], flush=True)
        flashed = subprocess.call(runner_args(profile, 'flash', confirm_unloaded=args.confirm_load_unplugged,
                                              relay_off_record=relay_record))
        if flashed: raise SystemExit(flashed)  # Primitive never retries; progress-gated supervisor may resume after reconciliation.
        import uuid
        interview = work / ('postota_interview_' + uuid.uuid4().hex + '.json')
        interviewed = subprocess.call(reinterview_cmd(profile, args.confirm_ieee, interview))
        if interviewed:
            print('POSTOTA_INTERVIEW_UNCONFIRMED', interview, flush=True)
            raise SystemExit(interviewed)  # No provisioning or hardware acceptance on stale build.
        from bseed_relay_postflash_restore import restore_preserved_on
        restore_preserved_on(profile, "after_rejoin")
        if profile.get('require_pm'):
            from bseed_pm_telemetry_guard import release
            release(profile, interview)
        # A stock-to-custom image moves the relay endpoint; restore groups there.
        restored = restore_device_state(profile, args.confirm_ieee)
        if restored: raise SystemExit(restored)
        restore_preserved_on(profile, "after_state_restore")
        if profile.get('require_pm') and profile['postflash_role'] == 'EndDevice':
            pm_evidence = work / ('pm_provision_' + uuid.uuid4().hex + '.json')
            provisioned = subprocess.call(provision_cmd(profile, args.confirm_ieee, pm_evidence))
            if provisioned: raise SystemExit(provisioned)
        post = work / ('postflash_' + uuid.uuid4().hex + '.json')
        post_status = subprocess.call(postflash_cmd(profile, post))
        if post_status == 0:
            accept_candidate(profile)
        raise SystemExit(post_status)
    elif args.confirm_ieee:
        raise SystemExit('--confirm-ieee may only be supplied for flash, transition, rejoin, metadata, reconcile-installed, reconcile-source, abandon-source, reinterview, provision-pm or restore-state')
    raise SystemExit(subprocess.call(runner_args(profile, args.mode)))


if __name__ == '__main__':
    main()
