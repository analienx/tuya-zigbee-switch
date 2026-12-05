"""Apply the v0160 ZG-204ZL development overlay over verified v0159 inputs."""

import argparse
import hashlib
import json
from pathlib import Path

from native_release_overlay import once
from next_group_overlay import group_onoff_source


ADMISSION = """    int m;
    if (nc.cfg_uncertain && !nc.cfg_present) return NC_CONFIG_UNCERTAIN;
    if (!nc_port_master()) return NC_MASTER_OFF;
    if (nc.cfg.flags & NC_TIME) {
        m = nc_local_minute();
        if (m < 0) return NC_TIME_UNKNOWN;
        if (!(nc.cfg.start < nc.cfg.end ? (m >= nc.cfg.start && m < nc.cfg.end) :
              (m >= nc.cfg.start || m < nc.cfg.end))) return NC_TIME_OUTSIDE;
    }
    if (nc.cfg.flags & NC_LUX) {
        if (nc_port_lux_target() == 0xffff) return NC_LUX_NO_THRESHOLD;
        if (!nc_port_dark()) return NC_LUX_BRIGHT;
    }
    return NC_ADMIT;"""

NEXT_ADMISSION = """    int m;
    uint8_t reason = NC_ADMIT;
    uint8_t flags = nc.cfg.flags;
    if (nc.cfg_uncertain && !nc.cfg_present) return NC_CONFIG_UNCERTAIN;
    if (!nc_port_master()) return NC_MASTER_OFF;
    if (flags & NC_TIME) {
        m = nc_local_minute();
        if (m < 0) reason = NC_TIME_UNKNOWN;
        else if (!(nc.cfg.start < nc.cfg.end ? (m >= nc.cfg.start && m < nc.cfg.end) :
                   (m >= nc.cfg.start || m < nc.cfg.end))) reason = NC_TIME_OUTSIDE;
        if (!(flags & NC_LUX) || (!!reason != !!(flags & NC_TIME_OR_LUX))) return reason;
    }
    if (flags & NC_LUX) {
        /* The timed branch remains independent of optical qualification. */
        if ((flags & (NC_TIME_OR_LUX | NC_LUX_QUALIFIED)) == NC_TIME_OR_LUX)
            return reason ? reason : NC_LUX_BRIGHT;
        if (nc_port_lux_target() == 0xffff) return reason ? reason : NC_LUX_NO_THRESHOLD;
        if (!nc_port_dark()) return reason ? reason : NC_LUX_BRIGHT;
    }
    return NC_ADMIT;"""


def config_source(source):
    source = once(source, '''    } else if (p[0] != 2 || p[3] > 3 || (p[1] & ~(NC_TIME | NC_LUX | NC_PREVIOUS)))
        return NC_INVALID_FIELD;''', '''    } else if (p[0] < 2 || p[0] > 3 || p[3] > 3 ||
               (p[1] & ~(p[0] == 2 ? 7 : 31)))
        return NC_INVALID_FIELD;''')
    return once(source, 'nc.cfg.version == 2 && candidate.version == 1',
                'candidate.version < nc.cfg.version')


def native_updates(read, *, host=False):
    updates = {
        'nc.h': once(read('nc.h'), '#define NC_PREVIOUS 4',
                     '#define NC_PREVIOUS 4\n#define NC_TIME_OR_LUX 8\n#define NC_LUX_QUALIFIED 16'),
        'nc_cfg.c': config_source(read('nc_cfg.c')),
        'nc_ctrl.c': once(read('nc_ctrl.c'), ADMISSION, NEXT_ADMISSION),
        'nc_tx.c': group_onoff_source(read('nc_tx.c')),
    }
    if not host:
        updates['nc_port_tlsr.c'] = port_source(read('nc_port_tlsr.c'))
        updates['nc_port_tlsr.h'] = once(read('nc_port_tlsr.h'), 'nc_attrs[4]', 'nc_attrs[5]')
        updates['app_EpCfg.c'] = once(read('app_EpCfg.c'), '{NC_CLUSTER, NC_MANUFACTURER, 4, nc_attrs',
                                       '{NC_CLUSTER, NC_MANUFACTURER, 5, nc_attrs')
        updates['version_cfg.h'] = once(read('version_cfg.h'), '#define APP_BUILD\t\t\t\t0x59',
                                       '#define APP_BUILD\t\t\t\t0x60')
        updates['sensor_lx.c'] = lux_source(read('sensor_lx.c'))
    return updates


def lux_source(source):
    source = once(source, 'int read_illumi_sensor(void) {', '''/* ZCL octet string: length, schema, status, raw supply, raw light, age.
 * Raw light sums four ADC codes. Supply scaling follows the existing ADC build. */
u8 zg_lux_diag[9] __attribute__((section(".data.zg_lux_diag"))) = {8, 1};
u32 zg_lux_sample_ms __attribute__((section(".bss.zg_lux_sample_ms")));
extern u32 rtcMs;

int read_illumi_sensor(void) {''')
    source = once(source, '\t// calculation of values\n', '''\tzg_lux_sample_ms = rtcMs;
\tzg_lux_diag[3] = adcvbat;
\tzg_lux_diag[4] = adcvbat >> 8;
\tzg_lux_diag[5] = adclx;
\tzg_lux_diag[6] = adclx >> 8;
\tif (!adcvbat || !g_zcl_illuminanceAttrs.cfg.k || adclx >= adcvbat) {
\t\tzg_lux_diag[2] = adcvbat && g_zcl_illuminanceAttrs.cfg.k ? 4 : 3;
\t\tg_zcl_illuminanceAttrs.measuredVal = 0xffff;
\t\tg_zcl_illuminanceAttrs.levelStatus = ILSC_NONE;
\t\treturn 0;
\t}
\t// calculation of values
''')
    return once(source, '\tg_zcl_illuminanceAttrs.measuredVal = adclx;',
                '\tzg_lux_diag[2] = adclx ? 1 : 2;\n\tg_zcl_illuminanceAttrs.measuredVal = adclx;')


def port_source(source):
    source = once(source, 'extern u8 zg_parent_link[17];',
                  'extern u8 zg_parent_link[17], zg_lux_diag[9];\nextern u32 zg_lux_sample_ms;')
    source = once(source, '''    return g_zcl_illuminanceAttrs.levelStatus == ILSC_BELOW_TARGET ||
           g_zcl_illuminanceAttrs.levelStatus == ILSC_ON_TARGET;''', '''    return zg_lux_diag[2] == 1 &&
           (g_zcl_illuminanceAttrs.levelStatus == ILSC_BELOW_TARGET ||
            g_zcl_illuminanceAttrs.levelStatus == ILSC_ON_TARGET);''')
    source = once(source, '            nc_diagnostics();', '''            uint32_t age = (now - zg_lux_sample_ms) / 1000u;
            nc_put16(zg_lux_diag + 7, zg_lux_diag[2] && age < 0xffff ? age : 0xffff);
            nc_diagnostics();''')
    source = once(source, 'const zclAttrInfo_t nc_attrs[4]', 'const zclAttrInfo_t nc_attrs[5]')
    return once(source, '    {3, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, zg_parent_link},',
                '    {3, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, zg_parent_link},\n'
                '    {4, ZCL_DATA_TYPE_OCTET_STR, ACCESS_CONTROL_READ, zg_lux_diag},')


def apply(source, base_manifest):
    parent = json.loads(base_manifest.read_text())
    if (parent.get('build_id'), parent.get('file_version')) != ('3001-0159', '0x01593001'):
        raise ValueError('Expected the v0159 parent overlay manifest')
    hashes = parent['patched_source_sha256'].copy()
    for name, digest in hashes.items():
        if hashlib.sha256((source / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f'Unexpected v0159 source hash: {name}')
    updates = native_updates(lambda name: (source / 'src' / name).read_text())
    for name, text in updates.items():
        body = text.encode()
        path = f'src/{name}'
        hashes[path] = hashlib.sha256(body).hexdigest()
        (source / path).write_bytes(body)
    print(json.dumps({'build_id': '3001-0160', 'file_version': '0x01603001',
                      'base_manifest_sha256': hashlib.sha256(base_manifest.read_bytes()).hexdigest(),
                      'patched_source_sha256': hashes}, sort_keys=True, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--base-manifest', type=Path, required=True)
    args = parser.parse_args()
    apply(args.source, args.base_manifest)

