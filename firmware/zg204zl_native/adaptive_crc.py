"""Compact the pinned Telink CRC32 implementation for the v0157 candidate."""
import argparse
import hashlib
import json
from pathlib import Path

from startup_diagnostic import replace_once


UTILITY = 'proj/common/utility.c'
UTILITY_SHA256 = 'c45d9382631cdfb2006708e0f4f45dcc4034adf9043e4b4bacffa00864239aa6'


def source(raw):
    if hashlib.sha256(raw).hexdigest() != UTILITY_SHA256:
        raise ValueError(f'{UTILITY}: SDK hash mismatch')
    text = raw.decode().replace('\r\n', '\n')
    start = text.index('static const unsigned int crc32_table[] = {')
    end = text.index('\n};', start) + len('\n};')
    # Reflected IEEE CRC-32: each entry advances its index by four bits.
    text = replace_once(text, text[start:end], '''static const unsigned int crc32_table[] = {
    0x00000000U, 0x1db71064U, 0x3b6e20c8U, 0x26d930acU,
    0x76dc4190U, 0x6b6b51f4U, 0x4db26158U, 0x5005713cU,
    0xedb88320U, 0xf00f9344U, 0xd6d6a3e8U, 0xcb61b38cU,
    0x9b64c2b0U, 0x86d3d2d4U, 0xa00ae278U, 0xbdbdf21cU,
};''')
    return replace_once(text,
        '        crc = (crc >> 8) ^ crc32_table[(crc ^ *buf) & 0xff];\n'
        '        buf++;',
        '        crc ^= *buf++;\n'
        '        crc = (crc >> 4) ^ crc32_table[crc & 0x0f];\n'
        '        crc = (crc >> 4) ^ crc32_table[crc & 0x0f];').encode()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    args = parser.parse_args()
    version = args.source / 'src/version_cfg.h'
    if not any(line.split()[:3] == ['#define', 'APP_BUILD', '0x57']
               for line in version.read_text().splitlines()):
        raise SystemExit('Apply the v0157 candidate overlay first')
    path = args.source / 'SDK_z' / UTILITY
    output = source(path.read_bytes())
    path.write_bytes(output)
    print(json.dumps({UTILITY: hashlib.sha256(output).hexdigest()}, indent=2))
