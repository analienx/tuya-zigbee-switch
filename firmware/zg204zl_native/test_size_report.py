"""Hosted regression for the real Telink ld formatting encountered in M0."""
import tempfile
import unittest
from pathlib import Path
from size_report import report


class MapAccounting(unittest.TestCase):
    def test_counts_loaded_sections_and_not_discarded_or_bss(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "image.bin"
            image.write_bytes(bytes(500))
            map_path = root / "image.map"
            map_path.write_text("""Discarded input sections
 .text.unused 0x00000000 0x100 ok now generated...
./build/unused.o
Linker script and memory map
 .text.nc_send
                0x00001000 0x20 ok now generated...
./build/nc_tx.o
 .rodata        0x00001020 0x8 ./build/nc_tx.o
 .bss          0x00842100 0x100 ./build/nc_tx.o
 .bss.nc       0x00842200 0x1a4 ./build/nc_all.o
 .text         0x00001028 0x10 ./SDK_z/lib.a(frame.o)
""")
            result = report(image, map_path)
            self.assertEqual(result["native_bytes"], 500)
            self.assertEqual(result['new_ram_budgeted_bytes'], 436)
            self.assertEqual(result["objects"], {
                "./build/nc_tx.o": 40, "./SDK_z/lib.a(frame.o)": 16})

    def test_refuses_a_map_without_a_loaded_section_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wrong.map"
            path.write_text(" .text 0x0000 0x100 unused.o\n")
            with self.assertRaisesRegex(ValueError, "start marker"):
                report(path, path)

    def test_counts_target_gcc_common_symbol_for_native_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'target.map'
            path.write_text('''Linker script and memory map
 .text.nc_motion 0x1000 0x100 ok now generated...
./build/src/nc_all.o
 COMMON 0x845284 0x1a0 ok now generated...
./build/src/nc_all.o
        0x845284 nc
''')
            self.assertEqual(report(path, path)['new_ram_budgeted_bytes'], 432)

    def test_measures_scheduler_bss_separately_from_native_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'target.map'
            path.write_text('''Discarded input sections
 .bss.pendingRejoinDelayMs 0x0000 0x4 ./build/src/zb_appCb.o
Linker script and memory map
 .bss.pendingRejoinDueMs
                0x842514 0x4 ok now generated...
./build/src/zb_appCb.o
 .bss.pendingRejoin 0x842525 0x1 ./build/src/zb_appCb.o
 .bss.motionRetryReady 0x842526 0x1 ./build/src/zb_appCb.o
 .bss.nc 0x842528 0x12c ./build/src/nc_all.o
 .bss.zg_lux_sample_ms
                0x842654 0x4 ok now generated...
./build/src/sensor_lx.o
 .data.zg_lux_diag
                0x842658 0x9 ./build/src/sensor_lx.o
''')
            result = report(path, path)
            self.assertEqual(result['rejoin_application_bss_bytes'], 6)
            self.assertEqual(result['rejoin_pending_symbols_bytes'], {'pendingRejoinDueMs': 4, 'pendingRejoin': 1})
            self.assertEqual(result['new_ram_budgeted_bytes'], 316)
            self.assertEqual(result['lux_state_symbols_bytes'], {'zg_lux_sample_ms': 4, 'zg_lux_diag': 9})
