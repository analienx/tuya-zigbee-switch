"""Universal application-only SWire launcher for ZG-204Z and ZG-204ZL.

Native headers select the board and latest verified image automatically.
Shared stock identities require an exact inventory match or explicit board
confirmation. No full backup, no blind downgrade, no cross-board image.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys

import flash_zg204zl as common
import flash_zg204z as pir

BOARDS = {'ZG-204ZL': (0x1141, 0x0232), 'ZG-204Z': (0x1141, 0x0240)}
VERSION = 'v0159'
FILE_VERSION = 0x01593001
STOCK_TYPE = (0x1286, 0x0203)
STOCK_MAX_SIZE = common.ERASE_END + 256  # bounded existing stock tail, never erased


def header_fields(header):
    if len(header) != 32 or header[6:12] != b'\x5d\x02KNLT':
        raise ValueError('Unrecognized TLSR8258 application header')
    return ((int.from_bytes(header[18:20], 'little'),
             int.from_bytes(header[20:22], 'little')),
            int.from_bytes(header[2:6], 'little'),
            int.from_bytes(header[24:28], 'little'))


def validate_source(header):
    identity, version, size = header_fields(header)
    if identity in BOARDS.values():
        first = 0x01403001 if identity == BOARDS['ZG-204ZL'] else 0x01413001
        if not (first <= version <= FILE_VERSION and version & 0xffff == 0x3001
                and 4096 <= size <= common.ERASE_END):
            raise ValueError(f'Unsupported native application version or size: {version:#010x}, {size}')
        return
    # The stock OTA type is shared. Its revision and declared size are not
    # board identifiers. Admit the known stock format and a bounded tail;
    # choose_board must independently resolve the actual physical board.
    if (identity == STOCK_TYPE and version & 0xffff == 0x3001
            and 0 < (version >> 16) < 0xffff
            and 4096 <= size <= STOCK_MAX_SIZE):
        return
    raise ValueError(f'Unrecognized board/application identity: {identity}, {version:#010x}, {size}')


def read_inventory(path):
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding='utf8'))
    if not isinstance(data, dict):
        raise ValueError('Inventory must map IEEE to board/name')
    result = {}
    for key, entry in data.items():
        ieee = pir.normalize_ieee(key)
        if (ieee in result or not isinstance(entry, dict)
                or entry.get('board') not in BOARDS
                or not isinstance(entry.get('name'), str) or not entry['name']):
            raise ValueError('Invalid or duplicate inventory entry')
        result[ieee] = {'board': entry['board'], 'name': entry['name']}
    return result


# Exact fingerprints from zigbee-herdsman-converters src/devices/hobeian.ts,
# revision 88590898880bc96c62bfa4c663f61c33e11b96a5. Never classify arbitrary TS0601.
LUX_TUYA_FINGERPRINTS = frozenset((
    '_TZE200_3towulqd', '_TZE200_1ibpyhdc', '_TZE200_bh3n6gk8',
    '_TZE200_ttcovulf', '_TZE200_gjldowol', '_TZE200_s6hzw8g2',
    '_TZE200_jxyhl4eq', '_TZE200_qxyh4r7g', '_TZE200_na5qlzow',
    '_TZD200_gfng0whq',
))


def live_board(device):
    model = device.get('model_id')
    manufacturer = device.get('manufacturer')
    if model in ('ZG-204ZL', 'ZG-204ZL-z', 'HS204ZL'):
        return 'ZG-204ZL'
    if model in ('ZG-204Z', 'ZG-204Z-z'):
        return 'ZG-204Z'
    if model == 'TS0601' and manufacturer in LUX_TUYA_FINGERPRINTS:
        return 'ZG-204ZL'
    return None


def resolve_inventory(bridge_devices, candidates):
    matches = [d for d in bridge_devices if isinstance(d, dict)
               and isinstance(d.get('ieee_address'), str)
               and d['ieee_address'].lower().removeprefix('0x') in candidates]
    if len(matches) != 1:
        raise ValueError('Live inventory did not uniquely identify the factory IEEE')
    device = matches[0]
    board = live_board(device)
    if (board is None or device.get('type') != 'EndDevice'
            or device.get('interview_state') != 'SUCCESSFUL'
            or not device.get('friendly_name')):
        raise ValueError('Live device fingerprint or completed interview is not supported')
    return {pir.normalize_ieee(device['ieee_address']): {
        'name': device['friendly_name'], 'board': board}}


def discover_inventory(config, receipt):
    from zg204zl_z2m_refresh import Bridge
    candidates = receipt.get('identityCandidates', [])
    if receipt.get('targetIeee'):
        candidates = [receipt['targetIeee']]
    with Bridge(config) as bridge:
        bridge.start()
        return resolve_inventory(bridge.inventory, candidates)


def choose_board(header, receipt, inventory, *, stock_board=None):
    validate_source(header)
    identity, version, size = header_fields(header)
    target = receipt.get('targetIeee')
    candidates = receipt.get('identityCandidates', [])
    if target is not None:
        candidates = [target]
    matches = [(key, inventory[key]) for key in candidates if key in inventory]
    if len(matches) > 1:
        raise ValueError('Factory identity is ambiguous in inventory; supply exact --ieee')
    entry = matches[0][1] if matches else None
    detected = next((name for name, value in BOARDS.items() if value == identity), None)
    if detected:
        if entry and entry['board'] != detected:
            raise ValueError('Native image type conflicts with exact factory inventory board; inspect before writing')
        if stock_board and stock_board != detected:
            raise ValueError('Explicit board conflicts with installed native image type')
        return detected, entry
    # The stock image identity is shared by hardware variants; its size is
    # corroborating evidence, NOT proof of the presence of the lux sensor.
    board = entry['board'] if entry else stock_board
    if not board or (entry is None and target is None):
        raise ValueError('Shared stock header: use a verified private inventory or --stock-board plus --ieee')
    if stock_board and stock_board != board:
        raise ValueError('Explicit stock board conflicts with factory inventory')
    # The exact inventory/explicit physical confirmation establishes board
    # identity. Do not reapply legacy per-revision stock validators here.
    # Common preflight separately checks both alternate boot slots and the
    # stable JEDEC/IEEE evidence before this callback can authorize a write.
    return board, entry


def load_profiles(directory):
    lux = common.firmware_profiles()[VERSION]
    lux = lux._replace(cache=directory / lux.filename)
    pir_profile = pir.read_pin(directory / 'zg204z_pin.json')[VERSION]
    for board, fw in [('ZG-204ZL', lux), ('ZG-204Z', pir_profile)]:
        raw = common.load_firmware(fw, fw.cache)
        identity, version, size = header_fields(raw[:32])
        if (identity, version, size) != (BOARDS[board], FILE_VERSION, len(raw)):
            raise ValueError('Verified image pin has an incorrect board/version/length: ' + board)
    return {'ZG-204ZL': lux, 'ZG-204Z': pir_profile}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('port', nargs='?', default='COM3')
    parser.add_argument('--seconds', type=int, default=300)
    parser.add_argument('--ieee', help='optional exact expected device; mismatch stops before write')
    parser.add_argument('--inventory', type=Path, help='private mapping from IEEE to board/name')
    parser.add_argument('--mqtt-config', type=Path, help='private MQTT/site profile for automatic inventory discovery')
    parser.add_argument('--stock-board', choices=BOARDS, help='explicitly verified physical stock board, requires IEEE if no inventory match')
    parser.add_argument('--verify-only', action='store_true', help='reconcile prior attempted write; never program')
    args = parser.parse_args()
    if not re.fullmatch(r'COM\d+',args.port,re.I) or not 1 <= args.seconds <= 900:
        parser.error('Use COM port and seconds 1..900')
    root = Path(__file__).resolve().parent
    try:
        # Validate both kit pins before accessing the port.
        profiles = load_profiles(root)
        inventory = read_inventory(args.inventory or (root/'devices.json' if (root/'devices.json').exists() else None))
        target = pir.normalize_ieee(args.ieee) if args.ieee else None
        mqtt_path = args.mqtt_config or os.environ.get('ZG204_MQTT_CONFIG') or os.environ.get('BSEED_SITE')
        if not mqtt_path and (root / 'mqtt-site.json').is_file():
            mqtt_path = root / 'mqtt-site.json'
        def identity_probe(port, reader, output, receipt, report):
            recorded = receipt.get('targetIeee')
            if target is not None and recorded is not None and target != recorded:
                raise RuntimeError('Requested IEEE differs from recorded write')
            return pir.probe_identity(port, reader, output, receipt, report,
                                      expected_ieee=target, allow_unresolved=True)
        if args.verify_only:
            if args.stock_board:
                parser.error('--verify-only uses the recorded board')
            common.verify_only(args.port.upper(),target_device=tuple(BOARDS),
                               profiles=profiles,identity_probe=identity_probe)
            return 0
        def select(header, receipt):
            candidates = [receipt['targetIeee']] if receipt.get('targetIeee') else receipt.get('identityCandidates', [])
            matched = any(key in inventory for key in candidates)
            if not matched and mqtt_path and not args.stock_board:
                print('Unknown factory IEEE: resolving exact live Zigbee2MQTT fingerprint...', flush=True)
                inventory.update(discover_inventory(Path(mqtt_path), receipt))
            board, entry = choose_board(header, receipt, inventory, stock_board=args.stock_board)
            if entry:
                print(f'Inventory device: {entry["name"]} ({board})', flush=True)
            elif target is None:
                print(f'Native board detected: {board}; factory identity bytes will be preserved.', flush=True)
            fw = profiles[board]
            return board, VERSION, fw, fw.cache
        common.run(args.port.upper(), args.seconds, skip_backup=True,
                   target_device='ZG-204 automatic', header_validator=validate_source,
                   identity_probe=identity_probe, select_firmware=select, verify_if_current=True)
        return 0
    except Exception as error:
        print('ERROR: '+str(error),file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
