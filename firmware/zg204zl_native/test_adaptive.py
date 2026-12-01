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
        for delta in (1, 1000, 24999, 25000, 59999):
            self.assertEqual(self.fw.nc_config_window((t + delta) & 0xffffffff), 0)
        self.assertEqual(self.fw.nc_config_window((t + 60000) & 0xffffffff), 1)

    def test_authenticated_config_requests(self):
        read = bytes.fromhex('04411100000000')
        for args in ((1,0x104,1,1), (0,0x104,0,1), (0,0x104,1,0), (0,1,1,1)):
            self.assertEqual(self.fw.nc_config_request(*args, read, len(read)), 0)
        self.assertEqual(self.fw.nc_config_request(0,0x104,1,1,read,len(read)), 1)
        for invalid in (read[:-1], bytes.fromhex('04411100000100'),
                        bytes.fromhex('04421100000000'), bytes.fromhex('0c411100000000')):
            self.assertEqual(self.fw.nc_config_request(0,0x104,1,1,invalid,len(invalid)), 0)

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
        self.fw.nc_motion(); self.fw.nc_service()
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

    def test_optional_poll_budget_join_motion_and_rejoin(self):
        self.fw.nc_service()
        self.assertEqual(self.fw.host_optional_polls(), 1)
        self.fw.host_bind(0, 123, 1, 3, 0)
        self.fw.nc_motion(); self.fw.nc_service()
        self.assertEqual(self.fw.host_optional_polls(), 1)
        self.fw.host_joined(0); self.fw.nc_service()
        self.fw.host_advance(60001)
        self.fw.host_joined(1); self.fw.nc_service()
        self.assertEqual(self.fw.host_optional_polls(), 2)

    def test_optional_poll_low_voltage_does_not_consume_budget(self):
        self.fw.host_battery(2199)
        self.fw.nc_service()
        self.assertEqual(self.fw.host_optional_polls(), 0)
        self.fw.host_battery(3000)
        self.fw.nc_motion(); self.fw.nc_service()
        self.assertEqual(self.fw.host_optional_polls(), 1)

    def test_versioned_migration_and_profiles(self):
        legacy = struct.pack('<4B4H', 1, 0, 100, 0, 1020, 300, 25, 28)
        self.fw.host_legacy(legacy)
        self.fw.nc_init()
        out = C.create_string_buffer(12)
        self.fw.host_config(out)
        self.assertEqual(out.raw, legacy)
        self.fw.host_battery(3000)
        for profile, qs in ((0, 100), (1, 80), (2, 20), (3, 12)):
            self.assertEqual(self.config(version=2,profile=profile), 0)
            self.assertEqual(self.fw.nc_normal_poll(100), qs)
        self.assertEqual(self.config(version=2,profile=4), 0x85)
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

    def frame(self, i):
        out = C.create_string_buffer(32)
        length = self.fw.host_frame(i, out)
        return self.fw.host_cluster(i), out.raw[:length]

    def response(self, i, value, *, secured=1, unicast=1, wrong_peer=0, wrong_seq=0, wrong_type=0):
        self.fw.host_previous_response(i, value, secured, unicast, wrong_peer, wrong_seq, wrong_type)
        self.fw.nc_service()

    def default_response(self, i, status=0, secured=1, unicast=1):
        self.fw.host_previous_default(i, status, secured, unicast)
        self.fw.nc_service()

    def ack(self, i, status=0, application=True):
        self.fw.host_ack(i, status)
        self.fw.nc_service()
        cluster, frame = self.frame(i)
        if application and not status and cluster == 8 and frame[0] == 1 and frame[2] == 4:
            self.default_response(i)

    def timed_setup(self):
        self.assertEqual(self.config(version=2, flags=12), 0)
        self.fw.host_bind(0, 123, 1, 3, 0)
        self.fw.nc_motion(); self.fw.nc_service()
        self.assertEqual(self.frame(0), (8, bytes.fromhex('1000000000')))
        self.assertEqual(self.fw.host_lighting_poll(), 250)

    def complete(self, i, value, cluster):
        self.assertEqual(self.frame(i)[0], cluster)
        self.ack(i); self.response(i, value)

    def test_timed_previous_full_cycle_observes_manual_level(self):
        self.timed_setup()
        self.response(0, 76)  # response before actual APS completion
        self.assertEqual(self.fw.host_count(), 1)
        self.ack(0)
        self.assertEqual(self.frame(1), (6, bytes.fromhex('1001000000')))
        self.ack(1)  # APS ACK before response
        self.assertEqual(self.fw.host_count(), 2)
        self.response(1, 0)
        self.assertEqual(self.frame(2), (8, bytes.fromhex('0102044c1900')))
        self.ack(2)
        self.assertEqual(self.fw.host_lighting_poll(), 0)
        # User manually dims the target while active. Observe actual 34.
        self.fw.nc_absence(); self.fw.nc_service()
        self.complete(3, 34, 8)
        self.complete(4, 1, 6)
        self.assertEqual(self.frame(5), (8, bytes.fromhex('010504001c00')))
        self.ack(5)
        self.fw.host_advance(5000); self.fw.nc_service()
        self.fw.nc_motion(); self.fw.nc_service()
        self.complete(6, 34, 8)
        self.complete(7, 0, 6)
        self.assertEqual(self.frame(8), (8, bytes.fromhex('010804221900')))

    def test_timed_previous_respects_manual_on_during_read(self):
        self.timed_setup()
        self.complete(0, 76, 8)
        self.complete(1, 1, 6)
        self.assertEqual(self.fw.host_count(), 2)
        self.assertEqual(self.fw.host_lighting_poll(), 0)

    def test_timed_previous_late_ack_does_not_use_stale_level(self):
        self.timed_setup()
        self.response(0, 76)
        self.fw.host_advance(3001)
        self.ack(0)
        self.assertEqual(self.fw.host_count(), 1)
        self.fw.host_advance(251); self.fw.nc_service()
        self.assertEqual(self.frame(1)[0], 8)

    def test_timed_previous_already_on_and_already_off_no_command(self):
        self.timed_setup()
        self.complete(0, 254, 8)
        self.complete(1, 1, 6)
        self.assertEqual(self.fw.host_count(), 2)
        self.fw.nc_absence(); self.fw.nc_service()
        self.complete(2, 0, 8)
        self.complete(3, 0, 6)
        self.assertEqual(self.fw.host_count(), 4)

    def test_timed_previous_unknown_level_never_forces_default(self):
        self.timed_setup()
        self.complete(0, 0, 8)
        self.complete(1, 0, 6)
        self.assertEqual(self.fw.host_count(), 2)
        self.fw.host_advance(20000); self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)

    def test_timed_previous_ignores_invalid_responses_and_times_out(self):
        self.timed_setup()
        self.ack(0)
        for kw in ({'secured':0}, {'unicast':0}, {'wrong_peer':1},
                   {'wrong_seq':1}, {'wrong_type':1}):
            self.response(0, 76, **kw)
        self.assertEqual(self.fw.host_count(), 1)
        self.fw.host_advance(3001); self.fw.nc_service()
        self.fw.host_advance(251); self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)
        self.assertEqual(self.frame(1)[0], 8)
        self.response(0, 76)  # stale TSN must not advance second attempt
        self.assertEqual(self.fw.host_count(), 2)

    def test_timed_previous_response_proves_read_despite_lost_ack(self):
        for response_first in (True, False):
            with self.subTest(response_first=response_first):
                self.fw.host_reset()
                self.timed_setup()
                callbacks = (lambda: self.response(0, 76), lambda: self.ack(0, 0xa7))
                first, second = callbacks if response_first else callbacks[::-1]
                first()
                self.assertEqual(self.fw.host_count(), 1)
                self.fw.host_advance(500); self.fw.nc_service()
                self.assertEqual(self.fw.host_count(), 1)
                second()
                self.complete(1, 0, 6)
                self.assertEqual(self.frame(2)[1][3:], bytes([76,25,0]))

    def test_timed_application_success_proves_command_despite_lost_aps(self):
        for response_first in (True, False):
            with self.subTest(response_first=response_first):
                self.fw.host_reset()
                self.timed_setup()
                self.complete(0, 76, 8)
                self.complete(1, 0, 6)
                callbacks = (lambda: self.default_response(2), lambda: self.ack(2, 0xa7))
                first, second = callbacks if response_first else callbacks[::-1]
                first()
                self.assertEqual(self.fw.host_inflight(), int(response_first))
                self.fw.host_advance(500); self.fw.nc_service()
                self.assertEqual(self.fw.host_count(), 3)
                second()
                self.assertEqual(self.fw.host_inflight(), 0)
                self.assertEqual(self.fw.host_lighting_poll(), 0)
                self.fw.host_advance(3000); self.fw.nc_service()
                self.assertEqual(self.fw.host_count(), 3)

    def test_timed_missing_application_response_is_not_a_blind_retry(self):
        self.timed_setup()
        self.complete(0, 76, 8)
        self.complete(1, 0, 6)
        self.ack(2, application=False)
        self.assertEqual(self.fw.host_inflight(), 0)
        self.assertEqual(self.fw.host_lighting_poll(), 250)
        self.default_response(2, secured=0)
        self.assertEqual(self.fw.host_lighting_poll(), 250)
        self.fw.host_advance(3001); self.fw.nc_service()
        self.assertEqual(self.fw.host_lighting_poll(), 0)
        self.assertEqual(self.fw.host_count(), 3)
        self.fw.host_advance(10000); self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 3)

    def test_timed_ack_only_off_remains_unresolved_until_late_acceptance(self):
        self.timed_setup()
        self.complete(0, 76, 8)
        self.complete(1, 1, 6)
        self.fw.nc_absence(); self.fw.nc_service()
        self.complete(2, 76, 8)
        self.complete(3, 1, 6)
        self.ack(4, application=False)
        self.fw.host_advance(3001); self.fw.nc_service()
        self.assertEqual(self.fw.nc_tx_off_unknown(), 1)
        self.assertEqual(self.fw.host_count(), 5)
        self.default_response(4)
        self.assertEqual(self.fw.nc_tx_off_unknown(), 0)
        self.assertEqual(self.fw.host_count(), 5)

    def test_timed_application_rejection_retires_only_after_aps_completion(self):
        self.timed_setup()
        self.complete(0, 76, 8)
        self.complete(1, 0, 6)
        self.default_response(2, 0x81)
        self.assertEqual(self.fw.host_inflight(), 1)
        self.ack(2, application=False)
        self.assertEqual(self.fw.host_inflight(), 0)
        self.assertEqual(self.fw.host_lighting_poll(), 0)
        self.assertEqual(self.fw.host_count(), 3)

    def test_timed_application_wait_does_not_block_third_lamp(self):
        self.assertEqual(self.config(version=2, flags=12), 0)
        for i in range(3):
            self.fw.host_bind(i, 123 + i, 1, 3, 0)
        self.fw.nc_motion(); self.fw.nc_service()
        self.complete(0, 76, 8)
        self.complete(1, 100, 8)
        self.complete(2, 0, 6)
        self.ack(4, application=False)
        self.assertEqual(self.frame(5)[0], 8)
        self.assertEqual(self.frame(5)[1][2], 0)  # third lamp's read
        self.assertEqual(self.fw.host_inflight(), 2)

    def test_timed_previous_failed_power_read_reobserves_level(self):
        self.timed_setup()
        self.complete(0, 76, 8)
        self.ack(1, 0xa7)
        self.fw.host_advance(3000); self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)
        self.fw.host_advance(249); self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)
        self.fw.host_advance(1); self.fw.nc_service()
        self.complete(2, 101, 8)
        self.complete(3, 0, 6)
        self.assertEqual(self.frame(4)[1][3:], bytes([101,25,0]))

    def test_timed_previous_uncertain_on_reobserves_without_replaying(self):
        self.timed_setup()
        self.complete(0, 76, 8)
        self.complete(1, 0, 6)
        self.ack(2, 0xa7)
        self.fw.host_advance(3000); self.fw.nc_service()
        self.default_response(2)  # expired failed attempt must not retire the retry
        self.assertEqual(self.fw.host_count(), 3)
        self.fw.host_advance(250); self.fw.nc_service()
        self.complete(3, 98, 8)
        self.complete(4, 1, 6)
        self.assertEqual(self.fw.host_count(), 5)
        self.assertEqual(self.fw.host_lighting_poll(), 0)

    def test_timed_off_retries_use_each_lamps_remaining_fade(self):
        self.assertEqual(self.config(version=2, flags=12, fade_out=80), 0)
        for i in range(2):
            self.fw.host_bind(i, 123 + i, 1, 3, 0)
        self.fw.nc_motion(); self.fw.nc_service()
        self.complete(0, 76, 8)
        self.complete(1, 100, 8)
        self.complete(2, 1, 6)
        self.complete(3, 1, 6)
        self.fw.nc_absence(); self.fw.nc_service()

        self.fw.host_advance(1800)
        self.complete(4, 76, 8)
        self.complete(6, 1, 6)
        self.assertEqual(self.frame(7)[1][3:], bytes([0, 80, 0]))
        self.ack(7, 0xa7)
        self.fw.host_advance(800)
        self.complete(5, 100, 8)
        self.complete(8, 1, 6)
        self.assertEqual(self.frame(9)[1][3:], bytes([0, 80, 0]))
        self.ack(9, 0xa7)

        self.fw.host_advance(2200); self.fw.nc_service()  # first OFF response deadline
        self.fw.host_advance(800); self.fw.nc_service()  # second OFF response deadline
        self.fw.host_advance(250); self.fw.nc_service()
        self.complete(10, 57, 8)
        self.complete(11, 84, 8)
        self.complete(12, 1, 6)
        self.complete(13, 1, 6)
        self.assertEqual(self.frame(14)[1][3:], bytes([0, 40, 0]))
        self.assertEqual(self.frame(15)[1][3:], bytes([0, 48, 0]))

    def test_timed_unresolved_off_recovery_uses_new_intent_deadline(self):
        self.assertEqual(self.config(version=2, flags=14, fade_out=80), 0)
        self.fw.host_bind(0, 123, 1, 3, 0)
        self.fw.nc_motion(); self.fw.nc_service()
        self.complete(0, 76, 8)
        self.complete(1, 1, 6)
        self.fw.nc_absence(); self.fw.nc_service()
        self.fw.host_advance(2000)
        self.complete(2, 76, 8)
        self.complete(3, 1, 6)
        self.ack(4, application=False)

        self.fw.host_advance(10001); self.fw.nc_service()
        self.assertEqual(self.fw.nc_tx_off_unknown(), 1)
        self.fw.host_dark(0)
        self.fw.nc_motion()
        self.fw.nc_absence(); self.fw.nc_service()
        self.fw.host_advance(1000)
        self.complete(5, 76, 8)
        self.complete(6, 1, 6)
        self.assertEqual(self.frame(7)[1][3:], bytes([0, 70, 0]))

    def test_timed_previous_retrigger_uses_only_pre_fade_snapshot(self):
        self.timed_setup()
        self.complete(0, 76, 8)
        self.complete(1, 1, 6)
        self.fw.nc_absence(); self.fw.nc_service()
        self.complete(2, 103, 8)
        self.complete(3, 1, 6)
        self.assertEqual(self.frame(4)[1][3], 0)
        self.ack(4)
        self.fw.host_advance(1000)
        self.fw.nc_motion(); self.fw.nc_service()
        self.complete(5, 40, 8)  # intermediate value must not become remembered level
        self.complete(6, 1, 6)
        self.assertEqual(self.frame(7)[1][3:], bytes([103,25,0]))

    def test_timed_previous_generation_change_quarantines_old_read(self):
        self.timed_setup()
        self.fw.nc_absence(); self.fw.nc_service()
        self.response(0, 76)
        self.assertEqual(self.fw.host_count(), 1)
        self.ack(0)
        self.complete(1, 76, 8)
        self.complete(2, 0, 6)
        self.assertEqual(self.fw.host_count(), 3)

    def test_retrigger_while_off_is_still_being_observed(self):
        for elapsed, resumed in ((2200, True), (8000, False)):
            with self.subTest(elapsed=elapsed):
                self.fw.host_reset()
                self.assertEqual(self.config(version=2, flags=14, fade_out=0), 0)
                self.fw.host_bind(0, 123, 1, 3, 0)
                self.fw.nc_motion(); self.fw.nc_service()
                self.complete(0, 76, 8)
                self.complete(1, 1, 6)
                self.fw.nc_absence(); self.fw.nc_service()
                generation = self.fw.host_generation()
                self.fw.host_advance(elapsed)
                self.fw.host_dark(0)  # lamp is still lit
                self.fw.nc_motion(); self.fw.nc_service()
                self.assertEqual(self.fw.host_generation(), generation + int(resumed))
                self.assertEqual(self.fw.host_reason(), 6 if resumed else 5)
                self.assertEqual(self.fw.host_count(), 3)
                if resumed:
                    self.response(2, 76)
                    self.ack(2)
                    self.complete(3, 76, 8)
                    self.complete(4, 1, 6)
                    self.assertEqual(self.fw.host_count(), 5)

    def test_timed_previous_rejects_group_and_incomplete_bindings(self):
        self.assertEqual(self.config(version=2, flags=8), 0x85)
        self.assertEqual(self.config(version=2, flags=12), 0)
        self.fw.host_bind(0, 123, 1, 2, 0)
        self.fw.host_bind(1, 456, 0, 3, 1)
        self.fw.host_bind(2, 789, 1, 1, 0)
        self.fw.nc_motion(); self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 0)
        self.assertEqual(self.fw.host_lighting_poll(), 0)

    def test_timed_previous_multiple_targets_observe_independent_levels(self):
        self.assertEqual(self.config(version=2, flags=12), 0)
        self.fw.host_bind(0, 123, 1, 3, 0)
        self.fw.host_bind(1, 456, 1, 3, 0)
        self.fw.nc_motion(); self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)
        self.complete(0, 25, 8)
        self.complete(1, 200, 8)
        self.complete(2, 0, 6)
        self.complete(3, 0, 6)
        self.assertEqual(self.frame(4)[1][3:], bytes([25,25,0]))
        self.assertEqual(self.frame(5)[1][3:], bytes([200,25,0]))

    def test_burst_stops_at_hard_deadline_without_releasing_stack(self):
        self.timed_setup()
        self.fw.host_advance(5000); self.fw.nc_service()
        self.assertEqual(self.fw.host_lighting_poll(), 0)
        self.assertEqual(self.fw.host_inflight(), 1)
        self.assertEqual(self.fw.host_count(), 1)
        self.fw.host_advance(25001); self.fw.nc_service()
        self.assertEqual(self.fw.host_inflight(), 1)
        self.assertEqual(self.fw.host_count(), 1)
        self.ack(0, 0xa7)
        self.fw.host_advance(251); self.fw.nc_service()
        self.assertEqual(self.fw.host_lighting_poll(), 1000)
        self.assertEqual(self.frame(1)[0], 8)

    def test_motion_kick_does_not_restart_expired_lighting_burst(self):
        self.timed_setup()
        self.complete(0, 0, 8)
        self.complete(1, 0, 6)
        self.assertEqual(self.fw.host_lighting_poll(), 0)
        self.fw.host_advance(60000)
        self.fw.nc_motion(); self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 3)
        self.assertEqual(self.fw.host_lighting_poll(), 1000)
        self.fw.nc_absence(); self.fw.nc_service()
        self.assertEqual(self.fw.host_lighting_poll(), 250)

    def test_response_poll_falls_back_and_expires_at_own_deadline(self):
        self.timed_setup()
        self.fw.host_advance(3001)
        self.ack(0, 0xa7)
        self.fw.host_advance(251); self.fw.nc_service()
        self.assertEqual(self.frame(1)[0], 8)
        self.assertEqual(self.fw.host_lighting_poll(), 250)
        self.fw.host_advance(1748); self.fw.nc_service()  # total 5000
        self.assertEqual(self.fw.host_lighting_poll(), 1000)
        self.fw.host_advance(1253); self.fw.nc_service()
        self.assertEqual(self.fw.host_lighting_poll(), 0)
        self.assertEqual(self.fw.host_inflight(), 1)  # stack still owns request

    def test_retrigger_waits_for_actual_old_off_confirm(self):
        cases = ((0, None, False), (0xa7, 0, True), (0xa7, 0, False),
                 (0, 0x81, False))
        for aps, zcl, response_before_motion in cases:
            with self.subTest(aps=aps, zcl=zcl, response_before_motion=response_before_motion):
                self.fw.host_reset()
                self.timed_setup()
                self.complete(0, 76, 8)
                self.complete(1, 1, 6)
                self.fw.nc_absence(); self.fw.nc_service()
                self.complete(2, 103, 8)
                self.complete(3, 1, 6)
                self.assertEqual(self.frame(4)[1][3], 0)
                if response_before_motion:
                    self.default_response(4, zcl)
                self.fw.host_advance(100)
                self.fw.nc_motion(); self.fw.nc_service()
                if zcl is not None and not response_before_motion:
                    self.default_response(4, zcl)
                self.assertEqual(self.fw.host_count(), 5)
                self.ack(4, aps, application=False)
                self.complete(5, 87, 8)
                self.complete(6, 1, 6)
                if zcl:
                    self.assertEqual(self.fw.host_count(), 7)
                else:
                    self.assertEqual(self.frame(7)[1][3:], bytes([103,25,0]))

    def test_burst_stops_on_low_voltage_or_network_loss(self):
        self.timed_setup()
        self.fw.host_battery(2199); self.fw.nc_service()
        self.assertEqual(self.fw.host_lighting_poll(), 1000)
        self.fw.host_battery(3000); self.fw.nc_service()
        self.assertEqual(self.fw.host_lighting_poll(), 250)
        self.fw.host_joined(0); self.fw.nc_service()
        self.assertEqual(self.fw.host_lighting_poll(), 0)
        self.assertEqual(self.fw.host_inflight(), 1)

    def test_timed_decisions_match_independent_oracle(self):
        # Exhaustive decision table using real C and injected wire responses.
        # The oracle knows nothing about transport or implementation state.
        def oracle(intent, on, level):
            if bool(intent) == bool(on):
                return None
            if level == 0:
                return None
            return level if intent else 0
        for intent in (0, 1):
            for on in (0, 1):
                for level in (0, 1, 34, 127, 254):
                    with self.subTest(intent=intent, on=on, level=level):
                        self.fw.host_reset()
                        self.timed_setup()
                        start = 0
                        if not intent:
                            self.complete(0, 100, 8)
                            self.complete(1, 1, 6)
                            self.fw.nc_absence(); self.fw.nc_service()
                            start = 2
                        self.complete(start, level, 8)
                        self.complete(start + 1, on, 6)
                        expected = oracle(intent, on, level)
                        if expected is None:
                            self.assertEqual(self.fw.host_count(), start + 2)
                        else:
                            self.assertEqual(self.fw.host_count(), start + 3)
                            self.assertEqual(self.frame(start + 2)[1][3],
                                             expected)

    def test_target_owned_previous_unicast_only(self):
        self.assertEqual(self.config(version=2, flags=4), 0)
        self.fw.host_bind(0, 123, 1, 3, 0)
        self.fw.host_bind(1, 321, 0, 3, 1)
        self.fw.host_bind(2, 456, 1, 2, 0)
        self.fw.nc_motion(); self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 1)
        self.assertEqual(self.frame(0), (6, bytes.fromhex('010001')))
        self.ack(0)
        self.fw.nc_absence(); self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 2)
        self.assertEqual(self.frame(1), (6, bytes.fromhex('010100')))
        self.assertEqual(self.fw.host_lighting_poll(), 0)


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
