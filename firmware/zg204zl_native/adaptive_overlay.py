"""Candidate-only pinned overlay; v0156 remains reproducible and untouched."""
import argparse
import hashlib
import json
from pathlib import Path

from startup_diagnostic import replace_once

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
    ht = h.read_text()
    ht = replace_once(ht, "    uint8_t cfg_attr[13], diag_attr[13];",
        """    uint8_t cfg_attr[13], diag_attr[13];
    uint32_t config_window;
    uint8_t config_window_seen, cfg_uncertain;
    uint8_t config_diag[10];""")
    ht = replace_once(ht, "void nc_cfg_export(void);",
        """void nc_cfg_export(void);
int nc_cfg_reconcile(void);
int nc_config_window(uint32_t now);
enum { CFG_NONE, CFG_PARSE, CFG_LUX, CFG_VOLTAGE, CFG_WRITE,
       CFG_READ, CFG_COMPARE, CFG_COMMITTED, CFG_DUPLICATE, CFG_RECONCILE };""")
    ct = cfg.read_text()
    start = ct.index("uint8_t nc_configure(")
    end = ct.index("void nc_diagnostics(", start)
    old = ct[start:end]
    if old.count("nc_port_nv_write") != 1 or old.count("nc_cfg_parse") != 1:
        raise ValueError("configuration source anchor changed")
    new = """/* A fixed 25 s fast-poll session, followed by a 5 s cooldown.
 * Unsigned elapsed time is safe across the RTC's 32-bit rollover. */
int nc_config_window(uint32_t now) {
    if (nc.config_window_seen && (uint32_t)(now - nc.config_window) < 30000u)
        return 0;
    nc.config_window = now;
    nc.config_window_seen = 1;
    return 1;
}

static void cfg_commit(const nc_cfg_t *candidate) {
    nc.cfg = *candidate; nc.cfg_present = 1; nc.cfg_uncertain = 0;
    nc_cfg_export();
    if (!(candidate->flags & NC_TIME)) nc.clock.pending = nc.clock.valid = 0;
    else nc.clock.refresh = nc_port_now();
}

static uint8_t cfg_result(uint8_t stage, uint8_t status) {
    nc.config_diag[2] = stage;
    nc.config_diag[3] = status;
    return status;
}

int nc_cfg_reconcile(void) {
    uint8_t raw[12];
    nc_cfg_t candidate;
    if (!nc.cfg_uncertain) return 1;
    if (!nc_port_nv_read(raw) || nc_cfg_parse(raw, 12, &candidate)) return 0;
    /* NV is the authority after an uncertain write; never rewrite on a read. */
    if (!nc.cfg_present || memcmp(raw, nc.cfg_attr + 1, 12)) cfg_commit(&candidate);
    else nc.cfg_uncertain = 0;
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
    if (nc.cfg_present && !memcmp(p, nc.cfg_attr + 1, 12))
        return cfg_result(CFG_DUPLICATE, NC_OK);
    if (nc_le16(nc.config_diag + 5) < 2200)
        return cfg_result(CFG_VOLTAGE, NC_FAILURE);
    /* A failed SDK write may have mutated flash too. Do not retry blindly. */
    nc.cfg_uncertain = 1;
    if (!nc_port_nv_write(p)) return cfg_result(CFG_WRITE, NC_HARDWARE_FAILURE);
    if (!nc_port_nv_read(readback)) return cfg_result(CFG_READ, NC_HARDWARE_FAILURE);
    if (memcmp(p, readback, 12)) return cfg_result(CFG_COMPARE, NC_HARDWARE_FAILURE);
    cfg_commit(&candidate);
    return cfg_result(CFG_COMMITTED, NC_OK);
}

"""
    ct = replace_once(ct, old, new)
    # A failed write with no previously valid record must not permanently
    # deadlock subsequent writes: allow boot to restore the known defaults.
    # Until then retain the uncertainty flag and require read/reboot.
    ct = replace_once(ct, "    nc.last_aps = nc.last_zcl = 0xff;",
        "    nc.config_diag[0] = 9; nc.config_diag[1] = 1;\\n    nc.last_aps = nc.last_zcl = 0xff;")
    pt = port.read_text()
    pt = replace_once(pt,
        "    if (m->indInfo.cluster_id == NC_CLUSTER) nc_diagnostics();",
        """    if (m->indInfo.cluster_id == NC_CLUSTER) {
        const u8 *f = m->asdu;
        /* Only secured coordinator-origin manufacturer-specific config reads
         * and writes may consume the candidate's awake budget. */
        if (m->asduLen >= 5 && UNICAST_MSG(m) &&
            m->indInfo.src_short_addr == 0 && m->indInfo.profile_id == HA_PROFILE_ID &&
            (m->indInfo.security_status & SECURITY_IN_NWKLAYER) &&
            (f[0] == 4 || f[0] == 0x14 || f[0] == 5 || f[0] == 0x15) &&
            nc_le16(f + 1) == NC_MANUFACTURER && f[4] == 0) {
            if (nc_config_window(nc_port_now())) app_fastPollWindow(25000);
            if (!(f[0] & 1)) nc_cfg_reconcile();
        }
        nc.config_diag[7] = nc.cfg_uncertain;
        nc.config_diag[8] = nc.config_window_seen &&
            (uint32_t)(nc_port_now() - nc.config_window) < 25000u;
        nc_diagnostics();
    }""")
    pt = replace_once(pt, "const zclAttrInfo_t nc_attrs[2] = {",
                      "const zclAttrInfo_t nc_attrs[3] = {")
    pt = replace_once(pt, "    {1, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, nc.diag_attr},",
        """    {1, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, nc.diag_attr},
    {2, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, nc.config_diag},""")
    pht = replace_once(ph.read_text(), "nc_attrs[2]", "nc_attrs[3]")
    return {h: ht, cfg: ct, port: pt, ph: pht}


def sources(root):
    version = root / "src/version_cfg.h"
    ep = root / "src/app_EpCfg.c"
    # Run only AFTER the pinned v0156 safe-switches overlay.
    return {
        version: replace_once(version.read_text(),
                             "#define APP_BUILD\t\t\t\t0x56",
                             "#define APP_BUILD\t\t\t\t0x57"),
        ep: replace_once(repair_onoff(ep.read_text()),
                         "{NC_CLUSTER, NC_MANUFACTURER, 2, nc_attrs",
                         "{NC_CLUSTER, NC_MANUFACTURER, 3, nc_attrs"),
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
    print(json.dumps({str(p.relative_to(args.source)): hashlib.sha256(
        data.encode()).hexdigest() for p, data in output.items()}, indent=2))
