"""Read-only group discovery for BSEED. No OTA checks, commands or lock writes."""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import threading
from pathlib import Path
import subprocess
import sys
import tempfile

import bseed_canary as canary
from bseed_converter_gate import DEFAULT_CONVERTER_PATH, fetch_deployed_converter
from bseed_converter_release import INCIDENT_MARKERS
from bseed_incident_collect import supports_incident_journal
from bseed_socket_migrate import inventory
from bseed_network_campaign_lock import authority_path, read_lock
from bseed_ota_identity import DEFAULT_REGISTRY, load_registry
from bseed_z2m_state_refresh import converter_accepts_build

REPO = 'analienx/tuya-zigbee-switch'


def command(*args, timeout=60):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f'{args[0]} {args[1]} failed (exit {result.returncode})')
    return result.stdout.strip()


def api(path):
    return json.loads(command('gh', 'api', f'repos/{REPO}/{path}'))


def current_main():
    main = api('commits/main')
    sha = main['sha']
    tree = main['commit']['tree']['sha']
    if command('git', '-C', str(canary.ROOT), 'rev-parse', 'HEAD^{tree}') != tree:
        raise ValueError('Checkout tree differs from remote main; use a current clean deployment checkout')
    if command('git', '-C', str(canary.ROOT), 'status', '--porcelain'):
        raise ValueError('Tracked files are dirty; use a clean deployment checkout')
    return sha


def merged_head(run, main):
    head = run['head_sha']
    if run.get('event') != 'pull_request':
        return api(f'compare/{head}...{main}')['status'] in ('ahead', 'identical')
    # The PR merge commit can be different from its reviewed head (squash).
    for pr in api(f'commits/{head}/pulls?per_page=100'):
        if (pr.get('base', {}).get('ref') == 'main' and
                pr.get('head', {}).get('sha') == head and pr.get('merged_at') and
                pr.get('merge_commit_sha')):
            if api(f"compare/{pr['merge_commit_sha']}...{main}")['status'] in ('ahead', 'identical'):
                return True
    return False


def verify_package(folder, source, variants, registry):
    meta = json.loads((folder / 'CANDIDATE_PACKAGE.json').read_text(encoding='utf8'))
    if (meta.get('sourceCommit') != source or meta.get('offlineIntegrityVerified') is not True
            or meta.get('hardwareAcceptance') is not False):
        raise ValueError('Package provenance or integrity evidence is invalid')
    for board, role in variants:
        canary.sealed_artifact(folder, board, role, canary.candidate(board, role), registry)
    for name in ('pm-role-matrix.json', 'zigbee2mqtt/switch_custom.js',
                 'zigbee2mqtt/converter-release.json', 'zigbee2mqtt/bseed_incident.js'):
        path = folder / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != meta.get('companionSha256', {}).get(name):
            raise ValueError(f'Package companion integrity mismatch: {name}')


def resolve_package(main, variants, *, pages=3):
    registry = load_registry(DEFAULT_REGISTRY)
    rejected = 0
    for page in range(1, pages + 1):
        runs = api('actions/workflows/bseed-candidate-finalize.yml/runs'
                   f'?status=success&per_page=30&page={page}')['workflow_runs']
        for run in runs:
            if not merged_head(run, main):
                continue
            head = run['head_sha']
            name = 'bseed-flash-candidates-' + head
            artifacts = api(f"actions/runs/{run['id']}/artifacts?per_page=100")['artifacts']
            matches = [a for a in artifacts if a['name'] == name and not a['expired']]
            if len(matches) != 1:
                continue
            with tempfile.TemporaryDirectory(prefix='bseed-discovery-') as tmp:
                folder = Path(tmp)
                try:
                    command('gh', 'run', 'download', str(run['id']), '--repo', REPO,
                            '--name', name, '--dir', tmp, timeout=120)
                    verify_package(folder, head, variants, registry)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, canary.CanaryError):
                    rejected += 1
                    continue
            return {'source': head, 'run': run['id'], 'artifact': matches[0]['id'],
                    'url': f"https://github.com/{REPO}/actions/runs/{run['id']}/artifacts/{matches[0]['id']}"}
        if len(runs) < 30:
            break
    raise ValueError(f'No matching verified merged package in {pages * 30} recent successful runs '
                     f'({rejected} package(s) rejected); do not substitute an older build')


def match_target(rows, name, pin):
    exact = [r for r in rows if r.get('friendly_name') == name or
             str(r.get('ieee_address', '')).lower() == pin.lower()]
    if len(exact) != 1 or exact[0].get('friendly_name') != name or (
            str(exact[0].get('ieee_address', '')).lower() != pin.lower()):
        raise ValueError('Live name/IEEE mapping missing or conflicting')
    row = exact[0]
    boards = [b for b, spec in canary.BOARDS.items()
              if (row.get('manufacturer'), row.get('model_id')) == (spec['manufacturer'], spec['model'])]
    if len(boards) != 1 or row.get('type') not in canary.ROLE_KEYS:
        raise ValueError('Unsupported or unknown board/role')
    if row.get('interview_state') != 'SUCCESSFUL' or not row.get('software_build_id'):
        raise ValueError('Interview or build missing')
    return row, boards[0]


def scan_prior_locks(site, pins):
    """Scan each configured root once; report unresolved locks conservatively."""
    roots = [Path(site['campaign_root']), *map(Path, site.get('lock_search_roots', []))]
    roots += [Path(root) for name in pins
              for root in site['devices'][name].get('prior_workdirs', [])]
    roots = sorted({canary.outside_repo(p, 'lock root') for p in roots},
                   key=lambda p: len(p.parts))
    if not roots or any(not p.is_dir() for p in roots):
        raise ValueError('One or more configured campaign lock roots are missing')
    selected = []
    for root in roots:
        if not any(root.is_relative_to(parent) for parent in selected):
            selected.append(root)
    result = {name: [] for name in pins}

    def fail(error):
        raise error

    for root in selected:
        for directory, _, files in os.walk(root, onerror=fail, followlinks=False):
            if 'ACTIVE_LOCK.json' not in files:
                continue
            path = Path(directory) / 'ACTIVE_LOCK.json'
            record = json.loads(path.read_text(encoding='utf8'))
            if not isinstance(record, dict):
                raise ValueError('Malformed campaign lock')
            for name, pin in pins.items():
                if (record.get('device') == name or
                        str(record.get('ieee', '')).lower() == pin.lower()):
                    same_ieee = str(record.get('ieee', '')).lower() == pin.lower()
                    result[name].append({'path': str(path), 'phase': record.get('phase'),
                                         'clean': same_ieee and record.get('phase') in canary.CLEAN_LOCK_PHASES})
    return result


def observe_ota(site, rows, seconds=5):
    """Passive MQTT observation only; absent retained state is not idle proof."""
    import paho.mqtt.client as mqtt
    import yaml
    cfg = yaml.safe_load(Path(site['mqtt_config']).read_text(encoding='utf8'))['mqtt']
    base = cfg.get('base_topic', 'zigbee2mqtt')
    names = {r['friendly_name'] for r in rows if r.get('friendly_name') and r.get('type') != 'Coordinator'}
    states, connected, bridge_state = {}, threading.Event(), {}
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set(cfg.get('user', ''), cfg.get('password', ''))

    def on_connect(c, _u, _flags, reason, _props):
        if not reason.is_failure:
            c.subscribe([(base + '/+', 0), (base + '/bridge/state', 0)])
            connected.set()

    def on_message(_c, _u, m):
        try:
            value = json.loads(m.payload)
            if m.topic == base + '/bridge/state':
                bridge_state['state'] = value.get('state') if isinstance(value, dict) else value
                return
            name = m.topic.removeprefix(base + '/')
            if name in names and isinstance(value, dict) and isinstance(value.get('update'), dict):
                update = value['update']
                if update.get('state'):
                    states[name] = {'state': update['state'], 'progress': update.get('progress'),
                                    'retained': bool(m.retain)}
        except (ValueError, TypeError):
            return

    client.on_connect, client.on_message = on_connect, on_message
    client.connect(site['broker'], 1883, 10)
    client.loop_start()
    try:
        if not connected.wait(5):
            raise ValueError('MQTT observation connection was not established')
        threading.Event().wait(seconds)
    finally:
        client.loop_stop()
        client.disconnect()
    return {'bridge_state': bridge_state.get('state'),
            'observed_updating': {k: v for k, v in states.items() if v['state'] == 'updating'},
            'devices_with_ota_state': len(states), 'inventory_devices': len(names),
            'absence_proves_idle': False}


def network_leases(site):
    root = Path(site['network_lock_dir'])
    if not root.is_dir():
        raise ValueError('Network lock authority directory missing')
    base = authority_path(root, site['network_id'])
    paths = [base, *sorted(root.glob(base.stem + '.slot-*.json'))]
    leases = [dict(ieee=record.get('ieee'), phase=record.get('phase'))
              for p in paths if (record := read_lock(p)) is not None]
    if base.with_suffix('.role-recovery-lock').exists():
        leases.append({'phase': 'role_recovery_window'})
    return leases


def discover(site, group, main):
    names = site.get('groups', {}).get(group)
    if not isinstance(names, list) or not names or len(set(names)) != len(names):
        raise ValueError('Missing, empty or duplicate group in private site')
    pins = {name: site['devices'][name]['ieee'] for name in names}
    if any(not isinstance(p, str) or not re.fullmatch(r'0x[0-9a-fA-F]{16}', p) for p in pins.values()):
        raise ValueError('Invalid private IEEE pin')
    if len({p.lower() for p in pins.values()}) != len(pins):
        raise ValueError('Duplicate IEEE pins in private roster')
    rows = inventory(site)  # coordinator identity checked by existing migration helper
    observed_at = dt.datetime.now(dt.timezone.utc).isoformat()
    report = {'main': main, 'inventory_at': observed_at,
              'inventory_source': 'Zigbee2MQTT retained bridge inventory (not fresh wire build proof)',
              'hardware_acceptance': False, 'ota_authorized': False, 'devices': []}
    variants = set()
    for name, pin in pins.items():
        out = {'device': name, 'ieee': pin, 'blockers': []}
        report['devices'].append(out)
        try:
            row, board = match_target(rows, name, pin)
            role = row['type']
            out.update(board=board, role=role, installed=row['software_build_id'],
                       candidate=canary.candidate(board, role)['build'],
                       last_seen=row.get('last_seen'))
            variants.add((board, role))
        except ValueError as exc:
            out['blockers'].append(str(exc))
    if variants:
        try:
            report['package'] = resolve_package(main, variants)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            report['package_error'] = str(exc)
    try:
        report['network_leases'] = network_leases(site)
    except (ValueError, OSError) as exc:
        report['network_lease_error'] = str(exc)
    try:
        report['ota_observation'] = observe_ota(site, rows)
    except (ValueError, OSError, RuntimeError) as exc:
        report['ota_observation_error'] = type(exc).__name__
    try:
        prior_locks = scan_prior_locks(site, pins)
    except (ValueError, OSError, canary.CanaryError):
        prior_locks = None
    converter = None
    if any(d.get('board') == 'pm' for d in report['devices']):
        try:
            converter = fetch_deployed_converter(site['pm_ssh_host'], site.get('pm_ssh_user', 'root'),
                                                 site['pm_ssh_key'], site.get('z2m_converter_path', DEFAULT_CONVERTER_PATH))
            report['converter_sha256'] = hashlib.sha256(converter.encode()).hexdigest()
        except Exception as exc:
            report['converter_error'] = type(exc).__name__
    for out in report['devices']:
        if 'board' not in out:
            out['status'] = 'BLOCKED'
            continue
        name, board, role = out['device'], out['board'], out['role']
        if prior_locks is None:
            out['blockers'].append('Prior campaign lock scan failed')
        else:
            out['locks'] = prior_locks[name]
            if any(not lock['clean'] for lock in out['locks']):
                out['blockers'].append('Unresolved prior campaign; review canonical reconciliation')
        observation = report.get('ota_observation', {})
        if observation.get('bridge_state') != 'online':
            out['blockers'].append('Bridge state unknown or offline')
        if observation.get('observed_updating'):
            out['blockers'].append('OTA activity observed; reconcile before starting')
        if 'package' not in report:
            out['blockers'].append('No verified matching package')
        if report.get('network_leases') or 'network_leases' not in report:
            out['blockers'].append('Network lease active or unknown')
        if board == 'pm':
            out['converter_support'] = (converter_accepts_build(converter, out['candidate'])
                                        if converter is not None else None)
            if out['converter_support'] is not True:
                out['blockers'].append('Deployed converter support missing or unknown')
            if converter is not None and supports_incident_journal(out['candidate']):
                out['incident_summary'] = all(marker in converter for marker in INCIDENT_MARKERS)
        else:
            out['converter_support'] = None
            out['blockers'].append('Non-PM converter/recovery qualification not checked')
        out['status'] = ('BLOCKED' if out['blockers'] else
                         'CURRENT' if out['installed'] == out['candidate'] else 'PREPARE')
        # Discovery never asserts fresh link or wire identity, no OTA activity
        # outside the lease authority, physical safety or flash eligibility.
        out['remaining_checks'] = ['fresh device-originated identity and relay baseline',
                                   'live network OTA activity and topology',
                                   'exact campaign preflight and hardware acceptance']
    return report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=['discover'])
    p.add_argument('--group', required=True)
    p.add_argument('--json', action='store_true', help='Emit full machine-readable report')
    p.add_argument('--site', default=os.environ.get('BSEED_SITE'),
                   help='Permanent private site JSON outside git (or BSEED_SITE)')
    args = p.parse_args(argv)
    try:
        if not args.site:
            raise ValueError('Set BSEED_SITE or pass --site')
        main_sha = current_main()
        site = canary.load_site(args.site)
        report = discover(site, args.group, main_sha)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print('Remote main:', report['main'])
            print('Inventory:', report['inventory_at'], report['inventory_source'])
            print('Package:', report.get('package', {}).get('url') or report.get('package_error', 'unavailable'))
            print('Network leases:', report.get('network_leases', 'unknown'))
            print('Passive OTA:', report.get('ota_observation', 'unknown'))
            for device in report['devices']:
                print(f"{device['device']} | {device.get('role', '?')} | "
                      f"{device.get('installed', '?')} -> {device.get('candidate', '?')} | {device['status']}")
                for blocker in device['blockers']:
                    print('  BLOCKER:', blocker)
                for lock in device.get('locks', []):
                    if not lock['clean']:
                        print('  LOCK:', lock['phase'], lock['path'])
            print('Read-only: PREPARE is not flash eligibility. Fresh identity, relay, topology and preflight remain required.')
        return 2 if any(d['status'] == 'BLOCKED' for d in report['devices']) else 0
    except (ValueError, RuntimeError, OSError, KeyError, subprocess.SubprocessError, canary.CanaryError) as exc:
        print(f'DISCOVERY_BLOCKED: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
