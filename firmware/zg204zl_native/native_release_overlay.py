"""Native application changes for the v0158 release overlay."""

def once(text, old, new, expected=1):
    count = text.count(old)
    if count != expected:
        raise ValueError(f"expected {expected} source anchors, found {count}: {old[:120]}")
    return text.replace(old, new)


def capacity(root):
    h = root / "nc.h"
    tx = root / "nc_tx.c"
    port = root / "nc_port_tlsr.c"
    cfg = root / "nc_cfg.c"
    ht = once(h.read_text(), "#define NC_MAX_DST 12", "#define NC_MAX_DST 6\n#define NC_BIND_ROWS 12")
    ht = once(ht, "    uint8_t group_count;\n", "    uint8_t group_count, dst_overflow, alignment_pad[3];\n")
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

def overflow_admission(root):
    header = root / "nc.h"
    control = root / "nc_ctrl.c"
    transport = root / "nc_tx.c"
    ht = once(header.read_text(), "NC_CONFIG_UNCERTAIN };",
              "NC_CONFIG_UNCERTAIN, NC_BINDING_OVERFLOW };\nenum { NC_WAIT_TIME = 1, NC_WAIT_BINDINGS };")
    ct = once(control.read_text(),
              "    if (nc.phase == NC_ACTIVE) { nc_tx_kick(); return; }",
              """    if (nc.phase == NC_RELEASING && nc_due(now, nc.grace)) nc.phase = NC_IDLE;
    nc_tx_scan();
    if (nc.dst_overflow) {
        /* Let an existing fade finish. Keep the occupied room eligible for a
         * fresh admission after the next binding scan clears the overflow. */
        nc.pending_motion = nc.phase == NC_ACTIVE ? 0 : NC_WAIT_BINDINGS;
        if (nc.phase == NC_IDLE && nc_tx_off_unknown()) nc.reoff = 1;
        nc.reason = NC_BINDING_OVERFLOW;
        return;
    }
    if (nc.phase == NC_RELEASING && nc.pending_motion == NC_WAIT_BINDINGS) return;
    if (nc.phase == NC_ACTIVE) { nc_tx_kick(); return; }""")
    ct = once(ct, "nc.pending_motion = nc.reason == NC_TIME_UNKNOWN;",
              "nc.pending_motion = nc.reason == NC_TIME_UNKNOWN ? NC_WAIT_TIME : 0;")
    ct = once(ct, "    int fresh = nc.pending_motion && nc_port_occupied() &&",
              "    if (nc.pending_motion != NC_WAIT_TIME) return;\n    int fresh = nc_port_occupied() &&")
    ct = once(ct, "    nc_tx_scan();\n    nc_tx_service();", """    nc_tx_scan();
    if (nc.pending_motion == NC_WAIT_BINDINGS) {
        if (!nc_port_occupied()) nc.pending_motion = 0;
        else if (!nc.dst_overflow && (nc.phase == NC_IDLE || nc_due(nc_port_now(), nc.grace)))
            nc_motion();
    }
    nc_tx_service();""")
    ct = once(ct, "    delay = nc_tx_delay();", """    delay = nc_tx_delay();
    if (nc.pending_motion == NC_WAIT_BINDINGS && !nc.dst_overflow && nc.phase == NC_RELEASING)
        delay = earlier_deadline(delay, nc.grace);""")
    control.write_text(ct)

    tt = once(transport.read_text(), "if (nc.wanted) r->flags = NC_PENDING;",
              "if (nc.wanted && nc.on) r->flags = NC_PENDING;")
    # Track OFF obligations only after the stack accepts an ON. The separate
    # ON-submission bit prevents retrying ambiguous group ONs on fresh motion.
    ht = once(ht, "#define NC_FLY_REPEAT 32", "#define NC_OFF_OWED 32\n#define NC_ON_SUBMITTED 128")
    tt = once(tt, "if (flying(r)) r->flags &= NC_FLY_LEVEL | NC_FLY_REPEAT;",
              "if (flying(r)) r->flags &= NC_FLY_LEVEL;")
    tt = once(tt, "if (unresolved_only && !(r->flags & NC_OFF_UNKNOWN)) {",
              "if (!on && !(r->flags & (unresolved_only ? NC_OFF_UNKNOWN : NC_OFF_OWED | NC_OFF_UNKNOWN))) {")
    tt = once(tt, "(NC_OFF_UNKNOWN | NC_FLY_LEVEL | NC_FLY_REPEAT | NC_REJECTED)) | NC_PENDING;",
              "(NC_OFF_UNKNOWN | NC_FLY_LEVEL | NC_OFF_OWED | NC_REJECTED)) | NC_PENDING;")
    tt = once(tt, "        r->flags &= ~NC_OFF_UNKNOWN;\n        r->flags |= NC_HOP_OK;",
              "        r->flags &= ~NC_OFF_UNKNOWN;\n        if (!r->fly_on) r->flags &= ~NC_OFF_OWED;\n        r->flags |= NC_HOP_OK;")
    tt = once(tt, "if (nc.dst[i].state == TX_FAILED && !nc.dst[i].addr.group) {", """{
        nc_dst_t *r = &nc.dst[i];
        if (r->state != TX_FAILED) continue;
        /* Fresh motion may renew an unsent group ON after link recovery.
         * A submitted group command may already have reached its members. */
        if (r->addr.group && ((r->flags & NC_ON_SUBMITTED) ||
                            !(r->flags & NC_PENDING) || !nc_port_joined())) continue;""")
    tt = once(tt, "else { r->aps = aps; r->state = TX_FLY; r->due = now + 30000u; in_flight++; }",
              """else {
            if (nc.on) r->flags |= NC_OFF_OWED | NC_ON_SUBMITTED;
            r->aps = aps; r->state = TX_FLY; r->due = now + 30000u; in_flight++;
        }""")
    header.write_text(ht)
    transport.write_text(tt)


def apply(root):
    capacity(root)
    time_compact(root)
    parser_compact(root)
    tx_compact(root)
    clock_compact(root)
    overflow_admission(root)
