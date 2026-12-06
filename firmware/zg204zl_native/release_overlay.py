"""Apply and record the v0158 release overlay over the pinned v0157 tree."""
import argparse
import hashlib
import json
from pathlib import Path

import adaptive_crc
import native_release_overlay
import sdk_release_overlay
import specialize_ota
from native_release_overlay import once


def scheduler_sources(source):
    source = once(source, 'static u32 pendingRejoinDelayMs;',
                  'extern u32 rtcMs;\nstatic u32 pendingRejoinDueMs;\nstatic bool pendingRejoin;')
    source = once(source, 'pendingRejoinDelayMs = 0;', 'pendingRejoin = false;', expected=3)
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
    outputs = sdk_release_overlay.sources(sdk)
    native_release_overlay.apply(source / 'src')
    app.write_text(scheduler)
    version.write_text(identity)
    for name, body in outputs.items():
        (sdk / name).write_bytes(body.encode())
    files = [app, version, source / 'src/app_cfg.h', *(source / 'src').glob('nc*.[ch]'),
             *(sdk / name for name in (*outputs, *specialize_ota.PINS, adaptive_crc.UTILITY))]
    hashes = {path.relative_to(source).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
              for path in sorted(files)}
    print(json.dumps({'build_id': '3001-0158', 'file_version': '0x01583001',
                      'patched_source_sha256': hashes}, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    apply(parser.parse_args().source)
