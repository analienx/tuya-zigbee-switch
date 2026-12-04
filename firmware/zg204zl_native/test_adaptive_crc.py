"""Compare the compact CRC to the actual SDK implementation on hosted CI."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from adaptive_crc import UTILITY, source


class AdaptiveCRC(unittest.TestCase):
    def test_pinned_crc_matches_nv_and_ota_inputs(self):
        sdk = Path(os.environ['ZG204ZL_SOURCE']) / 'tools/SDK_z.zip'
        with ZipFile(sdk) as archive:
            original = archive.read(UTILITY)
        harness = r'''
#include <assert.h>
#include <stddef.h>
#include <stdint.h>

#define xcrc32 reference_crc32
#define crc32_table reference_crc32_table
#include "original.c"
#undef crc32_table
#undef xcrc32
#include "compact.c"

static unsigned char image[130816];

int main(void) {
    const unsigned char known[] = "123456789";
    const int lengths[] = {0, 1, 2, 4, 12, 16, 31, 32, 63, 64, 127, 128,
                           255, 256, 257, 4096, 65537, sizeof(image)};
    const unsigned int seeds[] = {0, 0xffffffffU, 0x12345678U};
    uint32_t random = 1;

    assert(xcrc32(known, 9, 0xffffffffU) == 0x340bc6d9U);
    assert(xcrc32(NULL, 0, 0x12345678U) == 0x12345678U);
    for (size_t i = 0; i < sizeof(image); i++) {
        random = random * 1664525U + 1013904223U;
        image[i] = (unsigned char)(random >> 24);
    }
    for (size_t i = 0; i < sizeof(seeds) / sizeof(*seeds); i++) {
        for (size_t j = 0; j < sizeof(lengths) / sizeof(*lengths); j++) {
            int length = lengths[j];
            const unsigned char *data = image + (length < (int)sizeof(image));
            unsigned int expected = reference_crc32(data, length, seeds[i]);
            unsigned int streamed = seeds[i];
            assert(xcrc32(data, length, seeds[i]) == expected);
            for (int offset = 0; offset < length; offset += 256) {
                int chunk = length - offset;
                if (chunk > 256)
                    chunk = 256;
                streamed = xcrc32(data + offset, chunk, streamed);
            }
            assert(streamed == expected);
        }
    }
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'utility.h').write_text('''
unsigned int xcrc32(const unsigned char *buf, int len, unsigned int init);
''')
            (root / 'original.c').write_bytes(original)
            (root / 'compact.c').write_bytes(source(original))
            (root / 'test_crc.c').write_text(harness)
            executable = root / 'test_crc'
            subprocess.run(['cc', '-std=c99', '-Os', '-Wall', '-Wextra', '-Werror',
                            str(root / 'test_crc.c'), '-o', str(executable)], check=True)
            subprocess.run([executable], check=True)
