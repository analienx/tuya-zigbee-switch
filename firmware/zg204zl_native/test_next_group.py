"""Exercise the v0160 controller and parent-confirm path on actual native C."""
import ctypes as C
import shutil
import struct
import subprocess
import tempfile
import unittest
from itertools import product
from pathlib import Path

from adaptive_overlay import native_sources
from native_release_overlay import apply
from next_candidate_overlay import native_updates
from parent_overlay import parent_tx_source
from host.model import schedule_admits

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
        native = base / 'native'
        tx = native / 'nc_tx.c'
        tx.write_text(parent_tx_source(tx.read_text()))
        for name, body in native_updates(lambda name: (native / name).read_text(), host=True).items():
            (native / name).write_text(body)
        with (base / 'host/nc_port_host.c').open('a') as stub:
            stub.write("""
void zg_parent_tx_failure(uint8_t status) { (void)status; }
void host_set_minute(int minute) {
    nc.clock.valid = minute >= 0;
    nc.clock.utc = minute >= 0 ? (uint32_t)minute * 60 : 0;
    nc.clock.valid_until = nc.clock.refresh = nc_port_now() + 60000;
    nc.clock.at = nc_port_now();
}
""")
        lib = base / 'group.so'
        subprocess.run(['cc', '-shared', '-fPIC', '-std=c99', '-Os', '-Wall',
                        '-Wextra', '-Werror', '-fsanitize=undefined',
                        '-fno-sanitize-recover=all', '-DNC_HOST',
                        '-I', str(base / 'native'),
                        str(base / 'native/nc_all.c'), '-o', str(lib)], check=True)
        cls.fw = C.CDLL(str(lib))
        cls.fw.nc_configure.argtypes = [C.c_void_p, C.c_uint]
        cls.fw.nc_configure.restype = C.c_uint8

    def configure(self, version, flags, start=960, end=1435):
        raw = struct.pack('<4B4H', version, flags, 127, 0, start, end, 10, 30)
        return self.fw.nc_configure(raw, len(raw))

    def setUp(self):
        self.fw.host_reset()
        self.assertEqual(self.configure(2, 4), 0)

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

    def test_schedule_matches_independent_model(self):
        for flags, qualified, mode, minute, dark, window in product(
                range(4), (False, True), (False, True), (None, 959, 960, 1434, 1435),
                (False, True), ((960, 1435), (1435, 960))):
            with self.subTest(flags=flags, mode=mode, qualified=qualified, minute=minute,
                              dark=dark, window=window):
                self.fw.host_reset()
                self.fw.host_bind(0, 30, 0, 1, 1)
                self.assertEqual(self.configure(3, flags | 4 | (mode << 3) | (qualified << 4), *window), 0)
                self.fw.host_set_minute(-1 if minute is None else minute)
                self.fw.host_dark(dark)
                self.fw.nc_motion()
                self.fw.nc_service()
                expected = schedule_admits(time_enabled=bool(flags & 1), lux_enabled=bool(flags & 2),
                                           join_any=mode, qualified=qualified, minute=minute,
                                           dark=dark, start=window[0], end=window[1])
                self.assertEqual(bool(self.fw.host_count()), expected)

    def test_time_branch_skips_unavailable_light_and_still_turns_off(self):
        self.fw.host_bind(0, 30, 0, 1, 1)
        self.assertEqual(self.configure(3, 15), 0)
        self.fw.host_lux_target(65535)
        self.fw.host_set_minute(960)
        self.fw.nc_motion()
        self.fw.nc_service()
        self.assertEqual((self.fw.host_count(), self.fw.host_lux_reads()), (1, 0))
        self.fw.host_ack(0, 0)
        self.fw.host_set_minute(1435)
        self.fw.nc_absence()
        self.fw.nc_service()
        self.assertEqual(self.frame(1)[1][-1], 0)

    def test_old_records_still_use_all_and_v3_roundtrips(self):
        self.assertNotEqual(self.configure(2, 15), 0)
        self.assertNotEqual(self.configure(3, 32), 0)
        self.assertEqual(self.configure(2, 7), 0)
        self.fw.host_set_minute(960)
        self.fw.host_dark(0)
        self.fw.host_bind(0, 30, 0, 1, 1)
        self.fw.nc_motion()
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 0)
        self.assertEqual(self.configure(3, 31), 0)
        self.fw.nc_init()
        record = C.create_string_buffer(12)
        self.fw.host_config(record)
        self.assertEqual(record.raw[:2], bytes([3, 31]))
        self.assertNotEqual(self.configure(2, 7), 0)


if __name__ == '__main__':
    unittest.main()
