"""v0161: bounded recovery of an already joined but degraded parent link."""
import argparse
import hashlib
import json
from pathlib import Path

from native_release_overlay import once

POLICY = """
/* Do not scan for a single lost packet or on LQI alone. A persistently weak
 * measured parent with repeated poll failures, or a run of four unanswered
 * polls even without fresh APS traffic, is actionable. */
static inline bool zg_parent_recovery_due(zg_parent_policy_t *p, uint32_t now) {
    return (!p->proactive_count || now - p->last_proactive_ms >=
            (p->proactive_result == 3 ? 300000u : 3600000u)) &&
           (p->consecutive >= 4 ||
            zg_parent_count(&p->poll, now, ZG_PARENT_POLL_WINDOW_MS) >= 12 ||
            (zg_parent_fresh(p, now) && p->average < BSEED_PARENT_FLOOR_DEFAULT &&
             zg_parent_count(&p->poll, now, ZG_PARENT_POLL_WINDOW_MS) >= 6));
}
"""

SERVICE = """
/* Called only from the ordinary app pass, not an APS or MAC callback.
 * An accepted secure rejoin enters the existing single-owner backoff path.
 * A rejected request leaves the joined state alone. */
static void parent_recovery_service(void) {
    if (g_sensorAppCtx.linkDown || parent.address == ZG_PARENT_UNKNOWN ||
        zb_isDeviceFactoryNew() || !zb_isDeviceJoinedNwk() || app_rejoinBusy() ||
        g_sensorAppCtx.timerRejoinBackoffEvt || pendingRejoin ||
        !zg_parent_recovery_due(&parent, rtcMs) || !zg_parent_recovery_safe())
        return;
#ifdef ZCL_OTA
    if (zcl_attr_imageUpgradeStatus != 0) return;
#endif
    parent.last_proactive_ms = rtcMs;
    zg_parent_increment(&parent.proactive_count);
    parent.proactive_result = 4;
    parent.manual = false;
    parent.attempts = 0;
    parent_select();
    /* Do not leave a usable parent when the scan watchdog cannot be owned. */
    if (!parentWatchdog) {
        parent.proactive_result = 3;
        return;
    }
    app_saveNwkChannel();
    rj_step = 0;
#if !USE_BLE
    zb_rejoinSecModeSet(REJOIN_SECURITY);
#endif
    if (zb_rejoinReq(app_rejoinChannelMask(), g_bdbAttrs.scanDuration) != RET_OK) {
        parent.proactive_result = 3;
        zg_parent_restore();
        return;
    }
    g_sensorAppCtx.linkDown = 1;
    parent_accepted();
    rj_step = 1;
#if !USE_BLE
    rj_secMode = REJOIN_SECURITY;
#endif
    app_rejoinSchedule(rejoinBackoffTbl[0]);
}
"""


def policy_source(s):
    s = once(s, 'uint8_t reserved[3];\n    zg_parent_window_t poll, light;',
             'uint8_t consecutive, proactive_count, proactive_result;\n'
             '    uint32_t last_proactive_ms;\n    zg_parent_window_t poll, light;')
    return once(s, '\n#endif\n', POLICY + '\n#endif\n')


def runtime_source(s):
    s = once(s, 'bool prefer = parent.manual ||\n        zg_parent_prefer(&parent, parent.samples ? rf_lqi2cost(parent.average) : 0, rtcMs);',
             'bool prefer = parent.proactive_result != 4 && (parent.manual ||\n'
             '        zg_parent_prefer(&parent, parent.samples ? rf_lqi2cost(parent.average) : 0, rtcMs));')
    s = once(s, 'u16 address = zb_getParentShortAddr();',
             '''u16 address = zb_getParentShortAddr();
    if (parent.proactive_result == 4 || parent.proactive_result == 5)
        parent.proactive_result = parent.address == address ? 2 : 1;
    parent.consecutive = parent.poll_since_loss = parent.poll.count = 0;
    parent.light.count = 0;''')
    s = once(s, 'parent.address = ZG_PARENT_UNKNOWN;\n    parent.average',
             'parent.address = ZG_PARENT_UNKNOWN;\n    parent.consecutive = parent.poll_since_loss = parent.poll.count = 0;\n'
             '    if (parent.proactive_result == 4 || parent.proactive_result == 5) parent.proactive_result = 6;\n    parent.average')
    s = once(s, '''    if (!g_sensorAppCtx.linkDown && parent.address != ZG_PARENT_UNKNOWN &&
        confirm->status != MAC_SUCCESS && confirm->status != MAC_STA_NO_DATA)
        zg_parent_poll_failure(&parent, rtcMs);''',
             '''    if (g_sensorAppCtx.linkDown || parent.address == ZG_PARENT_UNKNOWN) return;
    if (confirm->status == MAC_STA_NO_ACK) {
        zg_parent_increment(&parent.consecutive);
        zg_parent_poll_failure(&parent, rtcMs);
    } else parent.consecutive = 0;''')
    return once(s, 'zg_parent_link[10] = parent.changes;',
                'zg_parent_link[10] = parent.changes;\n'
                '    zg_parent_link[11] = parent.proactive_count;\n'
                '    zg_parent_link[12] = parent.proactive_result;')


def scheduler_source(s):
    s = once(s, '    parent_select();\n    if (zb_rejoinReq',
             '    if (parent.proactive_result == 4) {\n'
             '        parent.proactive_result = 5;\n        parent.manual = true;\n    }\n'
             '    parent_select();\n    if (zb_rejoinReq')
    return once(s, 'void app_rejoinService(void) {',
                'bool zg_parent_recovery_safe(void);\n' + SERVICE +
                '\nvoid app_rejoinService(void) {\n    parent_recovery_service();')


def port_source(s):
    return once(s, 'void zg_parent_diagnostics(bool battery_ok);',
                '''void zg_parent_diagnostics(bool battery_ok);
bool zg_parent_recovery_safe(void) {
    return nc.battery_seen &&
        zg_parent_battery_ok(nc_port_battery(), nc_port_now() - nc.battery_sample_at) &&
        nc.phase == NC_IDLE && !nc_port_occupied() && !nc_tx_inflight() &&
        !nc_tx_delay() && !nc.clock.sending && !nc.clock.pending;
}''')


def apply(source, base_manifest):
    parent = json.loads(base_manifest.read_text())
    if (parent.get('build_id'), parent.get('file_version')) != ('3001-0160', '0x01603001'):
        raise ValueError('Expected the v0160 parent overlay manifest')
    hashes = parent['patched_source_sha256'].copy()
    for name, digest in hashes.items():
        if hashlib.sha256((source / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f'Unexpected v0160 source hash: {name}')
    transforms = {
        'parent_policy.h': policy_source,
        'parent_runtime.inc': runtime_source,
        'zb_appCb.c': scheduler_source,
        'nc_port_tlsr.c': port_source,
        'version_cfg.h': lambda s: once(s, '#define APP_BUILD\t\t\t\t0x60',
                                        '#define APP_BUILD\t\t\t\t0x61'),
    }
    changes = {f'src/{name}': transform((source / 'src' / name).read_text()).encode()
               for name, transform in transforms.items()}
    for name, body in changes.items():
        hashes[name] = hashlib.sha256(body).hexdigest()
        (source / name).write_bytes(body)
    print(json.dumps({'build_id': '3001-0161', 'file_version': '0x01613001',
                      'base_manifest_sha256': hashlib.sha256(base_manifest.read_bytes()).hexdigest(),
                      'patched_source_sha256': hashes}, sort_keys=True, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--base-manifest', type=Path, required=True)
    args = parser.parse_args()
    apply(args.source, args.base_manifest)
