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

def sources(root):
    version = root / "src/version_cfg.h"
    ep = root / "src/app_EpCfg.c"
    # Run only AFTER the pinned v0156 safe-switches overlay.
    return {
        version: replace_once(version.read_text(),
                             "#define APP_BUILD\t\t\t\t0x56",
                             "#define APP_BUILD\t\t\t\t0x57"),
        ep: repair_onoff(ep.read_text()),
    }

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    output = sources(args.source)
    for path, data in output.items():
        path.write_text(data)
    print(json.dumps({str(p.relative_to(args.source)): hashlib.sha256(
        data.encode()).hexdigest() for p, data in output.items()}, indent=2))
