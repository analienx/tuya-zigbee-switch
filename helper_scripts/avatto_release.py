"""Build and verify the four AVATTO Telink candidates. No device access."""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys

import yaml

from bseed_ota_identity import IdentityError, parse_ota_header
from bseed_pm_release import extract_native_image, verify_telink_image


ROOT = Path(__file__).resolve().parents[1]
OTA_DIR = ROOT / 'zigbee2mqtt' / 'ota'
REGISTRY = OTA_DIR / 'avatto_identity.json'
BUILD_DIR = ROOT / 'build' / 'avatto'
LEGACY_BUILD = '1.1.2-8542fc05'
LEGACY_VERSION = 0x11023000
LEGACY_CANDIDATES = {0x11023001, 0x11023020}
ARTIFACTS = ('forward.ota', 'forward.bin')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')


def load_registry(path=REGISTRY):
    return read_json(path)


def candidate(name, registry):
    variant = registry['variants'][name]
    return dict(registry['boards'][variant['board']], **variant['versions'][-1],
                name=name, role=variant['role'], type=variant['image_type'],
                manufacturer_code=registry['manufacturer_code'])


def validate_registry(registry):
    db = yaml.safe_load((ROOT / 'device_db.yaml').read_text(encoding='utf-8'))
    outside_types = {board.get(key) for board in db.values() if isinstance(board, dict)
                     for key in ('firmware_image_type', 'stock_image_type')}
    outside_types.update(line['image_type'] for line in read_json(OTA_DIR / 'bseed_identity.json')['lines'])
    if registry['manufacturer_code'] != 4417:
        raise IdentityError('AVATTO candidates require the Telink manufacturer code')
    expected = {(key, role) for key in registry['boards'] for role in ('Router', 'EndDevice')}
    actual = {(variant['board'], variant['role']) for variant in registry['variants'].values()}
    if expected != actual or len(expected) != 4 or len(registry['variants']) != 4:
        raise IdentityError('Expected exactly two AVATTO boards with two roles each')
    used_types, used_builds = set(), set()
    allowed_index_entries = {}
    for name, variant in registry['variants'].items():
        target = candidate(name, registry)
        board = db[target['board']]
        if (board['config_str'], board['firmware_image_type'], board['mcu'], board['neutral'],
                board['output'], board['stock_manufacturer_id']) != (
                target['config'], target['legacy_type'], 'TLSR8258', 'required',
                'relay', target['manufacturer_code']):
            raise IdentityError(f'{name}: board definition has drifted')
        image_type = variant['image_type']
        if image_type in outside_types or image_type in used_types or not 0 <= image_type < 0xffc0:
            raise IdentityError(f'{name}: colliding or invalid native image type {image_type}')
        used_types.add(image_type)
        previous = max({LEGACY_VERSION} | LEGACY_CANDIDATES)
        for version in variant['versions']:
            build = version['build']
            if not re.fullmatch(r'[!-~]{1,16}', build) or build in used_builds:
                raise IdentityError(f'{name}: invalid or reused Basic build ID {build!r}')
            if not previous < version['version'] < 0xffffffff:
                raise IdentityError(f'{name}: file version must strictly increase')
            if datetime.strptime(version['date'], '%Y%m%d').strftime('%Y%m%d') != version['date']:
                raise IdentityError(f'{name}: build date must be YYYYMMDD')
            if 'seal' in version:
                seal = version['seal']
                if (not re.fullmatch(r'[0-9a-f]{40}', seal['source'])
                        or not re.fullmatch(r'[0-9a-f]{128}', seal['native_sha512'])
                        or not isinstance(seal['run_id'], int) or seal['run_id'] < 1):
                    raise IdentityError(f'{name}: invalid seal')
                wrapper = seal.get('legacy_sha512')
                if (target['role'] == 'Router') != bool(wrapper) or (
                        wrapper and not re.fullmatch(r'[0-9a-f]{128}', wrapper)):
                    raise IdentityError(f'{name}: invalid legacy seal')
                allowed_index_entries[image_type, version['version']] = (
                    seal['native_sha512'], target['manufacturer'], target['model'])
            previous = version['version']
            used_builds.add(build)
    for path in OTA_DIR.glob('index*.json'):
        for entry in read_json(path):
            if entry.get('imageType') not in used_types:
                continue
            sealed = allowed_index_entries.get((entry['imageType'], entry.get('fileVersion')))
            names = entry.get('manufacturerName') or []
            if (sealed is None or entry.get('manufacturerCode') != registry['manufacturer_code']
                    or len(names) != 1 or (entry.get('sha512'), names[0], entry.get('modelId')) != sealed):
                raise IdentityError(f'{path.name}: colliding or unsealed AVATTO index identity')


def validate_seal_history(registry, previous):
    for name, old in previous.get('variants', {}).items():
        old_seals = [version for version in old['versions'] if 'seal' in version]
        if not old_seals:
            continue
        current = registry.get('variants', {}).get(name, {})
        if (current.get('image_type'), current.get('role'), current.get('board')) != (
                old['image_type'], old['role'], old['board']) or any(
                version not in current.get('versions', []) for version in old_seals):
            raise IdentityError(f'{name}: sealed AVATTO identity cannot be removed or changed')


def digest(data, algorithm='sha256'):
    return hashlib.new(algorithm, data).hexdigest()


def verify_artifact(data, target, *, legacy=False, require_seal=False):
    if legacy and target['role'] != 'Router':
        raise IdentityError('Only the AVATTO Router has a legacy migration wrapper')
    transport = target['legacy_type'] if legacy else target['type']
    verify_telink_image(data, target, transport_type=transport)
    payload = extract_native_image(data, parse_ota_header(data))
    if any(payload[offset:offset + 4] == b'KNLT' for offset in (0x8008, 0x20008)):
        raise IdentityError('Unexpected second Telink startup marker')
    if target['config'].encode('ascii') + b'\0' not in payload:
        raise IdentityError('Firmware board configuration differs from the release registry')
    seal = target.get('seal')
    if require_seal and not seal:
        raise IdentityError('AVATTO campaign requires a sealed identity')
    seal_key = 'legacy_sha512' if legacy else 'native_sha512'
    if seal and digest(data, 'sha512') != seal[seal_key]:
        raise IdentityError('Sealed AVATTO identity has different bytes')
    return payload


def legacy_wrapper(native, target, *, require_seal=False):
    payload = verify_artifact(native, target, require_seal=require_seal)
    wrapper = bytearray(native)
    struct.pack_into('<H', wrapper, 12, target['legacy_type'])
    if verify_artifact(wrapper, target, legacy=True, require_seal=require_seal) != payload:
        raise IdentityError('Migration wrapper payload differs from native image')
    return bytes(wrapper)


def validate_macros(path, target):
    macros = dict(re.findall(r'^#define (\w+) (.+)$', path.read_text(), re.MULTILINE))
    client = target['role'] == 'EndDevice'
    expected = {'BSEED_LINK_POLICY': '1', 'AVATTO_NATIVE_OTA': '1',
                'ZB_MAC_RX_ON_WHEN_IDLE': '1', 'IMAGE_TYPE': str(target['type']),
                'ZB_ED_ROLE' if client else 'ZB_ROUTER_ROLE': '1'}
    if client:
        expected.update(BSEED_MAINS_CLIENT='1', DEBOUNCE_DELAY_MS='50')
    for name, value in expected.items():
        if macros.get(name) != value:
            raise IdentityError(f"{target['name']}: expected {name}={value}, got {macros.get(name)}")
    for name in ('PM_ENABLE', 'ZB_ROUTER_ROLE' if client else 'ZB_ED_ROLE',
                 'BSEED_PM_B28WRPVX', 'LED_DIMMING'):
        if macros.get(name, '0') != '0':
            raise IdentityError(f"{target['name']}: unexpected {name}")
    return expected


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()


def build(target):
    from avatto_boot import verify_startup
    from bseed_pm_ota_activation import verify_activation

    head = git('rev-parse', 'HEAD')
    if head != os.environ.get('EXPECTED_HEAD', head) or git('status', '--porcelain'):
        raise IdentityError('AVATTO requires an exact, clean GitHub candidate checkout')
    folder = BUILD_DIR / target['name']
    folder.mkdir(parents=True, exist_ok=False)
    native, binary = (folder / artifact for artifact in ARTIFACTS)
    base = ['make', '-C', 'src/telink']
    if target['role'] == 'EndDevice':
        base += ['-f', 'client.mk']
    flags = [
        'AVATTO_NATIVE_OTA=1',
        'BSEED_LINK_POLICY=1',
        f"BSEED_BUILD_DATE={target['date']}",
        f"CONFIG_STR={target['config']}",
        f"VERSION_STR={target['build']}",
        f"FILE_VERSION={target['version']}",
        f"IMAGE_TYPE={target['type']}",
        f'BIN_FILE={binary}',
        f'OTA_FILE={native}',
        f"OTA_VERSION={target['version']}",
    ]
    subprocess.run(base + ['clean'], cwd=ROOT, check=True)
    subprocess.run(base + ['build', 'ota', *flags], cwd=ROOT, check=True)

    layout_file = folder / 'tc32-symbols.txt'
    with layout_file.open('w', encoding='utf-8') as layout:
        subprocess.run([str(ROOT / 'telink_tools/toolchain/tc32/bin/tc32-elf-objdump'),
                        '-t', 'build/telink/tlc_switch.elf'], cwd=ROOT, stdout=layout, check=True)
    macros_path = folder / 'profile-macros.txt'
    shutil.copyfile(ROOT / 'build/telink/profile-macros.txt', macros_path)
    macros = validate_macros(macros_path, target)

    native_bytes = native.read_bytes()
    verify_artifact(native_bytes, target)
    migration_digest = None
    if target['role'] == 'Router':
        migration_digest = digest(legacy_wrapper(native_bytes, target), 'sha512')
    native_hash = digest(native_bytes)
    manifest = {
        'sourceCommit': head,
        'variant': target['name'],
        'board': target['board'],
        'role': target['role'],
        'swBuildId': target['build'],
        'dateCode': target['date'],
        'otaHeader': parse_ota_header(native_bytes),
        'config': target['config'],
        'profileMacros': macros,
        'artifacts': {path.name: {'bytes': path.stat().st_size, 'sha256': digest(path.read_bytes()),
                                  'sha512': digest(path.read_bytes(), 'sha512')}
                      for path in (native, binary)},
        'legacyWrapperSha512': migration_digest,
        'hardwareAcceptance': False,
    }
    write_json(folder / 'manifest.json', manifest)
    manifest['tc32Startup'] = verify_startup(native, layout_file, native_hash, target)
    manifest['tc32Activation'] = verify_activation(native, layout_file, native_hash, native, native_hash)
    write_json(folder / 'BOOT_REPORT.json', manifest)


def summarize(registry, folders, head, run_id):
    reports, seals = {}, {}
    for name in registry['variants']:
        folder = folders / f'avatto-{name}-{head}'
        report = read_json(folder / 'BOOT_REPORT.json')
        target = candidate(name, registry)
        native = (folder / 'forward.ota').read_bytes()
        verify_artifact(native, target)
        if (report['sourceCommit'], report['variant'], report['role'], report['swBuildId'],
                report['artifacts']['forward.ota']['sha256']) != (
                head, name, target['role'], target['build'], digest(native)):
            raise IdentityError(f'{name}: invalid build provenance')
        if not report['tc32Startup'] or not report['tc32Activation']:
            raise IdentityError(f'{name}: missing TC32 evidence')
        if any(report['artifacts']['forward.ota']['sha256']
               == other['artifacts']['forward.ota']['sha256'] for other in reports.values()):
            raise IdentityError(f'{name}: duplicate native OTA bytes')
        reports[name] = report
        seal = {'source': head, 'run_id': run_id, 'native_sha512': digest(native, 'sha512')}
        if target['role'] == 'Router':
            seal['legacy_sha512'] = digest(legacy_wrapper(native, target), 'sha512')
            if seal['legacy_sha512'] != report['legacyWrapperSha512']:
                raise IdentityError(f'{name}: migration wrapper proof does not match')
        seals[name] = target.get('seal', seal)
    return reports, seals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('matrix')
    build_args = commands.add_parser('build')
    build_args.add_argument('variant', nargs='?')
    summary = commands.add_parser('summary')
    summary.add_argument('folders', type=Path)
    wrap = commands.add_parser('wrap')
    wrap.add_argument('variant')
    wrap.add_argument('native', type=Path)
    wrap.add_argument('output', type=Path)
    args = parser.parse_args()
    registry = load_registry()
    validate_registry(registry)
    if args.command == 'matrix':
        registry_path = REGISTRY.relative_to(ROOT).as_posix()
        for ref in {os.environ.get('EXPECTED_BASE'), 'HEAD^'} - {None, ''}:
            if git('ls-tree', ref, '--', registry_path):
                validate_seal_history(registry, json.loads(git('show', f'{ref}:{registry_path}')))
        print(json.dumps({'variant': list(registry['variants'])}))
    elif args.command == 'build':
        for name in ([args.variant] if args.variant else registry['variants']):
            build(candidate(name, registry))
    elif args.command == 'summary':
        head = os.environ['EXPECTED_HEAD']
        if git('rev-parse', 'HEAD') != head:
            raise IdentityError('Summary must run at the exact candidate head')
        reports, seals = summarize(registry, args.folders, head, int(os.environ['GITHUB_RUN_ID']))
        write_json(Path('RELEASE_SET.json'), {'sourceCommit': head, 'variants': reports})
        write_json(Path('SEAL_PROPOSAL.json'), seals)
    elif args.command == 'wrap':
        if args.output.resolve().is_relative_to(ROOT):
            raise IdentityError('AVATTO migration wrappers belong outside the repository')
        data = legacy_wrapper(args.native.read_bytes(), candidate(args.variant, registry),
                              require_seal=True)
        with args.output.open('xb') as stream:
            stream.write(data)


if __name__ == '__main__':
    try:
        main()
    except (IdentityError, KeyError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
