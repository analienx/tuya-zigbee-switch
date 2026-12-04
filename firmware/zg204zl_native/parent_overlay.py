"""Apply the v0159 parent-selection overlay over the sealed v0158 sources."""
import argparse
import hashlib
import json
from pathlib import Path

from native_release_overlay import once
from release_overlay import scheduler_sources as release_scheduler_sources


ROOT = Path(__file__).resolve().parent


def scheduler_sources(source):
    source = once(source, 'static u32 pendingRejoinDueMs;',
                  'static u32 pendingRejoinDueMs;\nstatic u32 pendingRejoinLimitMs;\n'
                  '#include "parent_runtime.inc"')
    source = once(source, 'static void app_rejoinReset(void) {',
                  'static void app_rejoinReset(void) {\n    zg_parent_restore();')
    source = once(source, 'static s32 app_rejoinDefer(void) {',
                  'static s32 app_rejoinDefer(void) {\n    zg_parent_restore();')
    source = once(source,
                  '    if (zb_rejoinReq(app_rejoinChannelMask(), g_bdbAttrs.scanDuration) != RET_OK)\n'
                  '        return app_rejoinDefer();',
                  '    parent_select();\n'
                  '    if (zb_rejoinReq(app_rejoinChannelMask(), g_bdbAttrs.scanDuration) != RET_OK)\n'
                  '        return app_rejoinDefer();\n    parent_accepted();')
    source = once(source, '        pendingRejoinDueMs = rtcMs + first_ms;',
                  '        pendingRejoinDueMs = rtcMs + first_ms;\n'
                  '        pendingRejoinLimitMs = first_ms > 300000u ? 300000u : first_ms;')
    source = once(source, '    app_rejoinSchedule(remaining > 0 ? (u32)remaining : 1);',
                  '    u32 delay = remaining > 0 ? (u32)remaining : 1;\n'
                  '    app_rejoinSchedule(delay > pendingRejoinLimitMs ? pendingRejoinLimitMs : delay);')
    source = once(source, '        if ((s32)(pendingRejoinDueMs - rtcMs) > 100)\n'
                  '            pendingRejoinDueMs = rtcMs + 100;',
                  '        if ((s32)(pendingRejoinDueMs - rtcMs) > 100) {\n'
                  '            pendingRejoinDueMs = rtcMs + 100;\n'
                  '            pendingRejoinLimitMs = 100;\n        }')
    return once(source, '    g_sensorAppCtx.linkDown = 1;\n    rj_step = 0;',
                '    parent.manual = true;\n    g_sensorAppCtx.linkDown = 1;\n    rj_step = 0;')


def source_updates(source):
    def read(name):
        return (source / 'src' / name).read_text()

    original = (ROOT.parent / 'zg204zl_reliability/recovery.inc').read_text()
    scheduler = release_scheduler_sources(original)
    app = once(read('zb_appCb.c'), scheduler, scheduler_sources(scheduler))
    app = once(app, '#include "reporting.h"', '#include "reporting.h"\n#include "parent_policy.h"')
    app = once(app, '\t\t\tapp_rejoinReset();\n', '\t\t\tapp_rejoinReset();\n\t\t\tparent_joined();\n', expected=2)
    app = once(app, '\t\tcase BDB_COMMISSION_STA_PARENT_LOST:\n',
               '\t\tcase BDB_COMMISSION_STA_PARENT_LOST:\n'
               '\t\t\tif (status == BDB_COMMISSION_STA_PARENT_LOST) parent_lost();\n')
    app = once(app, '\t\tcase BDB_COMMISSION_STA_REJOIN_FAILURE:\n',
               '\t\tcase BDB_COMMISSION_STA_REJOIN_FAILURE:\n\t\t\tzg_parent_restore();\n')
    app = once(app, '\t\tcase BDB_COMMISSION_STA_TARGET_FAILURE:\n',
               '\t\tcase BDB_COMMISSION_STA_TARGET_FAILURE:\n\t\t\tzg_parent_restore();\n')
    app = once(app, 'if(pLeaveCnf->status == SUCCESS){',
               'if(pLeaveCnf->status == SUCCESS){\n        zg_parent_disconnected();')
    app = once(app, 'void sensorDevice_leaveIndHandler(nlme_leave_ind_t *pLeaveInd)\n{',
               'void sensorDevice_leaveIndHandler(nlme_leave_ind_t *pLeaveInd)\n{\n    zg_parent_disconnected();')

    main = once(read('app_main.c'), '\tNULL,//nlme sync cnf cb', '\tzg_parent_poll,//nlme sync cnf cb')
    main = once(main, '\tzb_init();\n', '\tzb_init();\n\tzg_parent_disconnected();\n')
    # A second endpoint routes valid messages to the same ZCL handler after sampling.
    main = once(main, 'sensorDevice_simpleDesc2, zcl_rx_handler, NULL);',
                'sensorDevice_simpleDesc2, zg_parent_rx_ep2, NULL);')
    header = once(read('app_main.h'), 'void app_rejoinService(void);', '''void app_rejoinService(void);
void zg_parent_disconnected(void);
void zg_parent_poll(nlme_sync_cnf_t *confirm);
void zg_parent_rx_ep2(void *message);''')
    ui = once(read('app_ui.c'), '\t\t\tnv_resetModule(NV_MODULE_APP);',
              '\t\t\tzg_parent_disconnected();\n\t\t\tnv_resetModule(NV_MODULE_APP);')
    ui = once(ui, '\t\t\ttl_bdbReset2FN();', '\t\t\tzg_parent_disconnected();\n\t\t\ttl_bdbReset2FN();')

    port = once(read('nc_port_tlsr.c'), '#include "nwk_addr_map.h"',
                '''#include "nwk_addr_map.h"
#include "parent_policy.h"

extern u8 zg_parent_link[17];
void zg_parent_rx(u16 mac_source, u8 lqi);
void zg_parent_tx_failure(u8 status);
void zg_parent_diagnostics(bool battery_ok);''')
    port = once(port, 'void nc_rx(void *message) {',
                '''#if (DEV_SERVICES & SERVICE_PLM)
void zg_parent_rx_ep2(void *message) {
    apsdeDataInd_t *m = message;
    zg_parent_rx(m->indInfo.srcMacAddr, m->indInfo.lqi);
    zcl_rx_handler(message);
}
#endif

void nc_rx(void *message) {''')
    port = once(port, '    nc_addr_t source;\n    {',
                '    nc_addr_t source;\n    zg_parent_rx(m->indInfo.srcMacAddr, m->indInfo.lqi);\n    {')
    port = once(port, '            nc_diagnostics();',
                '            nc_diagnostics();\n'
                '            zg_parent_diagnostics(nc.battery_seen &&\n'
                '                zg_parent_battery_ok(nc_port_battery(), now - nc.battery_sample_at));')
    port = once(port, 'const zclAttrInfo_t nc_attrs[3] = {', 'const zclAttrInfo_t nc_attrs[4] = {')
    port = once(port, '    {2, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, nc.config_diag},',
                '    {2, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, nc.config_diag},\n'
                '    {3, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, zg_parent_link},')
    # The native C files are built as one compilation unit, with the TLSR
    # port included last. Note first-hop failures after native APS correlation.
    tx = once(read('nc_tx.c'), 'void nc_confirm(const nc_addr_t *addr,',
              'void zg_parent_tx_failure(uint8_t status);\n\nvoid nc_confirm(const nc_addr_t *addr,')
    tx = once(tx, '        if (status) { unsuccessful(r, status); return; }',
              '        if (status) {\n            zg_parent_tx_failure(status);\n'
              '            unsuccessful(r, status);\n            return;\n        }')
    updates = {
        'zb_appCb.c': app,
        'app_main.c': main,
        'app_main.h': header,
        'app_ui.c': ui,
        'nc_port_tlsr.c': port,
        'nc_port_tlsr.h': once(read('nc_port_tlsr.h'), 'nc_attrs[3]', 'nc_attrs[4]'),
        'nc_tx.c': tx,
        'app_EpCfg.c': once(read('app_EpCfg.c'), '{NC_CLUSTER, NC_MANUFACTURER, 3, nc_attrs',
                            '{NC_CLUSTER, NC_MANUFACTURER, 4, nc_attrs'),
        'version_cfg.h': once(read('version_cfg.h'), '#define APP_BUILD\t\t\t\t0x58',
                              '#define APP_BUILD\t\t\t\t0x59'),
    }
    return {f'src/{name}': body.encode() for name, body in updates.items()}


def apply(source, base_manifest):
    manifest = json.loads(base_manifest.read_text())
    if manifest['build_id'] != '3001-0158':
        raise ValueError('Expected the v0158 release overlay manifest')
    files = source_updates(source)
    for path in (ROOT / 'parent_policy.h', ROOT / 'parent_runtime.inc',
                 ROOT.parents[1] / 'src/hal/link_policy.h'):
        destination = f'src/{path.name}'
        if (source / destination).exists():
            raise ValueError(f'Parent policy source already exists: {destination}')
        files[destination] = path.read_bytes()
    for name, body in files.items():
        (source / name).write_bytes(body)
    hashes = manifest['patched_source_sha256']
    hashes.update({name: hashlib.sha256(body).hexdigest() for name, body in files.items()})
    print(json.dumps({'build_id': '3001-0159', 'file_version': '0x01593001',
                      'patched_source_sha256': hashes}, sort_keys=True, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--base-manifest', type=Path, required=True)
    args = parser.parse_args()
    apply(args.source, args.base_manifest)
