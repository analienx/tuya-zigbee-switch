"""Dedicated ZG-204Z PIR-only v0159 wired bench launcher.

Use only the hosted-build-verified kit. No full backup. Check 104 bytes of
layout/identity; write only application sectors; read back the 128 KiB once.
"""
import argparse
import hashlib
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
            common.verify_only(args.port.upper(),target_device=DEVICE,profiles=profiles)
            return 0
        if not args.confirm_pir_only_board:
            parser.error('Physically verify the PIR-only PCB and wiring before selecting --confirm-pir-only-board')
        image = args.image or args.pin.parent / IMAGE
        verify_image(image,profiles[VERSION])
        common.run(args.port.upper(),args.seconds,VERSION,image,skip_backup=True,
                   target_device=DEVICE,profiles=profiles,header_validator=require_pir_header,
                   app_only_versions=(VERSION,))
        return 0
    except Exception as error:
        print('ERROR: '+str(error),file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
