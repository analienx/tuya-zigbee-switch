"""Exercise the staged group delta on actual adaptive/release native C.

This uses the existing host toolchain on GitHub Actions only. Hardware and the
full next-candidate TC32 build remain separately qualified.
"""
import ctypes as C
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from adaptive_overlay import native_sources
from native_release_overlay import apply
from next_group_overlay import group_onoff_source

ROOT = Path(__file__).resolve().parent


class NextGroup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        base = Path(tmp.name)
        shutil.copytree(ROOT / 'native', base / 'native')
        shutil.copytree(ROOT / 'host', base / 'host')
        for path, content in native_sources(base / 'native').items():
            path.write_text(content)
        apply(base / 'native')
        tx = base / 'native/nc_tx.c'
        tx.write_text(group_onoff_source(tx.read_text()))
        lib = base / 'group.so'
        subprocess.run(['cc', '-shared', '-fPIC', '-std=c99', '-Os', '-Wall',
                        '-Wextra', '-Werror', '-fsanitize=undefined',
                        '-fno-sanitize-recover=all', '-DNC_HOST',
                        '-I', str(base / 'native'),
                        str(base / 'native/nc_all.c'), '-o', str(lib)], check=True)
        cls.fw = C.CDLL(str(lib))
        cls.fw.nc_configure.argtypes = [C.c_void_p, C.c_uint]
        cls.fw.nc_configure.restype = C.c_uint8

    def setUp(self):
        self.fw.host_reset()
        raw = struct.pack('<4B4H', 2, 4, 127, 0, 960, 1435, 10, 30)
        self.assertEqual(self.fw.nc_configure(raw, len(raw)), 0)

    def frame(self, i):
        out = C.create_string_buffer(32)
        length = self.fw.host_frame(i, out)
        return self.fw.host_cluster(i), out.raw[:length]

    def test_group_only_explicit_on_off_and_no_healthy_repeat(self):
        self.fw.host_bind(0, 30, 0, 1, 1)
        self.fw.host_bind(1, 30, 0, 2, 1)
        self.fw.host_bind(2, 31, 0, 2, 1)
        self.fw.nc_motion()
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 1)
        self.assertEqual(self.frame(0), (6, bytes.fromhex('010001')))
        self.assertEqual(self.fw.host_destination(0), 30)
        self.assertEqual(self.fw.host_ack_option(0), 0)
        self.fw.host_ack(0, 0)
        self.fw.host_advance(3000)
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 1)
        self.fw.nc_absence()
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)
        self.assertEqual(self.frame(1), (6, bytes.fromhex('010100')))
        self.assertEqual(self.fw.host_destination(1), 30)
        self.assertEqual(self.fw.host_fast_polls(), 0)
        self.fw.host_ack(1, 0)
        self.fw.host_advance(3000)
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)

    def test_mixed_group_and_unicast_no_level_frames(self):
        self.fw.host_bind(0, 30, 0, 3, 1)
        self.fw.host_bind(1, 123, 11, 3, 0)
        self.fw.nc_motion()
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)
        self.assertEqual({self.fw.host_destination(i) for i in range(2)}, {30, 123})
        for i in range(2):
            self.assertEqual(self.frame(i)[0], 6)
            self.assertEqual(self.frame(i)[1][2], 1)
            self.fw.host_ack(i, 0)
        self.fw.nc_absence()
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 4)
        for i in range(2, 4):
            self.assertEqual(self.frame(i)[0], 6)
            self.assertEqual(self.frame(i)[1][2], 0)


if __name__ == '__main__':
    unittest.main()
