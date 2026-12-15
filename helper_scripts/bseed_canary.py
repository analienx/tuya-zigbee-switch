"""One-command BSEED same-role hardware canary.

Derives the private campaign profile from a private site file and the sealed
candidate, serves the image and single-target index on the LAN, then drives the
existing gated campaign (bseed_ota_campaign.py) in the right order for the
board. It adds no new device action and never retries.

    discover  read-only: live identity/build and every earlier campaign lock
              for each roster socket; no firmware or device change
    plan      discover, then write the private profile and served files
    run       plan, serve, prepare -> preflight -> check (PM) or qualify
              (non-PM); stops there unless --flash with the exact
              --confirm-ieee is given

Live identity comes from the Zigbee2MQTT database over the site's SSH alias
(`ha_ssh_alias`, read-only, whitelisted fields only); earlier locks from every
`lock_search_roots` entry. Roster values that disagree with either refuse.

Cross-role conversions keep using bseed_ota_campaign.py --mode transition.
"""
import argparse
import datetime as dt
import functools
import hashlib
import http.server
import json
import re
from pathlib import Path
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'helper_scripts'))

from bseed_ota_identity import DEFAULT_REGISTRY, load_registry, parse_ota_header  # noqa: E402
from bseed_network_campaign_lock import (  # noqa: E402
    ABANDONED_PHASE, ACCEPTED_PHASE, RECONCILED_PHASE, FAILED_POSTFLASH_PHASE)

BOARDS = {
    'pm': {'manufacturer': 'b28wrpvx', 'model': 'TS011F-BS-PM', 'release': 'bseed_pm_release'},
    'nonpm': {'manufacturer': 'o1jzcxou', 'model': 'TS011F-BS', 'release': 'bseed_nonpm_release'},
}
ROLE_KEYS = {'Router': 'router', 'EndDevice': 'client'}
# Serving: either `publish` (upload to the HA www folder over SSH, removed
# after the run) or serve_host/serve_port (temporary local LAN server).
SITE_REQUIRED = ('mqtt_config', 'broker', 'serve_root',
                 'campaign_root', 'network_lock_dir', 'network_id', 'devices')
# preflash_build may be omitted when live discovery supplies it.
DEVICE_REQUIRED = ('ieee', 'board', 'role', 'expect_relay')
# Conservative transfer pacing evidenced by the 2026-09-24 sleepy-client
# recovery; a device entry may override these, never the identity fields.
# request_timeout_ms is the per-block inactivity limit, not a whole-transfer
# timeout. Default 5 min (operator decision 2026-11-01): a stalled client then
# fails fast and the next campaign resumes from its retained partial image,
# instead of idling 30 min per stall. Bedroom FORCE still enforces >=1800000
# at profile load, so its site entry must override this explicitly.
# block_bytes 48 (operator decision 2026-11-17): canary sockets always run
# custom firmware, whose OTA client requests exactly 48 bytes; 48 is proven
# only with paced responses, which response_delay_ms provides. Exact historical
# authorizations (Bedroom, Balcony, Entrance) stay pinned at 32 and must
# override it. See helper_scripts/bseed_ota_block_policy.py.
PACING = {'block_bytes': 48, 'response_delay_ms': 1200,
          'request_timeout_ms': 300000, 'monitor_seconds': 14400,
          'check_timeout_seconds': 90}
IDENTITY = {'device', 'ieee', 'manufacturer', 'model', 'preflash_role', 'postflash_role',
            'image', 'sha256', 'url', 'manufacturer_code', 'image_type', 'file_version',
            'postflash_build', 'require_pm', 'non_pm', 'force_test_transition',
            'index_url', 'index_output', 'template_index', 'workdir'}
CHECKLIST = {
    'pm': ['Loaded-to-zero metering test (docs/bseed_pm_e2e_acceptance.md)',
           'Relay ON/OFF with a known safe load; physical state matches Zigbee2MQTT',
           'Cumulative energy did not regress across the OTA reboot'],
    'nonpm': ['Relay ON/OFF with a known safe load; physical state matches Zigbee2MQTT',
              'No PM reporting is exposed on the non-PM board'],
    'Router': ['A sleepy child (e.g. IKEA RODRET) still joins and routes via this socket'],
    'EndDevice': ['Parent stays stable; repeated relay reads answer within normal latency'],
}


class CanaryError(Exception):
    pass


def outside_repo(path, what):
    resolved = Path(path).expanduser().resolve()
    if resolved == ROOT or resolved.is_relative_to(ROOT):
        raise CanaryError('%s must be private, outside the repository: %s' % (what, resolved))
    return resolved


def load_site(path):
    site_path = outside_repo(path, 'Site file')
    site = json.loads(site_path.read_text(encoding='utf8'))
    missing = [key for key in SITE_REQUIRED if site.get(key) in (None, '')]
    if missing:
        raise CanaryError('Site file missing: ' + ', '.join(missing))
    for key in ('serve_root', 'campaign_root', 'network_lock_dir', 'mqtt_config'):
        site[key] = str(outside_repo(site[key], key))
    publish = site.get('publish')
    if publish is not None:
        missing = [k for k in ('ssh_alias', 'remote_dir', 'url_base') if not publish.get(k)]
        if missing:
            raise CanaryError('Site publish missing: ' + ', '.join(missing))
        if not str(publish['remote_dir']).startswith('/') or '..' in str(publish['remote_dir']):
            raise CanaryError('Site publish remote_dir must be an absolute remote path')
    elif site.get('serve_host') in (None, '') or site.get('serve_port') in (None, ''):
        raise CanaryError('Site needs publish or serve_host/serve_port')
    return site


def device_entry(site, name):
    device = site['devices'].get(name)
    if not isinstance(device, dict):
        raise CanaryError('Device not in site roster: ' + name)
    missing = [key for key in DEVICE_REQUIRED if device.get(key) in (None, '')]
    if missing:
        raise CanaryError('Device %s missing: %s' % (name, ', '.join(missing)))
    if device['board'] not in BOARDS:
        raise CanaryError('Device board must be pm or nonpm')
    if device['role'] not in ROLE_KEYS:
        raise CanaryError('Device role must be Router or EndDevice')
    ieee = str(device['ieee'])
    if not ieee.startswith('0x') or len(ieee) != 18:
        raise CanaryError('Device IEEE must be the full 0x-prefixed address')
    overrides = device.get('overrides', {})
    blocked = sorted(IDENTITY.intersection(overrides))
    if blocked:
        raise CanaryError('Overrides may not change identity fields: ' + ', '.join(blocked))
    return device


def candidate(board, role):
    module = __import__(BOARDS[board]['release'])
    return module.CANDIDATES[ROLE_KEYS[role]]


def sealed_artifact(artifacts, board, role, cand, registry):
    """Return the exact sealed bytes, refusing anything the registry does not seal."""
    package_path = Path(artifacts) / 'CANDIDATE_PACKAGE.json'
    if not package_path.is_file():
        raise CanaryError('Artifacts directory lacks CANDIDATE_PACKAGE.json')
    variant = '%s-%s' % (board, ROLE_KEYS[role])
    package = json.loads(package_path.read_text(encoding='utf8'))
    entries = [e for e in package.get('entries', [])
               if e.get('variant') == variant]
    if len(entries) != 1:
        raise CanaryError('Candidate package has no unique %s entry' % variant)
    entry = entries[0]
    # CI stores provenance at the package root. Older private bundles may
    # repeat it on each entry. Never mix two different release revisions.
    source = package.get('sourceCommit', entry.get('sourceCommit'))
    if (not isinstance(source, str) or not re.fullmatch('[a-f0-9]{40}', source)
            or entry.get('sourceCommit', source) != source):
        raise CanaryError('Missing or inconsistent candidate source commit')
    entry = dict(entry, sourceCommit=source)
    if (entry.get('build'), entry.get('imageType'), entry.get('fileVersion')) != (
            cand['build'], cand['type'], cand['version']):
        raise CanaryError('Package %s is not the current release candidate %s' % (
            variant, cand['build']))
    data = (Path(artifacts) / variant / 'firmware.ota').read_bytes()
    sha512 = hashlib.sha512(data).hexdigest()
    sealed = [v for v in registry.get(cand['type'], {}).get('versions', [])
              if v.get('file_version') == cand['version'] and v.get('version_str') == cand['build']]
    if len(sealed) != 1 or not sealed[0].get('sha512'):
        raise CanaryError('Candidate %s is not sealed in the identity registry' % cand['build'])
    if sha512 != sealed[0]['sha512'] or sha512 != entry.get('otaSha512'):
        raise CanaryError('Artifact bytes differ from the sealed registry identity')
    if hashlib.sha256(data).hexdigest() != entry.get('otaSha256'):
        raise CanaryError('Candidate SHA-256 differs from verified OTA bytes')
    header = parse_ota_header(data)
    if (header['manufacturer_code'], header['image_type'], header['file_version']) != (
            4417, cand['type'], cand['version']):
        raise CanaryError('OTA header does not match the sealed identity')
    matrix_path = Path(artifacts) / 'pm-role-matrix.json'
    matrix_digest = package.get('companionSha256', {}).get(matrix_path.name)
    if board == 'pm' and (matrix_digest or matrix_path.exists()):
        if not matrix_path.is_file() or hashlib.sha256(matrix_path.read_bytes()).hexdigest() != matrix_digest:
            raise CanaryError('Missing or changed packaged PM role matrix')
        matrix = json.loads(matrix_path.read_text(encoding='utf8'))
        matches = [row for row in matrix.get('artifacts', []) if row.get('role') == role]
        if (matrix.get('sourceCommit') != source or matrix.get('compiledBothRoles') is not True
                or matrix.get('reproducedBothRoles') is not True or matrix.get('hardwareAcceptance') is not False
                or len(matches) != 1 or matches[0].get('sha256') != entry['otaSha256']
                or matches[0].get('build') != cand['build'] or matches[0].get('imageType') != cand['type']):
            raise CanaryError('Packaged PM role matrix differs from the verified candidate')
    return data, entry


def write_once(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() != data:
        raise CanaryError('Refusing to overwrite different private file: %s' % path)
    path.write_bytes(data)


# Terminal phases from the shared lock authority, plus a software-passed
# candidate. Anything else (update_error, ota_transfer_ok_postflash_unverified,
# update_timeout_or_unconfirmed, ...) is unresolved and blocks a new campaign.
CLEAN_LOCK_PHASES = ('postflash_candidate', ACCEPTED_PHASE, RECONCILED_PHASE,
                     'source_unchanged_reconciled',
                     'postflash_software_verified_network_released',
                     ABANDONED_PHASE, FAILED_POSTFLASH_PHASE)


def find_campaign_locks(site, name, live=None):
    """Every earlier campaign lock, with optional verified later-acceptance proof.

    Each build gets its own workdir, so the new campaign cannot see an earlier
    device lock by itself. Search the canary root, the site's lock roots and
    any roster prior workdirs.
    """
    device = device_entry(site, name)
    successor = None
    if device.get('historical_successor') and live is not None:
        from bseed_historical_lock_supersession import accepted_successor
        try:
            successor = accepted_successor(
                device['historical_successor'], device=name,
                ieee=device['ieee'], live=live)
        except (ValueError, KeyError, TypeError) as exc:
            raise CanaryError('Historical successor verification failed: %s' % exc) from exc
    shared = [Path(site['campaign_root'])]
    shared += [outside_repo(p, 'lock_search_roots') for p in site.get('lock_search_roots', [])]
    own = [outside_repo(p, 'prior_workdirs') for p in device.get('prior_workdirs', [])]
    found, seen = [], set()
    for root, owned in [(r, False) for r in shared] + [(r, True) for r in own]:
        if not root.exists():
            continue
        for lock in sorted(root.rglob('ACTIVE_LOCK.json')):
            key = lock.resolve()
            if key in seen:
                continue
            try:
                record = json.loads(lock.read_text(encoding='utf8'))
            except ValueError:
                record = {'phase': 'unreadable_lock'}
            mine = (str(record.get('ieee', '')).lower() == device['ieee'].lower() or
                    record.get('device') == name)
            if owned or mine:
                clean = record.get('phase') in CLEAN_LOCK_PHASES
                # A previously deferred *stock->Client* OTA can be proven no
                # longer awaiting rejoin using live exact post-conversion source.
                # This authorizes only a NEW gated same-role attempt; it never
                # marks the old campaign hardware-accepted or deletes evidence.
                recovered = False
                marker = device.get('deferred_source_recovery')
                if (not clean and isinstance(marker, dict) and live is not None
                    and marker.get('lock') == str(lock)
                    and marker.get('authorize_next_same_role_ota') is True
                    and record.get('phase') == 'ota_transfer_complete_recovery_deferred'):
                    import datetime as _dt
                    from bseed_network_campaign_lock import read_lock as _read_owner
                    from bseed_source_build import source_build_matches
                    finished = _dt.datetime.fromisoformat(record['completed'])
                    observed = _dt.datetime.fromtimestamp(live['lastSeen']/1000, _dt.timezone.utc)
                    now = _dt.datetime.now(_dt.timezone.utc)
                    reply = record.get('response') or {}
                    installed = (reply.get('data') or {}).get('to') or {}
                    lease = Path(record.get('network_lock') or '')
                    if (record.get('device') == name and record.get('ieee') == device['ieee']
                        and reply.get('status') == 'ok'
                        and reply.get('transaction') == record.get('token')
                        and (reply.get('data') or {}).get('id') == device['ieee']
                        and installed.get('software_build_id') == live.get('swBuildId')
                        and live.get('type') == 'EndDevice'
                        and live.get('interviewCompleted') is True
                        and finished < observed <= now + _dt.timedelta(seconds=30)
                        and now-observed <= _dt.timedelta(minutes=15)
                        and _read_owner(lease) is None):
                        recovered = True
                # An old unresolved stock->Client campaign is superseded as
                # *source only* by a later clean, observed Router installation.
                # Recheck its exact dated work lock and immutable postflash
                # proof. Never call this hardware acceptance.
                marker = device.get('verified_source_successor')
                if (not clean and isinstance(marker, dict) and live is not None
                    and marker.get('old_lock') == str(lock)
                    and marker.get('authorize_new_same_role_ota') is True
                    and record.get('phase') == 'ota_transfer_ok_postflash_unverified'):
                    import datetime as _dt
                    from bseed_network_campaign_lock import read_lock as _read_owner
                    try:
                        successor_path = Path(marker['successor_lock']).expanduser().resolve()
                        proof_path = Path(marker['postflash_evidence']).expanduser().resolve()
                        succ = json.loads(successor_path.read_text(encoding='utf8'))
                        proof = json.loads(proof_path.read_text(encoding='utf8'))
                        old_response = record.get('response') or {}
                        new_response = succ.get('response') or {}
                        old_end = _dt.datetime.fromisoformat(record['completed'])
                        new_start = _dt.datetime.fromisoformat(succ['started'])
                        new_end = _dt.datetime.fromisoformat(succ['completed'])
                        proof_at = _dt.datetime.fromisoformat(proof['observed_at'])
                        latest = _dt.datetime.fromtimestamp(live['lastSeen']/1000, _dt.timezone.utc)
                        now = _dt.datetime.now(_dt.timezone.utc)
                        all_times = (old_end,new_start,new_end,proof_at,latest)
                        source_ok = (
                            all(t.tzinfo is not None for t in all_times)
                            and old_end < new_start < new_end <= proof_at <= latest <= now+_dt.timedelta(seconds=30)
                            and now-latest <= _dt.timedelta(minutes=15)
                            and record.get('device') == name and record.get('ieee') == device['ieee']
                            and old_response.get('status') == 'ok'
                            and old_response.get('transaction') == record.get('token')
                            and (old_response.get('data') or {}).get('id') == device['ieee']
                            and succ.get('device') == name and succ.get('ieee') == device['ieee']
                            and succ.get('phase') == 'postflash_candidate'
                            and new_response.get('status') == 'ok'
                            and new_response.get('transaction') == succ.get('token')
                            and (new_response.get('data') or {}).get('id') == device['ieee']
                            and (new_response.get('data') or {}).get('from',{}).get('software_build_id') == '1.2.5-bseedcli25'
                            and (old_response.get('data') or {}).get('to',{}).get('file_version') == 4294967295
                            and proof.get('target_name') == name
                            and proof.get('target_ieee') == device['ieee']
                            and proof.get('result') == 'postflash_candidate'
                            and proof.get('issues') == [] and proof.get('errors') == []
                            and proof.get('fresh_mqtt_state_observed') is True
                            and (proof.get('live_node_descriptor') or {}).get('role') == device['role']
                            and proof.get('expected_role') == device['role']
                            and proof.get('expected_build') == live['swBuildId']
                            and (proof.get('inventory') or {}).get('software_build_id') == live['swBuildId']
                            and live.get('type') == device['role']
                            and live.get('interviewCompleted') is True
                            and (_read_owner(Path(record['network_lock'])) is None
                                 or _read_owner(Path(record['network_lock'])).get('token') != record.get('token'))
                        )
                        if source_ok:
                            recovered = True
                    except (OSError,KeyError,TypeError,ValueError,AttributeError):
                        recovered = False
                clean = clean or recovered
                # An exact later, software-verified Balcony Client c17 installation
                # can supersede ONLY the old 2026-11-15 isolated network owner.
                # No hardware acceptance is implied, and the old lock is immutable.
                balcony = device.get('balcony_software_successor')
                if (not clean and name == 'BedroomSocketBalcony'
                    and record.get('phase') ==
                        'interrupted_source_identity_mismatch_operator_isolated_network_released'
                    and balcony is not None):
                    from bseed_balcony_software_successor import proven
                    try:
                        clean = proven(balcony, old=record, old_path=lock, live=live)
                    except (ValueError, KeyError, OSError, TypeError) as exc:
                        raise CanaryError('Balcony exact successor proof failed: %s' % exc) from exc
                # The original variance and no-new-OTA flag remain immutable.
                # Explicit newer operator grant applies only to individually pinned
                # prior transactions and the verified installed previous target.
                if not clean and device.get('operator_continue_prior_variance') is True:
                    from bseed_kitchen_prior_variance import validated as validate_kitchen
                    clean = validate_kitchen(name, record, live, enabled=True)
                superseded = False
                if not clean and successor is not None:
                    from bseed_historical_lock_supersession import historical_lock_superseded
                    superseded = historical_lock_superseded(record, successor)
                seen.add(key)
                found.append({'path': str(lock), 'phase': record.get('phase'),
                              'clean': clean or superseded,
                              'recovered_source_only': recovered,
                              'superseded_by': (successor['build'] if superseded else None)})
    return found


def prior_campaign_locks(site, name, live=None):
    """Refuse unresolved attempts unless proven superseded by later acceptance."""
    for lock in find_campaign_locks(site, name, live=live):
        if not lock['clean']:
            raise CanaryError('Unresolved campaign lock for %s at %s (phase %s); '
                              'reconcile or abandon it deliberately first'
                              % (name, lock['path'], lock['phase']))


# Runs on the Zigbee2MQTT host. Prints only whitelisted identity fields.
LIVE_QUERY = r"""
import json, sys
want = sys.argv[2].lower()
keep = ('ieeeAddr', 'nwkAddr', 'type', 'swBuildId', 'manufName', 'modelId',
        'interviewCompleted', 'lastSeen', 'dateCode')
for line in open(sys.argv[1], encoding='utf8'):
    line = line.strip()
    if line:
        rec = json.loads(line)
        if str(rec.get('ieeeAddr', '')).lower() == want:
            print(json.dumps({k: rec.get(k) for k in keep}))
"""


def live_identity(site, ieee, run=subprocess.run):
    """Read-only Zigbee2MQTT database record for one IEEE via the SSH alias."""
    database = site.get('z2m_database', '/config/zigbee2mqtt/database.db')
    command = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
               site['ha_ssh_alias'], 'python3', '-', database, ieee]
    result = run(command, input=LIVE_QUERY, capture_output=True, text=True, timeout=60)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if result.returncode != 0 or len(lines) != 1:
        raise CanaryError('Live identity unavailable for %s (exit %s, %d records)'
                          % (ieee, result.returncode, len(lines)))
    return json.loads(lines[0])


def reconcile_live(site, name, device, live):
    """Roster intent must match the live socket; fill the build when omitted."""
    spec = BOARDS[device['board']]
    if (live.get('manufName'), live.get('modelId')) != (spec['manufacturer'], spec['model']):
        raise CanaryError('%s live board %s/%s is not %s' % (
            name, live.get('manufName'), live.get('modelId'), device['board']))
    if live.get('type') != device['role']:
        raise CanaryError('%s live role %s differs from roster role %s; use a transition'
                          % (name, live.get('type'), device['role']))
    if live.get('interviewCompleted') is not True:
        raise CanaryError('%s live interview is incomplete' % name)
    build = live.get('swBuildId')
    if not build:
        raise CanaryError('%s reports no Basic build' % name)
    if device.get('preflash_build') not in (None, '', build):
        raise CanaryError('%s roster preflash_build %s differs from live %s'
                          % (name, device['preflash_build'], build))
    return build


def discover(site, name, live=None):
    """Read-only facts for one socket: live identity, candidate and locks."""
    device = device_entry(site, name)
    report = {'device': name, 'ieee': device['ieee'], 'board': device['board'],
              'role': device['role'], 'candidate': candidate(device['board'], device['role'])['build']}
    if live is None and site.get('ha_ssh_alias'):
        live = live_identity(site, device['ieee'])
    report['locks'] = find_campaign_locks(site, name, live=live)
    if live is not None:
        report['live'] = live
        report['preflash_build'] = reconcile_live(site, name, device, live)
    else:
        report['preflash_build'] = device.get('preflash_build')
    report['eligible'] = (all(lock['clean'] for lock in report['locks']) and
                          bool(report['preflash_build']) and
                          report['preflash_build'] != report['candidate'])
    return report


def build_profile(site, name, artifacts, registry=None, live=None):
    registry = load_registry(DEFAULT_REGISTRY) if registry is None else registry
    device = dict(device_entry(site, name))
    if live is None and site.get('ha_ssh_alias'):
        live = live_identity(site, device['ieee'])
    if live is not None:
        device['preflash_build'] = reconcile_live(site, name, device, live)
    prior_campaign_locks(site, name, live=live)
    if not device.get('preflash_build'):
        raise CanaryError('%s needs preflash_build or ha_ssh_alias discovery' % name)
    board, role = device['board'], device['role']
    cand = candidate(board, role)
    data, entry = sealed_artifact(artifacts, board, role, cand, registry)
    spec = BOARDS[board]
    image_name = '%s-%s.ota' % (name, cand['build'])
    index_name = 'index-%s-%s.json' % (name, cand['build'])
    tag = hashlib.sha256(data).hexdigest()[:12]
    if site.get('publish'):
        folder = site['publish']['url_base'].rstrip('/') + '/' + publish_folder(name, cand['build'])
        image_url = folder + '/firmware.ota?v=' + tag
        index_url = folder + '/index.json?v=' + tag
    else:
        base = 'http://%s:%d' % (site['serve_host'], int(site['serve_port']))
        image_url, index_url = base + '/' + image_name, base + '/' + index_name
    serve_root = Path(site['serve_root'])
    workdir = Path(site['campaign_root']) / name / cand['build']
    image = serve_root / image_name
    write_once(image, data)
    template = [{
        'fileName': image_name, 'fileVersion': cand['version'], 'fileSize': len(data),
        'url': image_url, 'imageType': cand['type'], 'manufacturerCode': 4417,
        'sha512': hashlib.sha512(data).hexdigest(), 'manufacturerName': [spec['manufacturer']],
        'otaHeaderString': data[20:52].decode('latin1')}]
    template_path = workdir / 'template_index.json'
    write_once(template_path, (json.dumps(template, indent=2) + '\n').encode('utf8'))
    profile = dict(PACING)
    # Permanent owner policy: 3 OTA slots for preserve-state fleet canaries.
    # Sites may explicitly lower this; existing active profiles are immutable.
    profile['parallel_ota_max'] = site.get('parallel_ota_max',
        3 if site.get('relay_state_policy') == 'preserve' else 1)
    profile.update({
        'device': name, 'ieee': device['ieee'],
        'manufacturer': spec['manufacturer'], 'model': spec['model'],
        'preflash_role': role, 'postflash_role': role,
        'preflash_build': device['preflash_build'], 'postflash_build': cand['build'],
        'image': str(image), 'sha256': hashlib.sha256(data).hexdigest(),
        'url': image_url, 'index_url': index_url,
        'index_output': str(serve_root / index_name), 'template_index': str(template_path),
        'mqtt_config': site['mqtt_config'], 'broker': site['broker'], 'workdir': str(workdir),
        'network_lock_dir': site['network_lock_dir'], 'network_id': site['network_id'],
        'network_lock_shared': True, 'manufacturer_code': 4417,
        'image_type': cand['type'], 'file_version': '0x%08x' % cand['version'],
        'expect_relay': device['expect_relay'], 'force_test_transition': False,
        'require_pm': board == 'pm', 'non_pm': board == 'nonpm',
        # Sockets: snapshot groups before the OTA and verify them after it.
        # Multi-relay boards have no default relay endpoint and stay opt-in.
        'preserve_device_state': board in ('pm', 'nonpm'),
    })
    concurrent = site.get('concurrent_ota_ieees') or []
    if concurrent:
        # Explicit, reviewed opt-in: only these exact IEEEs may update in parallel.
        if not all(isinstance(i, str) and re.fullmatch(r'0x[0-9a-fA-F]{16}', i) for i in concurrent):
            raise CanaryError('concurrent_ota_ieees must be full 0x IEEE addresses')
        if device['ieee'].lower() in {i.lower() for i in concurrent}:
            raise CanaryError('The target cannot be listed in concurrent_ota_ieees')
        profile['concurrent_ota_ieees'] = list(concurrent)
    if board == 'pm':
        for key in ('pm_ssh_host', 'pm_ssh_key'):
            if not site.get(key):
                raise CanaryError('PM canary requires site ' + key)
            profile[key] = site[key]
        if role == 'Router':
            profile['relay_get_key'] = 'state_relay'
            if not device.get('pm_settings_baseline'):
                raise CanaryError('PM Router canary requires a pm_settings_baseline capture')
            profile['pm_settings_baseline'] = str(outside_repo(
                device['pm_settings_baseline'], 'pm_settings_baseline'))
            client = candidate('pm', 'EndDevice')
            _, paired = sealed_artifact(artifacts, 'pm', 'EndDevice', client, registry)
            if paired['sourceCommit'] != entry['sourceCommit']:
                raise CanaryError('PM Router and Client have different source commits')
            matrix = {'hardwareAcceptance': False, 'compiledBothRoles': True,
                      'sourceCommit': entry['sourceCommit'],
                      'artifacts': [{'role': r, 'build': e['build'], 'imageType': e['imageType'],
                                     'sha256': e['otaSha256']}
                                    for r, e in (('Router', entry), ('EndDevice', paired))]}
            matrix_path = workdir / 'pm_router_matrix.json'
            packaged = Path(artifacts) / 'pm-role-matrix.json'
            write_once(matrix_path, packaged.read_bytes() if packaged.is_file() else
                       (json.dumps(matrix, indent=2) + '\n').encode('utf8'))
            profile['pm_router_matrix_evidence'] = str(matrix_path)
    else:
        if not device.get('relay_physical_mode'):
            raise CanaryError('Non-PM canary requires the device relay_physical_mode')
        profile['preflash_relay_physical_mode'] = device['relay_physical_mode']
        if device.get('recovery_evidence'):
            profile['recovery_evidence'] = str(outside_repo(
                device['recovery_evidence'], 'recovery_evidence'))
    overrides = device.get('overrides', {})
    profile.update(overrides)
    # Global BSEED owner policy: NO automatic OFF, preserve ON/OFF as found.
    # Metering is diagnostic regardless of the amount of power being drawn.
    if profile.get('auto_relay_off') is True:
        raise CanaryError('Automatic relay-OFF prohibited for BSEED migrations')
    profile['auto_relay_off'] = False
    profile['relay_state_policy'] = 'preserve'
    profile['operator_connected_load_risk_accepted'] = True
    profile.setdefault('relay_get_key', 'state_relay')
    from bseed_relay_state_policy import validate as validate_relay_preserve
    try:
        validate_relay_preserve(profile)
    except ValueError as error:
        raise CanaryError(str(error)) from error
    profile_path = workdir / 'profile.json'
    write_once(profile_path, (json.dumps(profile, indent=2, sort_keys=True) + '\n').encode('utf8'))
    return profile_path, profile


def publish_folder(name, build):
    return '%s-%s' % (name, build)


class HaPublisher:
    """Upload the image and single-target index to the HA www folder for one run.

    Only this run's own folder is created and always removed again on exit,
    so a canary leaves no served firmware behind.
    """

    def __init__(self, site, profile, run=subprocess.run):
        self.alias = site['publish']['ssh_alias']
        self.folder = (site['publish']['remote_dir'].rstrip('/') + '/' +
                       publish_folder(profile['device'], profile['postflash_build']))
        self.profile, self.run, self.created = profile, run, False

    def ssh(self, command):
        result = self.run(['ssh', '-n', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                           self.alias, command], capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise CanaryError('HA publish command failed: %s' % command)

    def copy(self, local, remote):
        result = self.run(['scp', '-q', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                           local, '%s:%s/%s' % (self.alias, self.folder, remote)],
                          capture_output=True, text=True, timeout=300)
        if result.returncode != 0:
            raise CanaryError('HA publish upload failed: %s' % remote)

    def upload_image(self):
        """Before prepare: the campaign verifies the image at its served URL."""
        self.ssh("mkdir -p '%s'" % self.folder)
        self.created = True
        self.copy(self.profile['image'], 'firmware.ota')

    def upload_index(self):
        """After prepare, which writes the verified single-target index."""
        self.copy(self.profile['index_output'], 'index.json')
        print('CANARY_PUBLISHED', self.folder, flush=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.created:
            self.ssh("rm -rf -- '%s'" % self.folder)
            print('CANARY_UNPUBLISHED', self.folder, flush=True)


class NoPublisher:
    def upload_image(self):
        pass

    def upload_index(self):
        pass


class LanServer:
    """Serve only the private serve_root for the duration of one canary."""

    def __init__(self, root, bind, port):
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
        self.httpd = http.server.ThreadingHTTPServer((bind, int(port)), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def stages(profile, flash, confirm_ieee, confirm_unloaded):
    sequence = [('prepare', []), ('preflight', [])]
    sequence.append(('qualify', []) if profile['non_pm'] else ('check', []))
    if flash:
        extra = ['--confirm-ieee', confirm_ieee]
        if confirm_unloaded:
            extra.append('--confirm-load-unplugged')
        sequence += [('flash', extra), ('status', [])]
    return sequence


def require_flash_confirmation(profile, confirm_ieee, confirm_unloaded):
    if confirm_ieee != profile['ieee']:
        raise CanaryError('Flash refused: --confirm-ieee must equal %s exactly' % profile['ieee'])
    physical = profile['non_pm'] or profile.get('pm_preflash_load_proof') == 'physically_unloaded'
    from bseed_operator_load_policy import require_preserve_state_for_flash
    require_preserve_state_for_flash(profile)
    if not physical and confirm_unloaded:
        raise CanaryError('--confirm-load-unplugged applies only to physical-proof boards')


def run(site, profile_path, profile, *, flash=False, confirm_ieee=None,
        confirm_unloaded=False, call=subprocess.call, publish_run=subprocess.run):
    if flash:
        require_flash_confirmation(profile, confirm_ieee, confirm_unloaded)
    elif confirm_ieee or confirm_unloaded:
        raise CanaryError('Confirmations are only accepted together with --flash')
    campaign = [sys.executable, '-u', str(ROOT / 'helper_scripts/bseed_ota_campaign.py'),
                '--profile', str(profile_path)]
    if site.get('publish'):
        serving = HaPublisher(site, profile, run=publish_run)
    else:
        serving = LanServer(site['serve_root'], site.get('serve_bind', '0.0.0.0'),
                            site['serve_port'])
    with serving:
        publisher = serving if isinstance(serving, HaPublisher) else NoPublisher()
        publisher.upload_image()
        for mode, extra in stages(profile, flash, confirm_ieee, confirm_unloaded):
            print('CANARY_STAGE', mode, profile['device'], flush=True)
            status = call(campaign + ['--mode', mode] + extra)
            if status:
                print('CANARY_STOPPED', mode, 'exit', status, 'no retry', flush=True)
                return status
            if mode == 'prepare':
                publisher.upload_index()
    if not flash:
        print('CANARY_QUALIFIED_NO_FLASH', profile['device'], profile['postflash_build'], flush=True)
        return 0
    print('CANARY_SOFTWARE_GATES_PASSED', profile['device'], profile['postflash_build'],
          dt.datetime.now(dt.timezone.utc).isoformat(), flush=True)
    print('Hardware acceptance still requires, on this socket:')
    for item in CHECKLIST['pm' if profile['require_pm'] else 'nonpm'] + CHECKLIST[profile['postflash_role']]:
        print('  - ' + item)
    print('  - 24 h soak before advancing to another socket')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=['discover', 'plan', 'run'])
    parser.add_argument('--site', required=True, help='Private site file outside git')
    parser.add_argument('--device', help='Device name from the site roster (discover: all)')
    parser.add_argument('--artifacts',
                        help='Downloaded bseed-flash-candidates-<sha> directory')
    parser.add_argument('--flash', action='store_true', help='Submit the OTA after all read-only gates')
    parser.add_argument('--confirm-ieee', help='Exact target IEEE, required with --flash')
    parser.add_argument('--confirm-load-unplugged', action='store_true',
                        help='Non-PM: operator just verified no appliance is attached')
    args = parser.parse_args(argv)
    try:
        site = load_site(args.site)
        if args.command == 'discover':
            if args.flash or args.confirm_ieee or args.confirm_load_unplugged:
                raise CanaryError('discover is read-only')
            names = [args.device] if args.device else sorted(site['devices'])
            for name in names:
                print(json.dumps(discover(site, name), indent=2, sort_keys=True), flush=True)
            return 0
        if not args.device or not args.artifacts:
            raise CanaryError('plan/run need --device and --artifacts')
        profile_path, profile = build_profile(site, args.device, args.artifacts)
        print('CANARY_PROFILE', profile_path, flush=True)
        if args.command == 'plan':
            if args.flash or args.confirm_ieee or args.confirm_load_unplugged:
                raise CanaryError('plan never flashes; use run --flash')
            for mode, _ in stages(profile, True, '<ieee>', profile['non_pm']):
                print('  would run', mode)
            return 0
        return run(site, profile_path, profile, flash=args.flash, confirm_ieee=args.confirm_ieee,
                   confirm_unloaded=args.confirm_load_unplugged)
    except (CanaryError, OSError, ValueError) as error:
        print('CANARY_REFUSED', error, file=sys.stderr, flush=True)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
