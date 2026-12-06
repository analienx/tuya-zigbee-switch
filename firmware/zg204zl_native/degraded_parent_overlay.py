"""v0161: bounded recovery of an already joined but degraded parent link."""
import argparse
import hashlib
import json
from pathlib import Path

from native_release_overlay import once
import ota_wire_compact

POLICY = """
/* The pinned SDK escalates after five consecutive NO_ACKs. Four is
 * intentional; sporadic failures require fresh weak LQI evidence. */
static inline bool zg_parent_recovery_due(zg_parent_policy_t *p, uint32_t now) {
    return (!p->proactive_count || now - p->last_proactive_ms >=
            (p->proactive_result == 3 ? 300000u : 21600000u)) &&
           (p->consecutive >= 4 ||
            (p->average < BSEED_PARENT_FLOOR_DEFAULT && zg_parent_fresh(p, now) &&
             zg_parent_count(&p->poll, now, ZG_PARENT_POLL_WINDOW_MS) >= 6));
}
"""

SERVICE = """
/* Reuse the ordinary scheduler's complete request/rollback path. No new
 * timer, and never retry a refused joined-state request as an outage
 * unless the SDK actually cleared its joined bit. */
static void parent_recovery_service(void) {
    if (pendingRejoin || g_sensorAppCtx.timerRejoinBackoffEvt ||
        !zg_parent_recovery_due(&parent, rtcMs) || !zg_parent_recovery_safe() ||
        app_rejoinBusy())
        return;
#ifdef ZCL_OTA
    if (zcl_attr_imageUpgradeStatus != 0) return;
#endif
    parent.last_proactive_ms = rtcMs;
    zg_parent_increment(&parent.proactive_count);
    parent.proactive_result = 4;
    parent.attempts = rj_step = 0;
#if !USE_BLE
    rj_secMode = REJOIN_SECURITY;
#endif
    /* The callback handles the first request with the joined bit intact. */
    s32 delay = sensorDevice_rejoinBackoff(NULL);
    if (delay > 0) app_rejoinSchedule((u32)delay);
}
"""


def policy_source(s):
    s = once(s, 'uint8_t reserved[3];\n    zg_parent_window_t poll, light;',
             'uint8_t consecutive, proactive_count, proactive_result;\n'
             '    uint32_t last_proactive_ms;\n    zg_parent_window_t poll, light;')
    for name in ('zg_parent_count', 'zg_parent_fresh', 'zg_parent_increment'):
        s = s.replace('static inline uint8_t ' + name, 'static __attribute__((noinline)) uint8_t ' + name)
        s = s.replace('static inline bool ' + name, 'static __attribute__((noinline)) bool ' + name)
        s = s.replace('static inline void ' + name, 'static __attribute__((noinline)) void ' + name)
    return once(s, '\n#endif\n', POLICY + '\n#endif\n')


def runtime_source(s):
    s = once(s, 'bool prefer = parent.manual ||\n        zg_parent_prefer(&parent, parent.samples ? rf_lqi2cost(parent.average) : 0, rtcMs);',
             'bool prefer = parent.proactive_result != 4 && (parent.manual ||\n'
             '        zg_parent_prefer(&parent, parent.samples ? rf_lqi2cost(parent.average) : 0, rtcMs));')
    s = once(s, 'u8 floor = zg_parent_floor(prefer, parent.attempts);\n    if (!prefer) {',
             'u8 floor = parent.proactive_result == 5 && parent.manual ? 0 : zg_parent_floor(prefer, parent.attempts);\n'
             '    if (!prefer || floor != BSEED_PARENT_FLOOR_DEFAULT) {')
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
    s = once(s, 'parentLastFloor ? parentLastFloor : BSEED_PARENT_FLOOR_DEFAULT',
             'parentLastFloor')
    s = once(s, 'static u8 parentLastFloor;', 'static u8 parentLastFloor = BSEED_PARENT_FLOOR_DEFAULT;')
    return once(s, 'zg_parent_link[10] = parent.changes;',
                'zg_parent_link[10] = parent.changes;\n'
                '    zg_parent_link[11] = parent.proactive_count;\n'
                '    zg_parent_link[12] = parent.proactive_result;')


TIMER_MEMBER = 'g_sensorAppCtx.timerRejoinBackoffEvt'
TIMER_OWNER = 'rejoinBackoffTimer'


def aligned_timer_source(s):
    # The complete v0160 application owns this handle in zb_appCb.c.
    # Retain the original app_ctx_t layout, including its now-unused member.
    # A standalone pointer avoids unaligned packed-member loads/stores.
    s = once(s, 'static u8 rj_step;',
             'static ev_timer_event_t *rejoinBackoffTimer __attribute__((aligned(4)));\n'
             'static u8 rj_step;')
    return s.replace(TIMER_MEMBER, TIMER_OWNER)


def scheduler_source(s):
    s = once(s, '    (void)arg;\n    if (zb_isDeviceFactoryNew() || !g_sensorAppCtx.linkDown) {',
             '    (void)arg;\n    bool proactive = parent.proactive_result == 4 && !parent.attempts && !g_sensorAppCtx.linkDown;\n'
             '    if (zb_isDeviceFactoryNew() || (!g_sensorAppCtx.linkDown && !proactive)) {',
             expected=1)
    s = once(s, '    parent_select();\n    if (zb_rejoinReq(app_rejoinChannelMask(), g_bdbAttrs.scanDuration) != RET_OK) {\n'
             '        zg_parent_restore();\n        return app_rejoinDefer();\n    }\n    parent_accepted();',
             """    if (parent.proactive_result == 4 && !proactive) {
        parent.proactive_result = 5;
        parent.manual = true;
    }
    parent_select();
    /* A non-default floor needs an owned watchdog. Do not start a strong
     * request without one. A refused fallback keeps its relaxed policy. */
    if ((proactive || (parent.proactive_result == 5 && parent.manual)) && !parentWatchdog) {
        if (proactive) parent.proactive_result = 3;
        return proactive ? -1 : app_rejoinDefer();
    }
    if (zb_rejoinReq(app_rejoinChannelMask(), g_bdbAttrs.scanDuration) != RET_OK) {
        zg_parent_restore();
        if (proactive) {
            if (zb_isDeviceJoinedNwk()) {
                parent.proactive_result = 3;
                return -1;
            }
            g_sensorAppCtx.linkDown = true; /* next timer selects fallback */
        }
        return app_rejoinDefer();
    }
    if (proactive) g_sensorAppCtx.linkDown = true;
    parent_accepted();""")
    s = once(s, '    rj_secMode = !rj_secMode;',
             '    if (!proactive) rj_secMode = !rj_secMode;')
    s = once(s, 'void app_rejoinService(void) {',
             'bool zg_parent_recovery_safe(void);\n' + SERVICE +
             '\nvoid app_rejoinService(void) {\n    parent_recovery_service();')
    return aligned_timer_source(s)


def port_source(s):
    return once(s, 'void zg_parent_diagnostics(bool battery_ok);',
                '''void zg_parent_diagnostics(bool battery_ok);
bool zg_parent_recovery_safe(void) {
    return nc_port_joined() && nc.battery_seen &&
        zg_parent_battery_ok(nc_port_battery(), nc_port_now() - nc.battery_sample_at) &&
        nc.phase == NC_IDLE && !nc_port_occupied() && !nc_tx_inflight() &&
        !nc_tx_delay() && !nc.clock.sending && !nc.clock.pending;
}''')


def shared_policy_source(s):
    for name, result in (('bseed_parent_policy_expire', 'void'), ('bseed_parent_losses_recent', 'uint8_t')):
        s = once(s, 'static inline ' + result + ' ' + name,
                 'static __attribute__((noinline, unused)) ' + result + ' ' + name)
    return s


def apply(source, base_manifest):
    parent = json.loads(base_manifest.read_text())
    if (parent.get('build_id'), parent.get('file_version')) != ('3001-0160', '0x01603001'):
        raise ValueError('Expected the v0160 parent overlay manifest')
    hashes = parent['patched_source_sha256'].copy()
    for name, digest in hashes.items():
        if hashlib.sha256((source / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f'Unexpected v0160 source hash: {name}')
    # Fail closed if ownership of the timer or complete context changes.
    import re
    for path in (source / 'src').rglob('*'):
        if path.suffix not in ('.c', '.h', '.inc'):
            continue
        raw = path.read_text(errors='replace')
        if 'timerRejoinBackoffEvt' in raw and path.name not in ('app_main.h', 'zb_appCb.c'):
            raise ValueError(f'Unexpected rejoin timer owner: {path}')
        if path.name not in ('app_main.h', 'app_main.c') and re.search(r'g_sensorAppCtx(?!\s*\.)', raw):
            raise ValueError(f'Unexpected whole-context access: {path}')
        if path.name == 'app_main.c':
            accesses = re.findall(r'[^\n]*\bg_sensorAppCtx(?!\w|\s*\.)[^\n]*', raw)
            if [x.strip() for x in accesses] != ['app_ctx_t g_sensorAppCtx;']:
                raise ValueError('Unexpected complete context access in app_main.c')
    transforms = {
        'parent_policy.h': policy_source,
        'link_policy.h': shared_policy_source,
        'parent_runtime.inc': runtime_source,
        'zb_appCb.c': scheduler_source,
        'nc_port_tlsr.c': port_source,
        'version_cfg.h': lambda s: once(s, '#define APP_BUILD\t\t\t\t0x60',
                                        '#define APP_BUILD\t\t\t\t0x61'),
    }
    changes = {f'src/{name}': transform((source / 'src' / name).read_text()).encode()
               for name, transform in transforms.items()}
    for name, transform in ((ota_wire_compact.ZCL_OTA, ota_wire_compact.zcl_source),
                            (ota_wire_compact.OTA, ota_wire_compact.ota_source)):
        if name not in hashes:
            raise ValueError(f'Missing pinned SDK source: {name}')
        changes[name] = transform((source / name).read_text()).encode()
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
