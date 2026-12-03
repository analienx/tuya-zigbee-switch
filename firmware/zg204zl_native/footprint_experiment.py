"""Measurement-only candidate overlay, applied after v0157 adaptive_overlay.
Never distribute experimental binaries. All builds/tests are hosted.
"""
import argparse
from pathlib import Path

PROFILES = ("six", "six-time", "six-parser", "six-combined", "six-combined-nativecompact")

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

def host_tests(root):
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
    p.write_text(s)

def apply(root, profile):
    capacity(root)
    if profile == "six-time" or "combined" in profile:
        time_compact(root)
    if profile == "six-parser" or "combined" in profile:
        parser_compact(root)
    host_tests(root)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--profile", choices=PROFILES, required=True)
    args = parser.parse_args()
    apply(args.source, args.profile)
