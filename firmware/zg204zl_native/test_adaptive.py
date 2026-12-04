"""Hosted tests for candidate overlays, using actual candidate C and SDK-boundary stubs."""
import ctypes as C
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from adaptive_overlay import native_sources, repair_onoff, sources
import apply_native
import startup_diagnostic

ROOT = Path(__file__).resolve().parent


class Adaptive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        base = Path(tmp.name)
        shutil.copytree(ROOT / 'native', base / 'native')
        shutil.copytree(ROOT / 'host', base / 'host')
        for path, content in native_sources(base / 'native').items():
            path.write_text(content)
        if profile := os.environ.get('ZG204ZL_FOOTPRINT_PROFILE'):
            from footprint_experiment import apply
            apply(base / 'native', profile)
        harness = base / 'native' / 'adaptive_test.c'
        harness.write_text('#include "nc_all.c"\n'
                           'unsigned stage(void) { return nc.config_diag[2]; }\n'
                           'unsigned uncertain(void) { return nc.cfg_uncertain; }\n'
                           'unsigned voltage(void) { return nc_le16(nc.config_diag+5); }\n'
                           'unsigned state_bytes(void) { return (unsigned)sizeof(nc_state_t); }\n')
        lib = base / 'adaptive.so'
        subprocess.run(['cc', '-shared', '-fPIC', '-std=c99', '-Os', '-Wall',
                        '-Wextra', '-Werror', '-fsanitize=undefined',
                        '-fno-sanitize-recover=all', '-DNC_HOST', '-I', str(base / 'native'),
                        str(harness), '-o', str(lib)], check=True)
        cls.fw = C.CDLL(str(lib))
        cls.fw.nc_configure.argtypes = [C.c_void_p, C.c_uint]
        cls.fw.nc_configure.restype = C.c_uint8
        cls.fw.nc_config_window.argtypes = [C.c_uint32]
        cls.fw.nc_config_request.argtypes = [C.c_uint16, C.c_uint16, C.c_int, C.c_int, C.c_void_p, C.c_uint]
        cls.fw.nc_master_request.argtypes = [C.c_void_p, C.c_uint]
        cls.fw.host_legacy.argtypes = [C.c_void_p]
        cls.fw.host_stale_time.argtypes = [C.c_uint32]

    def setUp(self):
        self.fw.host_reset()

    def config(self, level=127, flags=0, version=1, profile=0, fade_out=28):
        raw = struct.pack('<4B4H', version, flags, level, profile, 1020, 300, 25, fade_out)
        return self.fw.nc_configure(raw, len(raw))

    def frame(self, i):
        out = C.create_string_buffer(32)
        length = self.fw.host_frame(i, out)
        return self.fw.host_cluster(i), out.raw[:length]

    def test_state_ram_well_within_budget(self):
        self.assertLessEqual(self.fw.state_bytes() + 16, 464)

    def test_stages_and_duplicate(self):
        self.assertEqual(self.config(level=255), 0x87)
        self.assertEqual(self.fw.stage(), 1)
        self.fw.host_lux_target(65535)
        self.assertEqual(self.config(flags=2), 0x87)
        self.assertEqual(self.fw.stage(), 2)
        self.fw.host_battery(2199)
        self.assertEqual(self.config(), 1)
        self.assertEqual(self.fw.stage(), 3)
        self.assertEqual(self.fw.voltage(), 2199)
        self.fw.host_battery(3000)
        self.assertEqual(self.config(), 0)
        self.assertEqual(self.fw.stage(), 7)
        self.assertEqual(self.config(), 0)
        self.assertEqual(self.fw.stage(), 8)
        self.assertEqual(self.fw.host_writes(), 1)

    def test_uncertain_commit_reconciles_without_rewriting(self):
        self.assertEqual(self.config(100), 0)
        self.fw.host_read_fail(1)
        self.assertEqual(self.config(127), 0xc0)
        self.assertEqual(self.fw.stage(), 5)
        self.assertEqual(self.fw.uncertain(), 1)
        self.assertEqual(self.config(127), 0xc0)
        self.assertEqual(self.fw.stage(), 9)
        self.assertEqual(self.fw.host_writes(), 2)
        self.fw.host_read_fail(0)
        self.assertEqual(self.fw.nc_cfg_reconcile(), 1)
        self.assertEqual(self.fw.uncertain(), 0)
        actual = C.create_string_buffer(12)
        self.fw.host_config(actual)
        self.assertEqual(actual.raw[2], 127)
        self.assertEqual(self.config(127), 0)
        self.assertEqual(self.fw.host_writes(), 2)

    def test_write_failure_with_prior_record(self):
        self.assertEqual(self.config(100), 0)
        self.fw.host_nv_fail(1)
        self.assertEqual(self.config(127), 0xc0)
        self.assertEqual(self.fw.stage(), 4)
        self.fw.host_nv_fail(0)
        self.assertEqual(self.fw.nc_cfg_reconcile(), 1)
        actual = C.create_string_buffer(12)
        self.fw.host_config(actual)
        self.assertEqual(actual.raw[2], 100)
        self.assertEqual(self.config(127), 0)

    def test_bounded_session_and_wrap(self):
        t = 0xfffffff0
        self.assertEqual(self.fw.nc_config_window(t), 1)
        for delta in (1, 1000, 19999, 20000, 59999):
            self.assertEqual(self.fw.nc_config_window((t + delta) & 0xffffffff), 0)
        self.assertEqual(self.fw.nc_config_window((t + 60000) & 0xffffffff), 1)

    def test_authenticated_config_requests(self):
        read = bytes.fromhex('04411100000000')
        for args in ((1, 0x104, 1, 1), (0, 0x104, 0, 1), (0, 0x104, 1, 0), (0, 1, 1, 1)):
            self.assertEqual(self.fw.nc_config_request(*args, read, len(read)), 0)
        self.assertEqual(self.fw.nc_config_request(0, 0x104, 1, 1, read, len(read)), 1)
        for invalid in (read[:-1], bytes.fromhex('04411100000100'),
                        bytes.fromhex('04421100000000'), bytes.fromhex('0c411100000000')):
            self.assertEqual(self.fw.nc_config_request(0, 0x104, 1, 1, invalid, len(invalid)), 0)

    def test_master_request_frames(self):
        for raw in ('010001', '110000', '0000000000', '10000001000000'):
            frame = bytes.fromhex(raw)
            self.assertEqual(self.fw.nc_master_request(frame, len(frame)), 1, raw)
        for raw in ('', '0100', '010002', '090001', '01000100',
                    '0000000100', '10000000', '1800000000', '0000010000'):
            frame = bytes.fromhex(raw)
            self.assertEqual(self.fw.nc_master_request(frame, len(frame)), 0, raw)

    def test_first_failed_write_confirmed_absent_can_retry(self):
        self.fw.host_nv_fail(1)
        self.assertEqual(self.config(), 0xc0)
        self.fw.host_nv_fail(0)
        self.assertEqual(self.fw.nc_cfg_reconcile(), 1)
        self.assertEqual(self.fw.uncertain(), 0)
        self.assertEqual(self.config(), 0)

    def test_unreadable_config_at_boot_blocks_motion(self):
        self.fw.host_read_fail(1)
        self.fw.nc_init()
        self.assertEqual(self.fw.uncertain(), 1)
        self.fw.host_bind(0, 123, 1, 3, 0)
        self.fw.nc_motion()
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 0)

    def test_transient_boot_read_error_can_reconcile_missing_candidate(self):
        legacy = struct.pack('<4B4H', 1, 0, 100, 0, 1020, 300, 25, 28)
        self.fw.host_legacy(legacy)
        self.fw.host_read_fail(1)
        self.fw.nc_init()
        self.assertEqual(self.fw.uncertain(), 1)
        self.fw.host_read_fail(0)
        self.assertEqual(self.fw.nc_cfg_reconcile(), 1)
        out = C.create_string_buffer(12)
        self.fw.host_config(out)
        self.assertEqual(out.raw, legacy)
        self.assertEqual(self.fw.uncertain(), 0)
        self.assertEqual(self.fw.host_writes(), 0)

    def test_versioned_migration_profiles_and_rejected_timed_flag(self):
        legacy = struct.pack('<4B4H', 1, 0, 100, 0, 1020, 300, 25, 28)
        self.fw.host_legacy(legacy)
        self.fw.nc_init()
        out = C.create_string_buffer(12)
        self.fw.host_config(out)
        self.assertEqual(out.raw, legacy)
        self.fw.host_battery(3000)
        for profile, qs in ((0, 100), (1, 80), (2, 20), (3, 12)):
            self.assertEqual(self.config(version=2, profile=profile), 0)
            self.assertEqual(self.fw.nc_normal_poll(100), qs)
        self.assertEqual(self.config(version=2, profile=4), 0x85)
        self.assertEqual(self.config(version=2, flags=8), 0x85)
        self.assertEqual(self.config(version=2, flags=12), 0x85)
        self.assertEqual(self.config(version=1), 0x85)
        self.fw.nc_init()
        self.assertEqual(self.fw.nc_normal_poll(100), 12)

    def test_stale_battery_and_fresh_sample(self):
        self.fw.host_stale_time(120001)
        self.assertEqual(self.config(), 1)
        self.assertEqual(self.fw.stage(), 10)
        self.assertEqual(self.fw.host_writes(), 0)
        self.fw.host_battery(3000)
        self.assertEqual(self.config(), 0)

    def test_target_owned_previous_unicast_only_and_no_motion_fast_poll(self):
        self.assertEqual(self.config(version=2, flags=4), 0)
        self.fw.host_bind(0, 123, 1, 3, 0)
        self.fw.host_bind(1, 321, 0, 3, 1)
        self.fw.host_bind(2, 456, 1, 2, 0)
        self.fw.nc_motion()
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 1)
        self.assertEqual(self.frame(0), (6, bytes.fromhex('010001')))
        self.assertEqual(self.fw.host_fast_polls(), 0)
        self.fw.host_ack(0, 0)
        self.fw.nc_service()
        self.fw.nc_absence()
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)
        self.assertEqual(self.frame(1), (6, bytes.fromhex('010100')))
        self.assertEqual(self.fw.host_fast_polls(), 0)

    def test_v2_faster_retry_backoff_on_dropped_hop(self):
        self.assertEqual(self.config(version=2, flags=0, profile=2), 0)
        self.fw.host_bind(0, 123, 1, 3, 0)
        self.fw.nc_motion()
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 1)
        self.fw.host_ack(0, 0xa7)
        self.fw.nc_service()
        self.fw.host_advance(499)
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 1)
        self.fw.host_advance(1)
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)
        self.fw.host_ack(1, 0xa7)
        self.fw.nc_service()
        self.fw.host_advance(1999)
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)
        self.fw.host_advance(1)
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 3)


class OnOffRestore(unittest.TestCase):
    def test_real_upstream_replacement(self):
        upstream = Path(os.environ['ZG204ZL_SOURCE'])
        text = repair_onoff((upstream / 'src/app_EpCfg.c').read_text())
        start = text.index('void zcl_onoffConfig_save(int init) {')
        body = text[start:text.index('\n}\n#endif', start) + 2]
        stub = """
#include <stdint.h>
#include <string.h>
typedef uint8_t u8;
typedef struct { u8 onOff, startUpOnOff; } zcl_nv_onOff_t;
static zcl_nv_onOff_t g_zcl_onOffAttrs, stored;
static int success, writes;
#define NV_MODULE_APP 0
#define NV_ITEM_APP_ONOFF_CFG 0
#define NV_SUCC 0
#define ZCL_ONOFF_STATUS_ON 1
#define ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON 1
int nv_flashReadNew(int a,int b,int c,int n,u8 *p) {
    (void)a;(void)b;(void)c;
    if (!success) return 1;
    memcpy(p,&stored,n); return 0;
}
int nv_flashWriteNew(int a,int b,int c,int n,u8 *p) {
    (void)a;(void)b;(void)c;
    memcpy(&stored,p,n); writes++; return 0;
}
"""
        tests = """
#include <assert.h>
int main(void) {
    zcl_onoffConfig_save(1);
    assert(g_zcl_onOffAttrs.onOff == 1 && g_zcl_onOffAttrs.startUpOnOff == 1);
    g_zcl_onOffAttrs.onOff = 0;
    zcl_onoffConfig_save(0);
    assert(stored.onOff == 0 && writes == 1);
    success = 1;
    zcl_onoffConfig_save(1);
    assert(g_zcl_onOffAttrs.onOff == 0);
    zcl_onoffConfig_save(0);
    assert(writes == 1);
    stored.onOff = 192; stored.startUpOnOff = 99;
    zcl_onoffConfig_save(1);
    assert(g_zcl_onOffAttrs.onOff == 1 && g_zcl_onOffAttrs.startUpOnOff == 1);
    stored.onOff = 0; stored.startUpOnOff = 255;
    zcl_onoffConfig_save(1);
    assert(g_zcl_onOffAttrs.onOff == 0 && g_zcl_onOffAttrs.startUpOnOff == 255);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'restore.c'
            exe = Path(tmp) / 'restore'
            src.write_text(stub + body + tests)
            subprocess.run(['cc', '-std=c99', '-Wall', '-Wextra', '-Werror',
                            '-fsanitize=undefined', '-fno-sanitize-recover=all',
                            str(src), '-o', str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_candidate_overlay_sets_vant_3p01dbm_and_keeps_single_scan(self):
        upstream = Path(os.environ['ZG204ZL_SOURCE'])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'src_tree'
            shutil.copytree(upstream, root)
            for rel, data in apply_native.sources(root).items():
                (root / rel).write_bytes(data)
            for rel, data in startup_diagnostic.sources(root, 'v0156-safe-switches').items():
                (root / rel).write_bytes(data)
            patched = sources(root)
            cfg_h = patched[root / 'src/app_cfg.h']
            self.assertIn('#define ZB_TX_POWER_IDX_DEF\t\t\t\tRF_POWER_INDEX_P3p01dBm', cfg_h)
            self.assertIn('NV_ITEM_APP_NATIVE_CFG_V2', cfg_h)
            zb_cfg = (root / 'src/includes/zb_config.h').read_text()
            self.assertIn('#define\tZDO_NWK_SCAN_ATTEMPTS\t\t\t\t\t\t1', zb_cfg)


if __name__ == '__main__':
    unittest.main()
