"""Dedicated ZG-204Z PIR-only v0159 wired bench launcher.

Use only the hosted-build-verified kit. No full backup. Detect flash capacity,
match the factory IEEE, write only application sectors, verify 128 KiB and identity.
"""
import argparse
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import sys

import flash_zg204zl as common

VERSION = 'v0159'
DEVICE = 'ZG-204Z'
IMAGE = 'ZG204Z_v0159.bin'
NATIVE_TYPE = (0x1141, 0x0240)
NATIVE_VERSION = 0x01593001
STOCK_TYPE = (0x1286, 0x0203)
STOCK_VERSION = 0x20013001
STOCK_SIZE = 0x20084  # observed HOBEIAN PIR-only revision, not arbitrary overrun


def require_pir_header(header):
    if len(header) != 32 or header[6:12] != b'\x5d\x02KNLT':
        raise ValueError('Unrecognized TLSR8258 application header')
    ident = (int.from_bytes(header[18:20],'little'),int.from_bytes(header[20:22],'little'))
    version = int.from_bytes(header[2:6],'little')
    size = int.from_bytes(header[24:28],'little')
    if ident == STOCK_TYPE and (version, size) == (STOCK_VERSION, STOCK_SIZE):
        return
    if ident == NATIVE_TYPE and version == NATIVE_VERSION and 4096 <= size <= 0x20000-256:
        return
    raise ValueError(f'Unsupported ZG-204Z source: {ident}, {version:#010x}, {size} bytes')


# Telink SDK drv_hw.c selects the MAC and calibration region using JEDEC
# capacity at cold boot, independently of the OTA image type's chip ID.
MAC_LOCATIONS = {0x13: (0x80000, 0x76000), 0x14: (0x100000, 0xff000)}


def flash_geometry(first, second):
    if (len(first) != 3 or first != second or first[0] in (0, 0xff)
            or first[1] in (0, 0xff) or first[2] not in MAC_LOCATIONS):
        raise ValueError('Unstable or unsupported JEDEC flash ID; no write allowed')
    return MAC_LOCATIONS[first[2]]


def normalize_ieee(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:0x)?[0-9a-fA-F]{16}', value):
        raise ValueError('Provide the exact 64-bit Zigbee IEEE from the device inventory')
    raw = bytes.fromhex(value.removeprefix('0x'))
    if raw in (b'\xff' * 8, b'\0' * 8):
        raise ValueError('Invalid IEEE')
    return raw.hex()


def match_factory_ieee(raw, ieee):
    target = bytes.fromhex(normalize_ieee(ieee))
    if len(raw) != 8 or raw in (b'\xff' * 8, b'\0' * 8):
        raise ValueError('Factory IEEE region is blank or incomplete')
    # Telink/Tuya factory layout: six-byte MAC in little endian, followed
    # by the two-byte Zigbee suffix in little endian. Also admit conventional
    # little-endian EUI-64 only when it matches the exact expected device.
    if raw[:6][::-1] + raw[6:][::-1] == target:
        return 'telink-mac6-suffix2-le'
    if raw[::-1] == target:
        return 'eui64-le'
    raise ValueError('Factory IEEE does not match the requested device')


def read_jedec(reader_module, connection):
    m = reader_module
    def write(address, value):
        if not m.rd_sws_wr_addr_usbcom(connection, address, bytes(value)):
            raise RuntimeError('SWire JEDEC command echo failed')
    # SPI READ JEDEC ID (0x9f); no flash write/erase/unlock commands.
    try:
        write(0xb3, [0x80])
        write(0x0d, [0])
        write(0x0c, [0x9f, 0])
        write(0x0d, [0x0a])
        raw = m.sws_read_data(connection, 0x0c, 3)
        if raw is None or len(raw) != 3:
            raise RuntimeError('Incomplete JEDEC response')
        return bytes(raw)
    finally:
        try:
            write(0x0d, [1])
        finally:
            write(0xb3, [0])


def probe_identity(port, reader, output, receipt, report, *, expected_ieee=None, allow_unresolved=False):
    value = expected_ieee or receipt.get('targetIeee')
    target = normalize_ieee(value) if value is not None else None
    if target is None and not allow_unresolved:
        raise ValueError('Exact expected IEEE is required')
    checks = receipt.get('haltChecks', [])
    if not checks or checks[-1].get('cpuControls') != [5, 5]:
        raise RuntimeError('No confirmed stopped CPU')
    divider = checks[-1]['divider']
    # Use the same hash-pinned reader and timing as application readback.
    pinned = Path(common.swire.ensure_reader(reader=reader, out=report)['reader'])
    if pinned.resolve() != Path(reader).resolve():
        raise RuntimeError('Reader path changed')
    spec = importlib.util.spec_from_file_location('zg204z_pinned_reader', pinned)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    common.confirm_stopped(port, divider)
    with common.swire.open_port(port, timeout=0.1, baud=921600) as connection:
        if not module.set_sws_speed(connection, common.programmer_clock(divider) * 1000000):
            raise RuntimeError('Pinned reader timing mismatch')
        def check_halt():
            if (module.sws_read_data(connection, 0xb2, 1) != [divider]
                    or [module.sws_read_data(connection, 0x602, 1) for _ in range(2)] != [[5], [5]]):
                raise RuntimeError('CPU not stopped at qualified divider')
        check_halt()
        first, second = read_jedec(module, connection), read_jedec(module, connection)
        capacity, address = flash_geometry(first, second)
        def read_mac():
            result = io.BytesIO()
            if not module.FlashReadBlock(connection, result, address, 8):
                raise RuntimeError('Factory IEEE read failed')
            return result.getvalue()
        raw, repeated = read_mac(), read_mac()
        check_halt()
        if raw != repeated:
            raise RuntimeError('Factory IEEE read is unstable')
        if len(raw) != 8 or raw in (b'\xff' * 8, b'\x00' * 8):
            raise ValueError('Factory IEEE region is blank or incomplete')
        encoding = match_factory_ieee(raw, target) if target is not None else 'unresolved'
    candidates = sorted({(raw[:6][::-1] + raw[6:][::-1]).hex(), raw[::-1].hex()})
    output.write_bytes(raw)
    label = 'Exact factory IEEE verified' if target is not None else 'Stable factory identity bytes read'
    report(f'{label} at 0x{address:05X}, JEDEC {first.hex().upper()}, {capacity//1024} KiB flash.')
    return {'identitySha256': hashlib.sha256(raw).hexdigest(),
            'identityAddress': address, 'flashCapacity': capacity,
            'flashJedec': first.hex(), 'identityEncoding': encoding, 'targetIeee': target,
            'identityCandidates': candidates}


def read_pin(path):
    pin = json.loads(path.read_text(encoding='utf8'))
    manifest = pin['manifest']
    expected = (DEVICE, 'ZG-204Z-z', '0x1141', '0x0240', '0x01593001',
                False, True, 'HARDWARE_UNQUALIFIED')
    if tuple(manifest.get(k) for k in ('board','model','manufacturer_code','image_type',
                                        'file_version','illuminance','benchOnly','deployment')) != expected:
        raise ValueError('Wrong PIR-only hosted manifest')
    if pin.get('hostedBuildVerified') is not True:
        raise ValueError('Hosted build verification evidence is missing')
    if not re.fullmatch(r'[0-9a-f]{40}',manifest.get('sourceCommit','')):
        raise ValueError('Missing source commit')
    native = manifest['native']
    if (native['file'] != IMAGE or type(native['bytes']) is not int
            or not 4096 <= native['bytes'] <= 0x20000-256
            or not re.fullmatch(r'[0-9a-f]{64}',native['sha256'])):
        raise ValueError('Invalid native image pin')
    return {VERSION: common.Firmware(IMAGE,native['sha256'],native['bytes'],
                                    path.parent / IMAGE)}


def verify_image(path, firmware):
    # The pinned native header must agree with the selected board. A wrong
    # manifest or an OTA container cannot authorize a SWire write.
    raw = common.load_firmware(firmware,path)
    if (raw[6:12], int.from_bytes(raw[18:20],'little'), int.from_bytes(raw[20:22],'little'),
            int.from_bytes(raw[2:6],'little'), int.from_bytes(raw[24:28],'little')) != (
            b'\x5d\x02KNLT', *NATIVE_TYPE, NATIVE_VERSION, len(raw)):
        raise ValueError('Native image header does not match the ZG-204Z profile')
    return raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('port', nargs='?', default='COM3')
    parser.add_argument('--pin', type=Path, default=Path(__file__).with_name('zg204z_pin.json'))
    parser.add_argument('--image', type=Path)
    parser.add_argument('--seconds', type=int, default=300)
    parser.add_argument('--verify-only', action='store_true')
    parser.add_argument('--ieee', help='exact Zigbee IEEE of the physically attached sensor (required for write)')
    parser.add_argument('--confirm-pir-only-board', action='store_true',
                        help='physically verified ZG-204ZL-3.0 without lux sensor, correct 3.3 V SWire wiring')
    args = parser.parse_args()
    if not re.fullmatch(r'COM\d+',args.port,re.I) or not 1 <= args.seconds <= 900:
        parser.error('Use COM port and seconds 1..900')
    try:
        profiles = read_pin(args.pin)
        if args.verify_only:
            if args.image is not None:
                parser.error('--verify-only uses the saved image')
            common.verify_only(args.port.upper(),target_device=DEVICE,profiles=profiles,
                               identity_probe=probe_identity)
            return 0
        if not args.confirm_pir_only_board:
            parser.error('Physically verify the PIR-only PCB and wiring before selecting --confirm-pir-only-board')
        if not args.ieee:
            parser.error('--ieee is required for a write; use the device IEEE from Zigbee2MQTT')
        target = normalize_ieee(args.ieee)
        def identity_probe(port, reader, output, receipt, report):
            return probe_identity(port, reader, output, receipt, report, expected_ieee=target)
        image = args.image or args.pin.parent / IMAGE
        verify_image(image,profiles[VERSION])
        common.run(args.port.upper(),args.seconds,VERSION,image,skip_backup=True,
                   target_device=DEVICE,profiles=profiles,header_validator=require_pir_header,
                   app_only_versions=(VERSION,),identity_probe=identity_probe)
        return 0
    except Exception as error:
        print('ERROR: '+str(error),file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
