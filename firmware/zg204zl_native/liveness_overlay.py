"""Apply the v0165 liveness candidate over verified v0160 sources."""
import argparse
import hashlib
import json
from pathlib import Path

from native_release_overlay import once
import ota_wire_compact


ROOT = Path(__file__).resolve().parent
MAIN = 'src/main.c'
APP_CFG = 'src/app_cfg.h'
MAIN_SHA256 = 'eedf7149a483d7dcb6946e4348e97a269ed3ac468b5c5671f68feb2f587d7515'


def scheduler_source(s):
    s = once(s, '2000, 3000, 5000, 10000, 20000, 40000, 80000, 300000, 900000, 1800000',
             '2000, 3000, 5000, 60000, 120000, 240000, 480000')
    s = once(s, '''    /* Pair known-channel attempts, then full-channel attempts. Alternating
     * security can now cover BOTH modes on each mask, including early recovery. */
    if (rj_chan && (rj_step & 3) < 2)''',
             '''    /* Try all four LQI floors on the known channel first. Then give both
     * security modes a full scan in each eight-attempt cycle. */
    u8 phase = rj_step & 7;
    if (rj_chan && (phase < 5 || phase > 6))''')
    s = once(s, 'rj_step = 0xfc;', 'rj_step = 0xf8;')
    s = once(s, 'static ev_timer_event_t *timerMotionCooldownEvt;\nstatic bool motionRetryReady;',
             'static u32 motionRetryAt;\nstatic bool motionRetryReady;')
    start = s.index('static s32 app_motionCooldownDone(')
    end = s.index('static void app_rejoinReset(', start)
    s = s[:start] + s[end:]
    s = once(s, '    app_motionCooldownClear();', '    motionRetryReady = false;')
    s = once(s, '    app_motionCooldownStart();',
             '    motionRetryAt = rtcMs + 300000u;\n    motionRetryReady = true;')
    s = once(s, 'app_rejoinBusy() || !motionRetryReady)',
             'app_rejoinBusy() || !motionRetryReady || (s32)(rtcMs - motionRetryAt) < 0)')
    s = once(s, '    parent_select();',
             '    if (!parent_select()) return app_rejoinDefer();')
    s = once(s, 'void app_rejoinService(void) {',
             '#include "liveness.inc"\n\nvoid app_rejoinService(void) {\n    liveness_service();')
    # A user request uses the same policy and starts the floor ladder again.
    return once(s, '    parent.manual = true;\n', '    parentAttempts = 0;\n')


def app_source(s):
    s = scheduler_source(s)
    s = once(s, '\t\t\tparent_joined();\n',
             '\t\t\tliveness_joined();\n\t\t\tparent_joined();\n', expected=2)
    s = once(s, 'if (status == BDB_COMMISSION_STA_PARENT_LOST) parent_lost();',
             'if (status == BDB_COMMISSION_STA_PARENT_LOST) liveness_outage(ZG_TRIGGER_SDK);')
    s = once(s, 'case BDB_COMMISSION_STA_REJOIN_FAILURE:\n\t\t\tzg_parent_restore();',
             'case BDB_COMMISSION_STA_REJOIN_FAILURE:\n\t\t\tzg_parent_restore();\n'
             '\t\t\tif (parentOutage) rejoinResult = ZG_REJOIN_FAILED;')
    return once(s, '\n#if USE_UPDATE_POLLRATE\n\nstatic s32 restore_PollRate_evt',
                """
static bool liveness_fast_poll(void) {
    app_fastPollWindow(ZG_PROBE_WINDOW);
    return timerFastPollEvt != NULL;
}

#if USE_UPDATE_POLLRATE

static s32 restore_PollRate_evt""")


def parent_source():
    return (ROOT / 'liveness_parent.inc').read_text()


def parent_header(s):
    start = s.index('#define ZG_PARENT_SAMPLE_MS ')
    battery = s.index('#define ZG_PARENT_MIN_BATTERY_MV ')
    types = s.index('typedef struct {')
    function = s.index('static inline bool zg_parent_battery_ok(')
    end = s.index('static inline bool zg_parent_prefer(')
    return s[:start] + s[battery:types] + s[function:end] + '#endif\n'


def tx_source(s):
    """Lighting waits for the Time request's APS confirm, not for its reply."""
    s = once(s, 'nc.clock.pending || nc.clock.sending || ', 'nc.clock.sending || ')
    return once(s, ' && !nc.clock.pending && !nc.clock.sending', ' && !nc.clock.sending')


def port_source(s):
    s = once(s, 'zg_parent_link[17]', 'zg_parent_link[22]')
    return once(s, 'app_fastPollWindow(3000)', 'app_fastPollWindow(10000)')


def time_source(s):
    # One APS retry or a busy coordinator outlasts 3 s.
    s = once(s, 'nc_port_now() + 3000;', 'nc_port_now() + 10000;')
    s = once(s, '    if (nc.clock.sending == 1 && nc_due(nc_port_now(), nc.clock.tx_deadline))\n'
                 '        nc.clock.sending = 2;',
             """    /* Once the app deadline passes, let lighting resume. The SDK
     * still owns any cached request and can confirm it asynchronously. */
    if (nc.clock.sending && (nc_port_link_down() || nc_due(nc_port_now(), nc.clock.tx_deadline))) {
        nc.clock.sending = 0;
        if (nc.clock.pending) failed();
    }""")
    return once(s, '        !nc_port_joined() || nc_tx_inflight())',
                '        !nc_port_joined() || nc_tx_inflight() || nc_port_time_inflight(nc.clock.aps))')


def time_header(s):
    return once(s, 'int nc_port_joined(void);', 'int nc_port_joined(void);\n'
                'int nc_port_time_inflight(uint8_t aps);\nint nc_port_link_down(void);')


def boot_source(s):
    s = once(s, '#define ID_BOOTABLE 0x544c4e4b', '''extern u8 zg_boot_reason;

#define ID_BOOTABLE 0x544c4e4b''')
    s = once(s, 'drv_wd_setInterval(600);', 'drv_wd_setInterval(2000);', expected=2)
    return once(s, '\tu8 isRetention = (drv_platform_init() == SYSTEM_DEEP_RETENTION) ? 1 : 0;',
                """    u8 watchdogReset = REG_ADDR8(0x72) & BIT(0);
\tu8 isRetention = (drv_platform_init() == SYSTEM_DEEP_RETENTION) ? 1 : 0;
    if (!isRetention) {
        u8 marker = analog_read(DEEP_ANA_REG1);
        zg_boot_reason = watchdogReset ? 1 : (marker & 0x80) ? 2 : 0;
        if (watchdogReset) REG_ADDR8(0x72) = BIT(0);
        if (marker & 0x80) analog_write(DEEP_ANA_REG1, marker & 0x7f);
    }""")


def verified_read(source, hashes, name):
    data = (source / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != hashes[name]:
        raise ValueError(f'Unexpected v0160 source hash: {name}')
    return data.decode().replace('\r\n', '\n')


def apply(source, base_manifest):
    base = json.loads(base_manifest.read_text())
    if (base['build_id'], base['file_version']) != ('3001-0160', '0x01603001'):
        raise ValueError('Expected the v0160 parent overlay manifest')
    hashes = base['patched_source_sha256'].copy()
    # Main is pristine in the predecessor, unlike the versioned app config.
    hashes[MAIN] = MAIN_SHA256
    for name in hashes:
        verified_read(source, hashes, name)
    changes = {
        'src/zb_appCb.c': app_source,
        'src/parent_runtime.inc': lambda _: parent_source(),
        'src/parent_policy.h': parent_header,
        'src/nc_port_tlsr.c': port_source,
        'src/nc_tx.c': tx_source,
        'src/nc.h': time_header,
        'src/nc_time.c': time_source,
        'src/version_cfg.h': lambda s: once(s, '#define APP_BUILD\t\t\t\t0x60',
                                           '#define APP_BUILD\t\t\t\t0x65'),
        MAIN: boot_source,
        APP_CFG: lambda s: once(s, '#define MODULE_WATCHDOG_ENABLE' + '\t' * 6 + '0',
                                '#define MODULE_WATCHDOG_ENABLE' + '\t' * 6 + '1'),
        ota_wire_compact.ZCL_OTA: ota_wire_compact.zcl_source,
        ota_wire_compact.OTA: lambda s: ota_wire_compact.stream_header_source(ota_wire_compact.ota_source(s)),
    }
    updated = {name: transform(verified_read(source, hashes, name)) for name, transform in changes.items()}
    updated['src/nc_port_tlsr.c'] += """
int nc_port_link_down(void) { return !zb_isDeviceJoinedNwk() || g_sensorAppCtx.linkDown; }

int nc_port_time_inflight(uint8_t aps) {
    for (u8 i = 0; i < APS_TX_CACHE_TABLE_SIZE; ++i) {
        const aps_tx_cache_list_t *entry = &aps_txCache_tbl[i];
        if (entry->used && entry->apsCount == aps && entry->clusterId == 0x000a) return 1;
    }
    return 0;
}
"""
    name = 'src/liveness.inc'
    if (source / name).exists():
        raise ValueError(f'Source already exists: {name}')
    updated[name] = (ROOT / 'liveness.inc').read_text()
    for name, content in updated.items():
        data = content.encode()
        hashes[name] = hashlib.sha256(data).hexdigest()
        (source / name).write_bytes(data)
    print(json.dumps({'build_id': '3001-0165', 'file_version': '0x01653001',
                      'base_manifest_sha256': hashlib.sha256(base_manifest.read_bytes()).hexdigest(),
                      'patched_source_sha256': hashes}, sort_keys=True, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--base-manifest', type=Path, required=True)
    args = parser.parse_args()
    apply(args.source, args.base_manifest)
