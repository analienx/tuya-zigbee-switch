"""Apply the v0158 candidate over the pinned v0157 application and SDK."""
import argparse
import json
from pathlib import Path

import footprint_experiment
import sdk_footprint_experiment
from footprint_experiment import once


def scheduler_sources(source):
    source = once(source, 'static u32 pendingRejoinDelayMs;',
                  'extern u32 rtcMs;\nstatic u32 pendingRejoinDueMs;\nstatic bool pendingRejoin;')
    source = source.replace('pendingRejoinDelayMs = 0;', 'pendingRejoin = false;')
    source = once(source, '|| pendingRejoinDelayMs)', '|| pendingRejoin)')
    source = once(source, '        pendingRejoinDelayMs = first_ms;',
                  '        pendingRejoin = true;\n        pendingRejoinDueMs = rtcMs + first_ms;')
    source = once(source, 'if (!pendingRejoinDelayMs)', 'if (!pendingRejoin)')
    source = once(source, '    u32 delay = pendingRejoinDelayMs;',
                  '    s32 remaining = (s32)(pendingRejoinDueMs - rtcMs);')
    source = once(source, '    app_rejoinSchedule(delay);',
                  '    app_rejoinSchedule(remaining > 0 ? (u32)remaining : 1);')
    source = once(source, '''    else
        app_rejoinSchedule(100);
    /* Crucially, do not reset rj_step or security/channel progression. */''', '''    else if (pendingRejoin) {
        if ((s32)(pendingRejoinDueMs - rtcMs) > 100)
            pendingRejoinDueMs = rtcMs + 100;
        motionRetryReady = false;
    } else
        app_rejoinSchedule(100);
    /* Crucially, do not reset rj_step or security/channel progression. */''')
    return source


def apply(source):
    app = source / 'src/zb_appCb.c'
    version = source / 'src/version_cfg.h'
    original = (Path(__file__).resolve().parent.parent / 'zg204zl_reliability/recovery.inc').read_text()
    scheduler = once(app.read_text(), original, scheduler_sources(original))
    identity = once(version.read_text(), '#define APP_BUILD\t\t\t\t0x57',
                    '#define APP_BUILD\t\t\t\t0x58')
    sdk = source / 'SDK_z'
    outputs = sdk_footprint_experiment.sources(sdk, 'sdk-recovery')
    footprint_experiment.apply(source / 'src', footprint_experiment.RECOVERY_PROFILE)
    app.write_text(scheduler)
    version.write_text(identity)
    for name, body in outputs.items():
        (sdk / name).write_bytes(body.encode())
    print(json.dumps({'build_id': '3001-0158', 'file_version': '0x01583001',
                      'scheduler': 'elapsed deadline retained under timer pool pressure'}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    apply(parser.parse_args().source)
