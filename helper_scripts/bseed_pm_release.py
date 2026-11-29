"""One PM candidate definition and native-image verifier; no live operations."""
import argparse
import binascii
import datetime
import struct

from bseed_ota_identity import IdentityError, parse_ota_header, require_embedded_string

# Join blink + LED dimming set (2026-11-19). The sealed r23/cli26
# (0x12053025) bytes are never relabelled with this changed firmware.
CLIENT = {'role': 'EndDevice', 'build': '1.2.5-bseedcli27',
          'version': 0x12053026, 'type': 65024, 'artifact': 'forward.ota',
          'date': '20261119'}
ROUTER = {'role': 'Router', 'build': '1.2.5-bseedr24',
          'version': 0x12053026, 'type': 43556, 'artifact': 'forward.ota',
          'date': '20261119'}
CANDIDATES = {'client': CLIENT, 'router': ROUTER}
RELEASE_DATE = '20261003'  # Immutable input for this candidate set, not wall-clock build time.
PM_OTA_MAX_BYTES = 0x34000  # Telink V3.7.2.0, 512 KiB layout, no bootloader.


def require_pm_ota_size(size):
    if size > PM_OTA_MAX_BYTES:
        raise IdentityError(
            f'PM OTA container is {size} bytes, exceeding the installed SDK limit '
            f'of {PM_OTA_MAX_BYTES} bytes')


def validate_candidate_set():
    if datetime.datetime.strptime(RELEASE_DATE, '%Y%m%d').strftime('%Y%m%d') != RELEASE_DATE:
        raise IdentityError('release date must be YYYYMMDD')
    for item in CANDIDATES.values():
        if not item['build'].isascii() or not 1 <= len(item['build']) <= 16:
            raise IdentityError('candidate Basic build ID must fit 16 ASCII bytes')
    # Both shared-source PM roles use one new native file version under
    # distinct image types, as the established PM release policy requires.
    # Never relabel sealed r12 or cli15 bytes with changed firmware.
    if CLIENT['version'] != ROUTER['version']:
        raise IdentityError('new PM Router/Client roles must share one version')
    if CLIENT['type'] != 65024 or ROUTER['type'] != 43556:
        raise IdentityError('unexpected PM role image type')


def extract_native_image(data, header):
    if header['header_length'] != 56:
        raise IdentityError('native verifier: unsupported OTA header format')
    if len(data) < 94:
        raise IdentityError('native verifier: truncated firmware')
    tag, size = struct.unpack_from('<HI', data, 56)
    firmware = data[62:]
    if tag != 0 or size != len(firmware):
        raise IdentityError('native verifier: bad firmware subelement')
    return firmware


def verify_native_image(data, expected, transport_type=None):
    """Check the downloaded bytes, not just manifest claims or OTA headers."""
    validate_candidate_set()
    proof = verify_telink_image(data, expected, transport_type)
    require_embedded_string(extract_native_image(data, parse_ota_header(data)), expected['build'])
    return proof


def verify_telink_image(data, expected, transport_type=None):
    """Check a Telink container and its length-prefixed Basic build ID."""
    require_pm_ota_size(len(data))
    if not expected['build'].isascii() or not 1 <= len(expected['build']) <= 16:
        raise IdentityError('native verifier: expected Basic build ID exceeds 16 ASCII bytes')
    header = parse_ota_header(data)
    if (struct.unpack_from('<H', data, 4)[0], struct.unpack_from('<H', data, 8)[0],
            struct.unpack_from('<H', data, 18)[0]) != (0x100, 0, 2):
        raise IdentityError('native verifier: unsupported OTA header format')
    image_type = expected['type'] if transport_type is None else transport_type
    if (header['header_length'], header['manufacturer_code'], header['image_type'],
            header['file_version']) != (56, 4417, image_type, expected['version']):
        raise IdentityError('native verifier: wrong transport identity')
    fw = extract_native_image(data, header)
    if fw[6:12] != b'\x5d\x02KNLT':
        raise IdentityError('native verifier: bad startup/CRC marker')
    if struct.unpack_from('<I', fw, 2)[0] != expected['version']:
        raise IdentityError('native verifier: embedded version differs from OTA version')
    if struct.unpack_from('<I', fw, 24)[0] != len(fw):
        raise IdentityError('native verifier: firmware length mismatch')
    if struct.unpack_from('<I', fw, len(fw)-4)[0] != (binascii.crc32(fw[:-4]) ^ 0xffffffff):
        raise IdentityError('native verifier: CRC mismatch')
    build = expected['build'].encode('ascii')
    if bytes([len(build)]) + build not in fw:
        raise IdentityError('native verifier: missing length-prefixed Basic build ID')
    return {'nativeIntegrityVerified': True, 'basicBuildIdVerified': True,
            'hardwareAcceptance': False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode', choices=['vars'])
    p.add_argument('--role', choices=CANDIDATES, required=True)
    a = p.parse_args()
    validate_candidate_set()
    item = CANDIDATES[a.role]
    # Four values consumed as an array by bash, never evaluated as shell code.
    print(item['build'])
    print(hex(item['version']))
    print(item['version'])
    print(item.get('date', RELEASE_DATE))


if __name__ == '__main__':
    main()
