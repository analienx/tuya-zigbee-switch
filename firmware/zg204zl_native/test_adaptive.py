"""Hosted tests for candidate overlays, using actual candidate C and SDK-boundary stubs."""
import ctypes as C
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from adaptive_overlay import native_sources, repair_onoff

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
        harness = base / 'native' / 'adaptive_test.c'
        harness.write_text('#include "nc_all.c"\n'
                           'unsigned stage(void) { return nc.config_diag[2]; }\n'
                           'unsigned uncertain(void) { return nc.cfg_uncertain; }\n'
                           'unsigned voltage(void) { return nc_le16(nc.config_diag+5); }\n')
        lib = base / 'adaptive.so'
        subprocess.run(['cc', '-shared', '-fPIC', '-std=c99', '-Os', '-Wall',
                        '-Wextra', '-Werror', '-fsanitize=undefined',
                        '-fno-sanitize-recover=all', '-DNC_HOST',
                        str(harness), '-o', str(lib)], check=True)
        cls.fw = C.CDLL(str(lib))
        cls.fw.nc_configure.argtypes = [C.c_void_p, C.c_uint]
        cls.fw.nc_configure.restype = C.c_uint8
        cls.fw.nc_config_window.argtypes = [C.c_uint32]

    def setUp(self):
        self.fw.host_reset()

    def config(self, level=127, flags=0):
        raw = struct.pack('<4B4H', 1, flags, level, 0, 1020, 300, 25, 28)
        return self.fw.nc_configure(raw, len(raw))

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
        for delta in (1, 1000, 24999, 25000, 29999):
            self.assertEqual(self.fw.nc_config_window((t + delta) & 0xffffffff), 0)
        self.assertEqual(self.fw.nc_config_window((t + 30000) & 0xffffffff), 1)

class OnOffRestore(unittest.TestCase):
    def test_real_upstream_replacement(self):
        import os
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

if __name__ == '__main__':
    unittest.main()
