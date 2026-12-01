"""Candidate-only pinned overlay; v0156 remains reproducible and untouched."""
import argparse
import hashlib
import json
from pathlib import Path

from startup_diagnostic import replace_once, baseline
import timed_previous

def repair_onoff(text):
    start = text.index("void zcl_onoffConfig_save(int init) {")
    end = text.index("\n}\n#endif", start) + 2
    old = text[start:end]
    if old.count("nv_flashReadNew(") != 1 or old.count("nv_flashWriteNew(") != 1:
        raise ValueError("On/Off NV source anchor changed")
    new = """void zcl_onoffConfig_save(int init) {
    zcl_nv_onOff_t saved = {0, 0};
    int valid = nv_flashReadNew(1, NV_MODULE_APP, NV_ITEM_APP_ONOFF_CFG,
                     sizeof(saved), (u8 *)&saved) == NV_SUCC;
    valid = valid && saved.onOff <= 1 &&
            (saved.startUpOnOff <= 2 || saved.startUpOnOff == 0xff);
    if (init) {
        g_zcl_onOffAttrs.onOff = valid ? saved.onOff : ZCL_ONOFF_STATUS_ON;
        g_zcl_onOffAttrs.startUpOnOff = valid ? saved.startUpOnOff :
                                      ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON;
        return;
    }
    /* A failed read must never overwrite the requested current RAM state. */
    if (g_zcl_onOffAttrs.onOff > 1)
        g_zcl_onOffAttrs.onOff = ZCL_ONOFF_STATUS_ON;
    if (g_zcl_onOffAttrs.startUpOnOff > 2 &&
        g_zcl_onOffAttrs.startUpOnOff != 0xff)
        g_zcl_onOffAttrs.startUpOnOff = ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON;
    if (!valid || saved.onOff != g_zcl_onOffAttrs.onOff ||
        saved.startUpOnOff != g_zcl_onOffAttrs.startUpOnOff) {
        saved.onOff = g_zcl_onOffAttrs.onOff;
        saved.startUpOnOff = g_zcl_onOffAttrs.startUpOnOff;
        nv_flashWriteNew(1, NV_MODULE_APP, NV_ITEM_APP_ONOFF_CFG,
                         sizeof(saved), (u8 *)&saved);
    }
}"""
    return replace_once(text, old, new)


def native_sources(root):
    """Changes to the candidate C modules only, reused by hosted host tests."""
    h = root / "nc.h"
    cfg = root / "nc_cfg.c"
    port = root / "nc_port_tlsr.c"
    ph = root / "nc_port_tlsr.h"
    ctrl = root / "nc_ctrl.c"
    tx = root / "nc_tx.c"
    ht = h.read_text()
    ht = replace_once(ht, "    uint8_t cfg_attr[13], diag_attr[13];",
        """    uint8_t cfg_attr[13], diag_attr[13];
    uint32_t config_window, battery_sample_at, optional_window;
    uint8_t config_window_seen, cfg_uncertain, battery_seen, cfg_slot;
    uint8_t config_diag[15];""")
    ht = replace_once(ht, "#define NC_LUX 2",
        "#define NC_LUX 2\n#define NC_PREVIOUS 4\n#define NC_LIGHTING_BURST_SPENT 0x20")
    ht = replace_once(ht, "void nc_cfg_export(void);",
        """void nc_cfg_export(void);
int nc_cfg_reconcile(void);
int nc_config_window(uint32_t now);
int nc_optional_window(uint32_t now);
void nc_port_optional_poll(void);
void nc_port_lighting_poll(void);
void nc_lighting_burst_service(void);
int nc_config_request(uint16_t source, uint16_t profile, int unicast, int secured,
                      const uint8_t *frame, unsigned length);
uint32_t nc_normal_poll(uint32_t legacy_qs);
int nc_master_request(const uint8_t *frame, unsigned length);
void nc_battery_sample(void);
void nc_port_profile_apply(void);
int nc_port_nv_read_legacy(uint8_t raw[12]);
/* Candidate NV read: 1 valid bytes, 0 verified absent, -1 SDK error. */
enum { CFG_NONE, CFG_PARSE, CFG_LUX, CFG_VOLTAGE, CFG_WRITE,
       CFG_READ, CFG_COMPARE, CFG_COMMITTED, CFG_DUPLICATE, CFG_RECONCILE, CFG_STALE_VOLTAGE };""")
    ct = cfg.read_text()
    ct = replace_once(ct,
        "    if (p[0] != 1 || p[3] || (p[1] & ~(NC_TIME | NC_LUX))) return NC_INVALID_FIELD;\n"
        "    c.version = 1; c.flags = p[1]; c.level = p[2]; c.reserved = 0;",
        """    if (p[0] == 1) {
        if (p[3] || (p[1] & ~(NC_TIME | NC_LUX))) return NC_INVALID_FIELD;
    } else if (p[0] != 2 || p[3] > 3 || (p[1] & ~(NC_TIME | NC_LUX | NC_PREVIOUS)))
        return NC_INVALID_FIELD;
    c.version = p[0]; c.flags = p[1]; c.level = p[2]; c.reserved = p[3];""")
    # TLSR8258 and hosted x86 are little-endian; the config ABI is 12 bytes
    # with four single-byte fields followed by four aligned uint16_t values.
    ct = replace_once(ct,
        "c.version = p[0]; c.flags = p[1]; c.level = p[2]; c.reserved = p[3];\n"
        "    c.start = nc_le16(p + 4); c.end = nc_le16(p + 6);\n"
        "    c.fade_in = nc_le16(p + 8); c.fade_out = nc_le16(p + 10);",
        "memcpy(&c, p, sizeof(c));")
    ct = replace_once(ct,
        "p[0] = 12; p[1] = 1; p[2] = nc.cfg.flags; p[3] = nc.cfg.level; p[4] = 0;\n"
        "    nc_put16(p + 5, nc.cfg.start); nc_put16(p + 7, nc.cfg.end);\n"
        "    nc_put16(p + 9, nc.cfg.fade_in); nc_put16(p + 11, nc.cfg.fade_out);",
        "p[0] = 12; memcpy(p + 1, &nc.cfg, sizeof(nc.cfg));")
    ht = replace_once(ht,
        "typedef char nc_config_is_12_bytes[(sizeof(nc_cfg_t) == 12) ? 1 : -1];",
        """typedef char nc_config_is_12_bytes[(sizeof(nc_cfg_t) == 12 &&
    __builtin_offsetof(nc_cfg_t, start) == 4 &&
    __builtin_offsetof(nc_cfg_t, fade_out) == 10) ? 1 : -1];""")
    ct = replace_once(ct, "void nc_init(void) {\n    uint8_t raw[12];",
        """static int cfg_load(nc_cfg_t *out) {
    uint8_t raw[12];
    int result = nc_port_nv_read(raw);
    if (result < 0) return result;
    if (result) nc.cfg_slot = 1;
    else {
        /* Do not silently downgrade a previously known candidate record. */
        if (nc.cfg_slot) return -1;
        result = nc_port_nv_read_legacy(raw);
    }
    if (result == 1 && ((!nc.cfg_slot && raw[0] != 1) ||
                         nc_cfg_parse(raw, 12, out))) return -1;
    return result;
}

void nc_init(void) {
    int result;""")
    ct = replace_once(ct,
        "    if (nc_port_nv_read(raw) && nc_cfg_parse(raw, 12, &nc.cfg) == NC_OK)\n"
        "        nc.cfg_present = 1;",
        """    result = cfg_load(&nc.cfg);
    nc.cfg_present = result == 1;
    nc.cfg_uncertain = result < 0;
    nc_port_profile_apply();""")
    start = ct.index("uint8_t nc_configure(")
    end = ct.index("void nc_diagnostics(", start)
    old = ct[start:end]
    if old.count("nc_port_nv_write") != 1 or old.count("nc_cfg_parse") != 1:
        raise ValueError("configuration source anchor changed")
    new = """/* A fixed 25 s fast-poll session, followed by a 35 s cooldown.
 * Unsigned elapsed time is safe across the RTC's 32-bit rollover. */
int nc_config_window(uint32_t now) {
    if ((nc.config_window_seen & 1) && (uint32_t)(now - nc.config_window) < 60000u)
        return 0;
    nc.config_window = now;
    nc.config_window_seen |= 1;
    return 1;
}

/* Motion/join use a separate budget, never consume the config allowance.
 * Low/stale voltage constrains optional wakeups, not essential traffic. */
int nc_optional_window(uint32_t now) {
    if (!nc_port_joined() || !nc.battery_seen || now - nc.battery_sample_at > 120000u ||
        nc_port_battery() < 2200) return 0;
    if ((nc.config_window_seen & 2) && now - nc.optional_window < 60000u) return 0;
    nc.optional_window = now;
    nc.config_window_seen |= 2;
    return 1;
}

uint32_t nc_normal_poll(uint32_t legacy_qs) {
    if (nc.cfg.reserved == 1) return 80;
    if (nc.cfg.reserved == 2) return 20;
    if (nc.cfg.reserved == 3) return 12;
    return legacy_qs;
}

void nc_battery_sample(void) {
    nc.battery_sample_at = nc_port_now();
    nc.battery_seen = 1;
}

int nc_config_request(uint16_t source, uint16_t profile, int unicast, int secured,
                      const uint8_t *f, unsigned n) {
    unsigned i;
    nc_cfg_t candidate;
    if (source || profile != 0x0104 || !unicast || !secured || n < 5 ||
        (f[0] != 4 && f[0] != 0x14 && f[0] != 5 && f[0] != 0x15) ||
        nc_le16(f + 1) != NC_MANUFACTURER || f[4]) return 0;
    if (f[0] & 1) return nc_cfg_parse(f + 5, n - 5, &candidate) == NC_OK;
    if (n < 7 || ((n - 5) & 1)) return 0;
    /* Only reads containing the config attribute start an awake session. */
    for (i = 5; i < n; i += 2) if (!nc_le16(f + i)) return 1;
    return 0;
}

int nc_master_request(const uint8_t *f, unsigned n) {
    unsigned i;
    if (n < 3) return 0;
    if ((f[0] == 1 || f[0] == 0x11) && n == 3 && f[2] <= 1) return 1;
    if ((f[0] != 0 && f[0] != 0x10) || f[2] || n < 5 || ((n - 3) & 1))
        return 0;
    for (i = 3; i < n; i += 2) if (!nc_le16(f + i)) return 1;
    return 0;
}

static void cfg_commit(const nc_cfg_t *candidate) {
    int profile_changed = nc.cfg.reserved != candidate->reserved;
    nc.cfg = *candidate; nc.cfg_present = 1; nc.cfg_uncertain = 0;
    nc_cfg_export();
    if (profile_changed) nc_port_profile_apply();
    if (!(candidate->flags & NC_TIME)) nc.clock.pending = nc.clock.valid = 0;
    else nc.clock.refresh = nc_port_now();
}

static uint8_t cfg_result(uint8_t stage, uint8_t status) {
    nc.config_diag[2] = stage;
    nc.config_diag[3] = status;
    return status;
}

int nc_cfg_reconcile(void) {
    nc_cfg_t candidate;
    int result;
    if (!nc.cfg_uncertain) return 1;
    result = cfg_load(&candidate);
    if (result < 0 || (!result && nc.cfg_present)) return 0;
    /* NV is the authority after an uncertain write; never rewrite on a read. */
    if (result && (!nc.cfg_present || memcmp(&candidate, &nc.cfg, sizeof(candidate))))
        cfg_commit(&candidate);
    nc.cfg_uncertain = 0;
    return 1;
}

uint8_t nc_configure(const uint8_t *p, unsigned n) {
    nc_cfg_t candidate;
    uint8_t readback[12], status = nc_cfg_parse(p, n, &candidate);
    nc.config_diag[4]++; /* correlation modulo 256 */
    nc_put16(nc.config_diag + 5, nc_port_battery());
    if (status) return cfg_result(CFG_PARSE, status);
    if ((candidate.flags & NC_LUX) && nc_port_lux_target() == 0xffff)
        return cfg_result(CFG_LUX, NC_INVALID_VALUE);
    if (!nc_cfg_reconcile()) return cfg_result(CFG_RECONCILE, NC_HARDWARE_FAILURE);
    if (nc.cfg.version == 2 && candidate.version == 1)
        return cfg_result(CFG_PARSE, NC_INVALID_FIELD);
    if (nc.cfg_present && !memcmp(p, nc.cfg_attr + 1, 12))
        return cfg_result(CFG_DUPLICATE, NC_OK);
    if (!nc.battery_seen || nc_port_now() - nc.battery_sample_at > 120000u)
        return cfg_result(CFG_STALE_VOLTAGE, NC_FAILURE);
    if (nc_le16(nc.config_diag + 5) < 2200)
        return cfg_result(CFG_VOLTAGE, NC_FAILURE);
    /* A failed SDK write may have mutated flash too. Do not retry blindly. */
    nc.cfg_uncertain = 1;
    if (!nc_port_nv_write(p)) return cfg_result(CFG_WRITE, NC_HARDWARE_FAILURE);
    if (nc_port_nv_read(readback) != 1) return cfg_result(CFG_READ, NC_HARDWARE_FAILURE);
    if (memcmp(p, readback, 12)) return cfg_result(CFG_COMPARE, NC_HARDWARE_FAILURE);
    nc.cfg_slot = 1;
    cfg_commit(&candidate);
    return cfg_result(CFG_COMMITTED, NC_OK);
}

"""
    ct = replace_once(ct, old, new)
    # A failed write with no previously valid record must not permanently
    # deadlock subsequent writes: allow boot to restore the known defaults.
    # Until then retain the uncertainty flag and require read/reboot.
    ct = replace_once(ct, "    nc.last_aps = nc.last_zcl = 0xff;",
        "    nc.config_diag[0] = 14; nc.config_diag[1] = 1;\n    nc.last_aps = nc.last_zcl = 0xff;")
    ct = replace_once(ct,
        "if (nc.cfg_present && (nc.dst[i].caps & NC_LEVEL)) level++;",
        "if (nc.cfg_present && !(nc.cfg.flags & NC_PREVIOUS) && (nc.dst[i].caps & NC_LEVEL)) level++;")
    pt = port.read_text()
    pt = replace_once(pt,
        "return nv_flashReadNew(1, NV_MODULE_APP, NV_ITEM_APP_NATIVE_CFG, 12, raw) == NV_SUCC;",
        """return cfg_read_item(NV_ITEM_APP_NATIVE_CFG_V2, raw);
}
int nc_port_nv_read_legacy(uint8_t raw[12]) {
    return cfg_read_item(NV_ITEM_APP_NATIVE_CFG, raw);""")
    pt = replace_once(pt, "int nc_port_nv_read(uint8_t raw[12]) {",
        """static int cfg_read_item(u8 item, uint8_t raw[12]) {
    nv_sts_t status = nv_flashReadNew(1, NV_MODULE_APP, item, 12, raw);
    nc.config_diag[14] = status;
    return status == NV_SUCC ? 1 : status == NV_ITEM_NOT_FOUND ? 0 : -1;
}
int nc_port_nv_read(uint8_t raw[12]) {""")
    pt = replace_once(pt,
        "return nv_flashWriteNew(1, NV_MODULE_APP, NV_ITEM_APP_NATIVE_CFG, 12, (u8 *)raw) == NV_SUCC;",
        """nv_sts_t status = nv_flashWriteNew(1, NV_MODULE_APP, NV_ITEM_APP_NATIVE_CFG_V2, 12, (u8 *)raw);
    nc.config_diag[14] = status;
    return status == NV_SUCC;""")
    pt = replace_once(pt, "void nc_port_fast_poll(void) { app_fastPollWindow(3000); }",
        """void nc_port_fast_poll(void) { app_fastPollWindow(3000); }
void nc_port_optional_poll(void) {
    if (nc_optional_window(nc_port_now())) app_fastPollWindow(3000);
}
void nc_port_lighting_poll(void) { app_pollRateApply(); }
void nc_port_profile_apply(void) {
    g_zcl_pollCtrlAttrs.longPollInterval =
        nc_normal_poll((u32)g_zcl_illuminanceAttrs.cfg.measureInterval * 4);
    app_pollRateApply();
}""")
    pt = replace_once(pt,
        "    if (m->indInfo.cluster_id == NC_CLUSTER) nc_diagnostics();",
        """    if (m->indInfo.cluster_id == NC_CLUSTER) {
        const u8 *f = m->asdu;
        /* Only secured coordinator-origin manufacturer-specific config reads
         * and writes may consume the candidate's awake budget. */
        int authorized = UNICAST_MSG(m) && !m->indInfo.src_short_addr &&
            m->indInfo.profile_id == HA_PROFILE_ID &&
            (m->indInfo.security_status & SECURITY_IN_NWKLAYER);
        /* Do not disclose manufacturer-specific configuration on other reads. */
        if (!authorized && m->asduLen && !(f[0] & 3)) {
            ev_buf_free(message); return;
        }
        if (nc_config_request(m->indInfo.src_short_addr, m->indInfo.profile_id,
                UNICAST_MSG(m), authorized, f, m->asduLen)) {
            if (nc_config_window(nc_port_now())) app_fastPollWindow(25000);
            if (!(f[0] & 1)) nc_cfg_reconcile();
        }
        {
            uint32_t now = nc_port_now(), age = (now - nc.battery_sample_at) / 1000u;
            nc.config_diag[7] = nc.cfg_uncertain;
            nc.config_diag[8] = ((nc.config_window_seen & 1) && now - nc.config_window < 25000u) |
                ((nc.config_window_seen & 8) ? 2 : 0) |
                ((nc.config_window_seen & 16) ? 4 : 0);
            nc.config_diag[9] = g_zcl_pollCtrlAttrs.longPollInterval >> 2;
            nc.config_diag[10] = nc.cfg.reserved;
            nc_put16(nc.config_diag + 11, !nc.battery_seen ? 65535 : age > 65534 ? 65534 : (uint16_t)age);
        }
        nc.config_diag[13] = (nc.cfg.flags & NC_PREVIOUS_TIMED) ? 2 : !!(nc.cfg.flags & NC_PREVIOUS);
        nc_diagnostics();
    } else if (m->indInfo.cluster_id == 6 && UNICAST_MSG(m) &&
               !m->indInfo.src_short_addr && m->indInfo.profile_id == HA_PROFILE_ID &&
               (m->indInfo.security_status & SECURITY_IN_NWKLAYER) &&
               nc_master_request(m->asdu, m->asduLen) && nc_config_window(nc_port_now())) {
        app_fastPollWindow(25000);
    }""")
    pt = replace_once(pt, "native_timer = 0; return -1;",
        "native_timer = 0; last_timer_attempt = 0xffffffffu; return -1;")
    pt = replace_once(pt, "if (native_timer && native_timer->timeout <= delay) return;",
        "if (native_timer && (nc_due(rtcMs, last_timer_attempt) || last_timer_attempt - rtcMs <= delay)) return;")
    pt = replace_once(pt, "last_timer_attempt = native_timer ? 0xffffffffu : second;",
        "last_timer_attempt = native_timer ? rtcMs + delay : second;")
    pt = replace_once(pt, "if (native_timer) TL_ZB_TIMER_CANCEL(&native_timer);\n        return;",
        "if (native_timer) { TL_ZB_TIMER_CANCEL(&native_timer); last_timer_attempt = 0xffffffffu; }\n        return;")
    pt = replace_once(pt, "const zclAttrInfo_t nc_attrs[2] = {",
                      "const zclAttrInfo_t nc_attrs[3] = {")
    pt = replace_once(pt, "    {1, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, nc.diag_attr},",
        """    {1, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, nc.diag_attr},
    {2, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, nc.config_diag},""")
    pht = replace_once(ph.read_text(), "nc_attrs[2]", "nc_attrs[3]")
    # Previous target-owned mode is deliberately experimental. It sends only
    # standard On/Off, never a fabricated or cached brightness. Actual fades
    # remain the target's responsibility; per-sensor fade parity is not claimed.
    control = replace_once(ctrl.read_text(), "nc.cycle_native = nc.cfg_present;",
        "nc.cycle_native = nc.cfg_present ? ((nc.cfg.flags & NC_PREVIOUS) ? 2 : 1) : 0;")
    control = replace_once(control, "    if (!nc_port_master()) return NC_MASTER_OFF;",
        "    if (nc.cfg_uncertain && !nc.cfg_present) return NC_CONFIG_UNCERTAIN;\n"
        "    if (!nc_port_master()) return NC_MASTER_OFF;")
    control = replace_once(control, "    if (nc.reason == NC_ADMIT) {",
        "    if (nc.reason == NC_ADMIT) {\n        nc_port_optional_poll();")
    control = replace_once(control, "    nc_tx_scan();\n    nc_tx_service();",
        """    if (nc_port_joined()) {
        if (!(nc.config_window_seen & 4)) {
            nc.config_window_seen |= 4;
            nc_port_optional_poll();
        }
    } else nc.config_window_seen &= ~4;
    nc_tx_scan();
    nc_tx_service();""")
    ht = replace_once(ht, "NC_RESUMED, NC_NO_BINDING };", "NC_RESUMED, NC_NO_BINDING, NC_CONFIG_UNCERTAIN };")
    transport = replace_once(tx.read_text(),
        "(nc.want_native && (r->caps & NC_LEVEL))",
        "(nc.want_native == 1 && (r->caps & NC_LEVEL))")
    transport = replace_once(transport, "nc.want_native = !!native;", "nc.want_native = native;")
    transport = replace_once(transport, "    nc.generation++;",
        "    nc.generation++;\n    nc.config_window_seen &= ~NC_LIGHTING_BURST_SPENT;")
    transport = replace_once(transport, "        nc.born = nc_port_now(); nc.fade_end = nc.born + (uint32_t)nc.fade_in * 100u;",
        "        nc.config_window_seen |= NC_LIGHTING_BURST_SPENT;\n"
        "        nc.born = nc_port_now(); nc.fade_end = nc.born + (uint32_t)nc.fade_in * 100u;")
    transport = replace_once(transport, "if (native && r->addr.group", "if (native == 1 && r->addr.group")
    transport = replace_once(transport, "level = nc.want_native &&", "level = nc.want_native == 1 &&")
    transport = replace_once(transport,
        "        if (!(r->caps & 3)) continue;\n        if (unresolved_only",
        """        if (!(r->caps & 3)) continue;
        if (!eligible(r)) {
            /* Preserve uncertainty from a prior mode, but never start a new
             * unsupported transmission or mark an unsent OFF as unresolved. */
            r->flags &= ~(NC_PENDING | NC_REPEAT);
            continue;
        }
        if (unresolved_only""")
    output = {h: ht, cfg: ct, port: pt, ph: pht, ctrl: control, tx: transport}
    host = root.parent / "host/nc_port_host.c"
    if host.exists():
        host_text = replace_once(host.read_text(), "lux_target = 13000; battery = 3000; nc_init();",
                                 "lux_target = 13000; battery = 3000; nc_init(); nc_battery_sample();")
        host_text = replace_once(host_text, "void host_battery(uint16_t value) { battery = value; }",
                                 "void host_battery(uint16_t value) { battery = value; nc_battery_sample(); }")
        host_text = replace_once(host_text, "void host_advance(uint32_t ms) { now += ms; }",
                                 "void host_advance(uint32_t ms) { now += ms; nc_battery_sample(); }")
        host_text = replace_once(host_text, "void host_time(uint32_t ms) { now = ms; }",
                                 "void host_time(uint32_t ms) { now = ms; nc_battery_sample(); }")
        host_text += "\nvoid host_stale_time(uint32_t ms) { now = ms; }\n"
        host_text += "\nvoid nc_port_profile_apply(void) {}\n"
        # Host native fast-poll counters represent essential Time/Level requests.
        host_text = replace_once(host_text, "static unsigned count, nv_writes, lux_reads, fast_polls;",
                                 "static unsigned count, nv_writes, lux_reads, fast_polls, optional_polls;")
        host_text = replace_once(host_text, "now = count = nv_writes = lux_reads = fast_polls = arm_delay = 0;",
                                 "now = count = nv_writes = lux_reads = fast_polls = optional_polls = arm_delay = 0;")
        host_text += "void nc_port_optional_poll(void) { if (nc_optional_window(now)) optional_polls++; }\n"
        host_text += "unsigned host_optional_polls(void) { return optional_polls; }\n"
        host_text += "static uint8_t legacy[12], legacy_present;\n"
        host_text += "void host_legacy(const uint8_t *raw) { memcpy(legacy, raw, 12); legacy_present=1; }\n"
        host_text += "int nc_port_nv_read_legacy(uint8_t raw[12]) { if (!legacy_present) return 0; memcpy(raw,legacy,12); return 1; }\n"
        host_text = replace_once(host_text, "static uint8_t nv[12], nv_present, nv_failure, read_failure;",
                                 "static uint8_t nv[12], nv_present, nv_failure, read_failure, legacy[12], legacy_present;")
        host_text = replace_once(host_text, "static uint8_t legacy[12], legacy_present;\n", "")
        host_text = replace_once(host_text, "nv_present = nv_failure = read_failure = seq = counter = 0;",
                                 "legacy_present = nv_present = nv_failure = read_failure = seq = counter = 0;")
        host_text = replace_once(host_text, "if (!nv_present || read_failure) return 0;",
                                 "if (read_failure) return -1; if (!nv_present) return 0;")
        host_text += "void nc_port_lighting_poll(void) {}\n"
        host_text += "unsigned host_lighting_poll(void) { return nc.config_window_seen & 8 ? 250 : nc.config_window_seen & 16 ? 1000 : 0; }\n"
        output[host] = host_text
    return timed_previous.apply(root, output)


def poll_owner(text):
    # A new request must compare the remaining window, including across RTC wrap.
    text = replace_once(text, '#include "tl_common.h"', '#include "tl_common.h"\n#include "nc.h"')
    text = replace_once(text, "static ev_timer_event_t *timerFastPollEvt;",
        "static ev_timer_event_t *timerFastPollEvt;\nstatic u32 fastPollUntil;\nextern u32 rtcMs;")
    text = replace_once(text, "if(timerFastPollEvt->timeout >= ms)",
        "if((s32)(fastPollUntil - rtcMs) >= (s32)ms)")
    text = replace_once(text, "timerFastPollEvt = TL_ZB_TIMER_SCHEDULE(app_fastPollTimerCb, NULL, ms);",
        "timerFastPollEvt = TL_ZB_TIMER_SCHEDULE(app_fastPollTimerCb, NULL, ms);\n\tfastPollUntil = timerFastPollEvt ? rtcMs + ms : 0;")
    return replace_once(text, "\tif(timerFastPollEvt)\n\t\trate = 1000;",
        "\tif(nc.config_window_seen & 8)\n\t\trate = 250;\n\telse if((nc.config_window_seen & 16) || timerFastPollEvt)\n\t\trate = 1000;")


def poll_callbacks(text):
    text = replace_once(text,
        "g_zcl_pollCtrlAttrs.longPollInterval = measureInterval << 2;",
        "g_zcl_pollCtrlAttrs.longPollInterval = nc_normal_poll(measureInterval << 2);")
    text = replace_once(text,
        "return test_set_measure_longpoll_interval(pCmd->newLongPollInterval >> 2);",
        """/* Native selected profiles do not alter acquisition cadence. */
    if (nc.cfg.reserved)
        return pCmd->newLongPollInterval == g_zcl_pollCtrlAttrs.longPollInterval ?
            ZCL_STA_SUCCESS : ZCL_STA_INVALID_VALUE;
    return test_set_measure_longpoll_interval(pCmd->newLongPollInterval >> 2);""")
    # The SDK invokes this hook even when a write to read-only LongPollInterval fails.
    text = replace_once(text,
        """ else if(attr[i].attrID == ZCL_ATTRID_LONG_POLL_INTERVAL) {
\t\t\t\ttest_set_measure_longpoll_interval(g_zcl_pollCtrlAttrs.longPollInterval >> 2);
#if ZCL_THERMOSTAT_UI_CFG
\t\t\t\tzcl_thermostatConfig_save(0);
#elif defined(ZCL_ILLUMINANCE_LEVEL_SENSING)
\t\t\t\tzcl_illuminanceConfig_save(0);
#endif
\t\t\t}""", "")
    return replace_once(text,
        "zb_setPollRate(pPollCtrlAttr->shortPollInterval * POLL_RATE_QUARTERSECONDS);",
        "app_pollRateApply();")


def sources(root):
    version = root / "src/version_cfg.h"
    ep = root / "src/app_EpCfg.c"
    app_cfg = root / "src/app_cfg.h"
    cb = root / "src/zcl_appCb.c"
    battery = root / "src/battery.c"
    zcb = root / "src/zb_appCb.c"
    if baseline.git_blob_sha(battery.read_bytes()) != "a33788beff6f8aac8bcfa568f24d73c2f7ff5cb4":
        raise ValueError("Battery source pin changed")
    batt = replace_once(battery.read_text(), '#include "battery.h"', '#include "battery.h"\n#include "nc.h"')
    batt = replace_once(batt, "measured_battery.mv = get_adc_mv(0);",
                         "measured_battery.mv = get_adc_mv(0);\n\tnc_battery_sample();")
    # Run only AFTER the pinned v0156 safe-switches overlay.
    return {
        version: replace_once(version.read_text(),
                             "#define APP_BUILD\t\t\t\t0x56",
                             "#define APP_BUILD\t\t\t\t0x57"),
        ep: replace_once(repair_onoff(ep.read_text()),
                         "{NC_CLUSTER, NC_MANUFACTURER, 2, nc_attrs",
                         "{NC_CLUSTER, NC_MANUFACTURER, 3, nc_attrs"),
        app_cfg: replace_once(app_cfg.read_text(), "NV_ITEM_APP_NATIVE_CFG\n",
                              "NV_ITEM_APP_NATIVE_CFG,\n\tNV_ITEM_APP_NATIVE_CFG_V2\n"),
        cb: poll_callbacks(cb.read_text()),
        battery: batt,
        zcb: poll_owner(zcb.read_text()),
        **native_sources(root / "src"),
    }

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--native-only", action="store_true")
    args = parser.parse_args()
    output = native_sources(args.source) if args.native_only else sources(args.source)
    for path, data in output.items():
        path.write_text(data)
    print(json.dumps({str(p.relative_to(args.source.parent if args.native_only else args.source)): hashlib.sha256(
        data.encode()).hexdigest() for p, data in output.items()}, indent=2))
