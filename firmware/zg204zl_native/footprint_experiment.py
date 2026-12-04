"""Measurement-only candidate overlay, applied after v0157 adaptive_overlay.
Never distribute experimental binaries. All builds/tests are hosted.
"""
import argparse
from pathlib import Path

PROFILES = ("six", "six-time", "six-parser", "six-combined", "six-combined-nativecompact",
            "six-combined-tx", "six-combined-clock", "six-combined-round2")
RECOVERY_PROFILE = "six-recovery"

def once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"source anchor count {text.count(old)}: {old[:120]}")
    return text.replace(old, new, 1)

def capacity(root):
    h = root / "nc.h"
    tx = root / "nc_tx.c"
    port = root / "nc_port_tlsr.c"
    cfg = root / "nc_cfg.c"
    ht = once(h.read_text(), "#define NC_MAX_DST 12", "#define NC_MAX_DST 6\n#define NC_BIND_ROWS 12")
    ht = once(ht, "    uint8_t group_count;\n", "    uint8_t group_count, dst_overflow, footprint_pad[3];\n")
    pt = once(port.read_text(), "APS_BINDING_TABLE_NUM <= NC_MAX_DST", "APS_BINDING_TABLE_NUM <= NC_BIND_ROWS")
    tt = once(tx.read_text(), "    nc.unicast_count = nc.group_count = 0;",
              "    nc.unicast_count = nc.group_count = nc.dst_overflow = 0;")
    tt = once(tt, "    for (i = 0; i < NC_MAX_DST; i++) {\n        nc_dst_t *r = 0;",
              "    for (i = 0; i < NC_BIND_ROWS; i++) {\n        nc_dst_t *r = 0;")
    tt = once(tt, "        if (r) r->caps |= b.caps;",
              "        if (r) r->caps |= b.caps;\n        else if (pass) nc.dst_overflow = 1;")
    tt = once(tt, "        if (in_flight >= 2 || nc.clock.pending",
              "        if ((nc.on && nc.dst_overflow) || in_flight >= 2 || nc.clock.pending")
    tt = once(tt, "    int available = nc_tx_inflight() < 2",
              "    int available = (!nc.on || !nc.dst_overflow) && nc_tx_inflight() < 2")
    ct = once(cfg.read_text(), "(nc_tx_blocked() ? 8 : 0);",
              "(nc_tx_blocked() ? 8 : 0) | (nc.dst_overflow ? 16 : 0);")
    for p, s in ((h, ht), (tx, tt), (port, pt), (cfg, ct)):
        p.write_text(s)

def time_compact(root):
    p = root / "nc_time.c"
    s = p.read_text()
    s = once(s, "        for (i = 0; i < 7 && ids[i] != id; i++) {}\n        if (i == 7 || (seen & (1u << i))) return;",
             "        i = id == 9 ? 6 : id;\n        if (i >= 7 || id == 6 || (seen & (1u << i))) return;")
    s = once(s, "        v[i] = p[1];\n        if (len == 4) v[i] |= (uint32_t)p[2] << 8 | (uint32_t)p[3] << 16 | (uint32_t)p[4] << 24;",
             "        memcpy(&v[i], p + 1, len);")
    p.write_text(s)

def parser_compact(root):
    p = root / "nc_cfg.c"
    s = p.read_text()
    s = once(s, "int nc_config_request(uint16_t source, uint16_t profile, int unicast, int secured,\n",
             """static int has_zero_attr(const uint8_t *f, unsigned n) {
    if (n < 2 || (n & 1)) return 0;
    for (; n; n -= 2, f += 2) if (!nc_le16(f)) return 1;
    return 0;
}
int nc_config_request(uint16_t source, uint16_t profile, int unicast, int secured,
""")
    s = once(s, "    unsigned i;\n    nc_cfg_t candidate;\n    if (source",
             "    nc_cfg_t candidate;\n    if (source")
    s = once(s, "    if (n < 7 || ((n - 5) & 1)) return 0;\n    /* Only reads containing the config attribute start an awake session. */\n    for (i = 5; i < n; i += 2) if (!nc_le16(f + i)) return 1;\n    return 0;",
             "    /* Only reads containing the config attribute start an awake session. */\n    return has_zero_attr(f + 5, n - 5);")
    s = once(s, "int nc_master_request(const uint8_t *f, unsigned n) {\n    unsigned i;",
             "int nc_master_request(const uint8_t *f, unsigned n) {")
    s = once(s, "    if ((f[0] != 0 && f[0] != 0x10) || f[2] || n < 5 || ((n - 3) & 1))\n        return 0;\n    for (i = 3; i < n; i += 2) if (!nc_le16(f + i)) return 1;\n    return 0;",
             "    if ((f[0] != 0 && f[0] != 0x10) || f[2]) return 0;\n    return has_zero_attr(f + 3, n - 3);")
    p.write_text(s)

def tx_compact(root):
    p = root / "nc_tx.c"
    s = p.read_text()
    # Removed non-flying rows are already cleared between the two scan passes.
    # A second clear after pass two is redundant, but orphaned in-flight
    # transactions must retain their correlation state.
    s = once(s, "            if (!flying(r)) memset(r, 0, sizeof(*r));\n            else r->flags &= NC_FLY_LEVEL | NC_FLY_REPEAT;",
             "            if (flying(r)) r->flags &= NC_FLY_LEVEL | NC_FLY_REPEAT;")
    # Both APS completion paths reconcile superseded generations identically.
    # Keep one implementation and let the target compiler choose its layout.
    s = once(s, "static void unsuccessful(nc_dst_t *r, uint8_t status) {",
             """static int superseded(nc_dst_t *r) {
    if (r->fly_gen == nc.generation) return 0;
    r->state = TX_READY; r->tries = 0; r->due = nc_port_now();
    return 1;
}

static void unsuccessful(nc_dst_t *r, uint8_t status) {""")
    s = once(s, "    if (r->fly_gen != nc.generation) {\n        r->state = TX_READY; r->tries = 0; r->due = nc_port_now(); return;\n    }",
             "    if (superseded(r)) return;")
    s = once(s, "        if (r->fly_gen != nc.generation) {\n            r->state = TX_READY; r->due = nc_port_now(); r->tries = 0; return;\n        }",
             "        if (superseded(r)) return;")
    s = once(s, """    for (i = 0; i < NC_MAX_DST; i++) if (nc.dst[i].state == TX_FAILED && !nc.dst[i].addr.group) {
        nc.born = nc_port_now(); nc.fade_end = nc.born + (uint32_t)nc.fade_in * 100u;
        for (i = 0; i < NC_MAX_DST; i++) if (nc.dst[i].state == TX_FAILED && !nc.dst[i].addr.group) {
            nc.dst[i].state = TX_READY; nc.dst[i].tries = 0; nc.dst[i].flags |= NC_PENDING;
            nc.dst[i].due = nc.born;
        }
        break;
    }""",
             """    int started = 0;
    for (i = 0; i < NC_MAX_DST; i++) if (nc.dst[i].state == TX_FAILED && !nc.dst[i].addr.group) {
        if (!started) {
            nc.born = nc_port_now(); nc.fade_end = nc.born + (uint32_t)nc.fade_in * 100u;
            started = 1;
        }
        nc.dst[i].state = TX_READY; nc.dst[i].tries = 0; nc.dst[i].flags |= NC_PENDING;
        nc.dst[i].due = nc.born;
    }""")
    p.write_text(s)

def clock_compact(root):
    p = root / "nc_time.c"
    s = p.read_text()
    s = once(s, "static const uint16_t ids[7] = {0, 1, 2, 3, 4, 5, 9};",
             "static const uint8_t ids[14] = {0, 0, 1, 0, 2, 0, 3, 0, 4, 0, 5, 0, 9, 0};")
    s = once(s, "    nc_addr_t coordinator;\n    unsigned i;", "    nc_addr_t coordinator;")
    s = once(s, "    for (i = 0; i < 7; i++) nc_put16(frame + 3 + 2 * i, ids[i]);",
             "    memcpy(frame + 3, ids, sizeof(ids));")
    p.write_text(s)
    p = root / "nc_ctrl.c"
    s = p.read_text()
    s = once(s, "void nc_service(void) {",
             """static uint32_t earlier_deadline(uint32_t delay, uint32_t deadline) {
    uint32_t now = nc_port_now();
    uint32_t d = nc_due(now, deadline) ? 1 : deadline - now;
    return !delay || d < delay ? d : delay;
}

void nc_service(void) {""")
    s = once(s, """    if (nc.clock.pending) {
        uint32_t d = nc_due(nc_port_now(), nc.clock.deadline) ? 1 : nc.clock.deadline - nc_port_now();
        if (!delay || d < delay) delay = d;
    }
    if (nc.clock.sending == 1) {
        uint32_t d = nc_due(nc_port_now(), nc.clock.tx_deadline) ? 1 : nc.clock.tx_deadline - nc_port_now();
        if (!delay || d < delay) delay = d;
    }""",
             """    if (nc.clock.pending) delay = earlier_deadline(delay, nc.clock.deadline);
    if (nc.clock.sending == 1) delay = earlier_deadline(delay, nc.clock.tx_deadline);""")
    p.write_text(s)

def host_tests(root, recovery):
    p = root.parent / "test_native.py"
    if not p.exists():
        return
    s = p.read_text()
    start = s.index("    def test_full_binding_table_replacement_is_seen_in_one_scan")
    end = s.index("\n    def ", start + 5)
    case = s[start:end].replace("range(12)", "range(6)").replace("host_count(), 12", "host_count(), 6").replace("host_count(), 14", "host_count(), 8")
    s = s[:start] + case + """
    def test_sparse_high_binding_row(self):
        self.config()
        self.fw.host_bind(11, 123, 1, 2, 0)
        self.event('nc_motion')
        self.assertEqual(self.fw.host_count(), 1)
        self.assertFalse(self.diag()[7] & 16)

    def test_six_unique_destinations_dedup_twelve_rows(self):
        self.config()
        for i in range(6):
            self.fw.host_bind(i, 100+i, 1, 1, 0)
            self.fw.host_bind(i+6, 100+i, 1, 2, 0)
        self.event('nc_motion')
        for i in range(6):
            self.assertEqual(self.fw.host_cluster(i), 8)
            self.ack(i)
        self.assertEqual(self.fw.host_count(), 6)
        self.assertFalse(self.diag()[7] & 16)

    def test_overflow_blocks_partial_on_and_recovers(self):
        self.config()
        for i in range(7):
            self.fw.host_bind(i, 100+i, 1, 2, 0)
        self.event('nc_motion')
        self.assertEqual(self.fw.host_count(), 0)
        self.assertTrue(self.diag()[7] & 16)
        self.fw.host_bind(6, 0, 0, 0, 0)
        self.fw.nc_service()
        self.assertFalse(self.diag()[7] & 16)
        for i in range(6): self.ack(i)
        self.assertEqual(self.fw.host_count(), 6)

    def test_overflow_does_not_block_existing_off(self):
        self.config()
        for i in range(6): self.fw.host_bind(i, 100+i, 1, 2, 0)
        self.event('nc_motion')
        for i in range(6): self.ack(i)
        self.fw.host_bind(11, 900, 1, 2, 0)
        self.event('nc_absence')
        for i in range(6, 12):
            self.assertEqual(self.frame(i)[3], 0)
            self.ack(i)
        self.assertEqual(self.fw.host_count(), 12)
        self.assertTrue(self.diag()[7] & 16)
""" + s[end:]
    if recovery:
        s = once(s, "        for i in range(6): self.ack(i)\n        self.assertEqual(self.fw.host_count(), 6)\n\n    def test_overflow_does_not_block_existing_off", """        self.assertEqual(self.fw.host_count(), 0)
        self.event('nc_absence')
        self.assertEqual(self.fw.host_count(), 0)
        self.event('nc_motion')
        for i in range(6): self.ack(i)
        self.assertEqual(self.fw.host_count(), 6)

    def test_overflow_never_creates_off_for_a_rejected_cycle(self):
        self.config()
        for i in range(7): self.fw.host_bind(i, 100+i, 1, 2, 0)
        self.event('nc_motion')
        self.assertEqual(self.fw.host_phase(), 0)
        self.assertEqual(self.fw.host_reason(), 9)
        self.event('nc_absence')
        self.fw.host_master(0)
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 0)

    def test_fresh_group_motion_recovers_after_prolonged_overflow(self):
        self.config()
        for i in range(7): self.fw.host_bind(i, 100+i, 0, 2, 1)
        self.event('nc_motion')
        self.advance(60001)
        self.fw.host_bind(6, 0, 0, 0, 0)
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 0)
        self.event('nc_motion')
        for i in range(6):
            self.assertEqual(self.frame(i)[2:4], bytes([4, 152]))
            self.ack(i)
        self.assertEqual(self.fw.host_count(), 6)

    def test_overflow_during_fade_keeps_existing_off_generation(self):
        self.config()
        for i in range(6): self.fw.host_bind(i, 100+i, 1, 2, 0)
        self.event('nc_motion')
        for i in range(6): self.ack(i)
        self.event('nc_absence')
        generation = self.fw.host_generation()
        self.fw.host_bind(11, 900, 1, 2, 0)
        self.event('nc_motion')
        self.assertEqual(self.fw.host_phase(), 2)
        self.assertEqual(self.fw.host_generation(), generation)
        for i in range(6, 12):
            self.assertEqual(self.frame(i)[2:4], bytes([4, 0]))
            self.ack(i)
        self.assertEqual(self.fw.host_count(), 12)

    def test_overflow_after_cycle_cannot_send_old_off_to_new_bindings(self):
        self.config()
        self.fw.host_bind(0, 100, 1, 2, 0)
        self.event('nc_motion'); self.ack(0)
        self.event('nc_absence'); self.ack(1)
        for i in range(1, 7): self.fw.host_bind(i, 100+i, 1, 2, 0)
        self.advance(6000)
        self.event('nc_motion'); self.event('nc_absence')
        self.assertEqual(self.fw.host_count(), 2)

    def test_link_recovery_needs_fresh_motion_for_unsent_group_on(self):
        self.config()
        self.fw.host_bind(0, 100, 0, 2, 1)
        self.fw.host_joined(0)
        self.event('nc_motion')
        self.advance(60001)
        self.fw.host_joined(1)
        self.fw.nc_service()
        self.assertEqual(self.fw.host_count(), 0)
        self.event('nc_motion')
        self.assertEqual(self.frame(0)[2:4], bytes([4, 152]))
        self.ack(0); self.advance(2000); self.ack(1)
        self.advance(60001)
        self.event('nc_motion')
        self.assertEqual(self.fw.host_count(), 2)

    def test_unknown_group_completion_never_rearms_on(self):
        self.config()
        self.fw.host_bind(0, 100, 0, 2, 1)
        self.event('nc_motion')
        self.advance(60001)
        self.event('nc_motion')
        self.assertEqual(self.fw.host_count(), 1)
        self.ack(0, 0xa7)
        self.event('nc_motion')
        self.assertEqual(self.fw.host_count(), 1)

    def test_overflow_does_not_block_existing_off""")
    p.write_text(s)

def overflow_admission(root):
    header = root / "nc.h"
    control = root / "nc_ctrl.c"
    transport = root / "nc_tx.c"
    ht = once(header.read_text(), "NC_CONFIG_UNCERTAIN };",
              "NC_CONFIG_UNCERTAIN, NC_BINDING_OVERFLOW };")
    ct = once(control.read_text(),
              "    if (nc.phase == NC_ACTIVE) { nc_tx_kick(); return; }",
              """    if (nc.phase == NC_RELEASING && nc_due(now, nc.grace)) nc.phase = NC_IDLE;
    nc_tx_scan();
    if (nc.dst_overflow) {
        /* Discard this motion, including a possible fade resume. An older
         * admitted cycle still owns its OFF and in-flight completions. */
        nc.pending_motion = 0;
        if (nc.phase == NC_IDLE && nc_tx_off_unknown()) nc.reoff = 1;
        nc.reason = NC_BINDING_OVERFLOW;
        return;
    }
    if (nc.phase == NC_ACTIVE) { nc_tx_kick(); return; }""")
    control.write_text(ct)

    tt = once(transport.read_text(), "if (nc.wanted) r->flags = NC_PENDING;",
              "if (nc.wanted && nc.on) r->flags = NC_PENDING;")
    # Keep OFF restricted to destination slots included in an admitted cycle.
    # Reuse the old repeat-in-flight flag, which had no producer.
    ht = once(ht, "#define NC_FLY_REPEAT 32", "#define NC_ON_CYCLE 32\n#define NC_ON_SUBMITTED 128")
    tt = once(tt, "if (flying(r)) r->flags &= NC_FLY_LEVEL | NC_FLY_REPEAT;",
              "if (flying(r)) r->flags &= NC_FLY_LEVEL;")
    tt = once(tt, "if (unresolved_only && !(r->flags & NC_OFF_UNKNOWN)) {",
              "if (!on && !(r->flags & (unresolved_only ? NC_OFF_UNKNOWN : NC_ON_CYCLE | NC_OFF_UNKNOWN))) {")
    tt = once(tt, "(NC_OFF_UNKNOWN | NC_FLY_LEVEL | NC_FLY_REPEAT | NC_REJECTED)) | NC_PENDING;",
              "(NC_OFF_UNKNOWN | NC_FLY_LEVEL | NC_ON_CYCLE | NC_REJECTED)) | NC_PENDING;\n"
              "        if (on) r->flags |= NC_ON_CYCLE;")
    tt = once(tt, "if (nc.dst[i].state == TX_FAILED && !nc.dst[i].addr.group) {", """{
        nc_dst_t *r = &nc.dst[i];
        if (r->state != TX_FAILED) continue;
        /* Fresh motion may renew an unsent group ON after link recovery.
         * A submitted group command may already have reached its members. */
        if (r->addr.group && ((r->flags & NC_ON_SUBMITTED) ||
                            !(r->flags & NC_PENDING) || !nc_port_joined())) continue;""")
    tt = once(tt, "else { r->aps = aps; r->state = TX_FLY; r->due = now + 30000u; in_flight++; }",
              """else {
            if (nc.on) r->flags |= NC_ON_CYCLE | NC_ON_SUBMITTED;
            r->aps = aps; r->state = TX_FLY; r->due = now + 30000u; in_flight++;
        }""")
    header.write_text(ht)
    transport.write_text(tt)


def apply(root, profile):
    recovery = profile == RECOVERY_PROFILE
    if recovery:
        profile = "six-combined-round2"
    capacity(root)
    if profile == "six-time" or "combined" in profile:
        time_compact(root)
    if profile == "six-parser" or "combined" in profile:
        parser_compact(root)
    if profile in ("six-combined-tx", "six-combined-round2"):
        tx_compact(root)
    if profile in ("six-combined-clock", "six-combined-round2"):
        clock_compact(root)
    host_tests(root, recovery)
    if recovery:
        overflow_admission(root)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--profile", choices=(*PROFILES, RECOVERY_PROFILE), required=True)
    args = parser.parse_args()
    apply(args.source, args.profile)
