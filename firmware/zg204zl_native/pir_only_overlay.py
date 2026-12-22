"""Backport upstream board 64 to the v0159 or v0165 build tree.

Run only after the parent (v0159) or liveness (v0165) overlay. The original BOARD_ZG204ZL source and
sealed image workflow are deliberately untouched. The result is a separate
native target (0x1141/0x0240), with no illuminance hardware or fake readings.
"""
import argparse
import hashlib
import json
from pathlib import Path

from native_release_overlay import once


BASES = {'3001-0159': ('0x59', '0x01593001'), '3001-0165': ('0x65', '0x01653001')}


def updates(root, build_id='3001-0159'):
    def read(name):
        return (root / 'src' / name).read_text(encoding='utf8')

    version = read('version_cfg.h')
    if f'#define APP_BUILD\t\t\t\t{BASES[build_id][0]}' not in version:
        raise ValueError(f'Expected {build_id} source')
    version = once(version, '/* Board define */',
                   '#define BOARD_ZG204Z 64 // HOBEIAN PIR-only variant\n\n/* Board define */')
    app = once(read('app_cfg.h'), '#elif BOARD == BOARD_ZG204ZL',
               '#elif (BOARD == BOARD_ZG204ZL) || (BOARD == BOARD_ZG204Z)')
    board = read('board_zg204zl.h')
    board = once(board, '#if (BOARD == BOARD_ZG204ZL)',
                 '#if (BOARD == BOARD_ZG204ZL) || (BOARD == BOARD_ZG204Z)')
    board = once(board,
                 '#define DEV_SERVICES (SERVICE_ZIGBEE | SERVICE_OTA | SERVICE_PIR | SERVICE_ILLUMI | SERVICE_LED)',
                 '#if BOARD == BOARD_ZG204ZL\n'
                 '#define DEV_SERVICES (SERVICE_ZIGBEE | SERVICE_OTA | SERVICE_PIR | SERVICE_ILLUMI | SERVICE_LED)\n'
                 '#else\n#define DEV_SERVICES (SERVICE_ZIGBEE | SERVICE_OTA | SERVICE_PIR | SERVICE_LED)\n#endif')
    start = board.index('#define BLE_MODEL_STR')
    end = board.index('// Battery & RF Power', start)
    board = board[:start] + '#if BOARD == BOARD_ZG204ZL\n' + board[start:end] + """#else
#define BLE_MODEL_STR "ZG-204Z"
#define BLE_MAN_STR "HOBEIAN"
#define ZCL_BASIC_MFG_NAME {7,'H','O','B','E','I','A','N'}
#define ZCL_BASIC_MODEL_ID {9,'Z','G','-','2','0','4','Z','-','z'}
#endif

""" + board[end:]
    start = board.index('// illuminance sensor\n#define USE_SENSOR_LX')
    end = board.index('// VBAT', start)
    board = board[:start] + '#if BOARD == BOARD_ZG204ZL\n' + board[start:end] + """#else
/* Same PIR/button/LED layout; PC4 is tied to ground and PD3 is unused.
 * Keep the existing 20 s battery-sample cadence for native NV admission. */
#define READ_SENSOR_TIMER_SEC 20
#define PC4_FUNC AS_GPIO
#define PC4_OUTPUT_ENABLE 0
#define PC4_INPUT_ENABLE 0
#define PD3_FUNC AS_GPIO
#define PD3_OUTPUT_ENABLE 0
#define PD3_INPUT_ENABLE 0
#define init_sensor()
#endif

""" + board[end:]

    port = read('nc_port_tlsr.c')
    port = once(port, '#include "sensor_lx.h"\n#include "zcl_illuminance_level_sensing.h"',
                '#if USE_SENSOR_LX\n#include "sensor_lx.h"\n#include "zcl_illuminance_level_sensing.h"\n#endif')
    port = once(port, 'uint16_t nc_port_lux_target(void) { return g_zcl_illuminanceAttrs.TargetLevelzLx; }',
                '''uint16_t nc_port_lux_target(void) {
#if USE_SENSOR_LX
    return g_zcl_illuminanceAttrs.TargetLevelzLx;
#else
    return 0xffff; /* Hardware absent: reject any request to enable lux admission. */
#endif
}''')
    port = once(port, 'int nc_port_dark(void) {\n#ifdef GPIO_LED',
                'int nc_port_dark(void) {\n#if USE_SENSOR_LX\n#ifdef GPIO_LED')
    lux_diagnostics = build_id != '3001-0159'
    end = 'g_zcl_illuminanceAttrs.levelStatus == ILSC_ON_TARGET' + (');' if lux_diagnostics else ';')
    port = once(port, end + '\n}', end + '''
#else
    return 0; /* Fail closed if a retained record asks for absent lux hardware. */
#endif
}''')
    port = once(port, 'nc_normal_poll((u32)g_zcl_illuminanceAttrs.cfg.measureInterval * 4);',
                '''#if USE_SENSOR_LX
        nc_normal_poll((u32)g_zcl_illuminanceAttrs.cfg.measureInterval * 4);
#else
        nc_normal_poll(READ_SENSOR_TIMER_SEC * 4u);
#endif''')
    if lux_diagnostics:
        # The shared attribute 4 stays readable and reports "no sample".
        # Named sections keep COMMON for `nc` alone, which size_report.py measures.
        port = once(port, 'extern u32 zg_lux_sample_ms;',
                    'extern u32 zg_lux_sample_ms;\n#if !USE_SENSOR_LX\n'
                    'u8 zg_lux_diag[9] __attribute__((section(".data.zg_lux_diag"))) = {8, 1};\n'
                    'u32 zg_lux_sample_ms __attribute__((section(".bss.zg_lux_sample_ms")));\n#endif')
    cb = once(read('zcl_appCb.c'),
              '#if defined(ZCL_ILLUMINANCE_LEVEL_SENSING) && defined(ZCL_OCCUPANCY_SENSING)',
              '#ifdef ZCL_OCCUPANCY_SENSING')
    recovery = once(read('zb_appCb.c'), '#if BOARD != BOARD_ZG204ZL',
                    '#if BOARD != BOARD_ZG204ZL && BOARD != BOARD_ZG204Z')
    return {'version_cfg.h': version, 'app_cfg.h': app, 'board_zg204zl.h': board,
            'nc_port_tlsr.c': port, 'zcl_appCb.c': cb, 'zb_appCb.c': recovery}


def apply(source, base_manifest):
    parent = json.loads(base_manifest.read_text())
    build_id = parent.get('build_id')
    if build_id not in BASES:
        raise ValueError('Expected the v0159 or v0165 manifest')
    # Verify the exact base-overlay outputs before specializing the board.
    for name, sha in parent['patched_source_sha256'].items():
        if hashlib.sha256((source / name).read_bytes()).hexdigest() != sha:
            raise ValueError('Base overlay source differs: ' + name)
    changes = updates(source, build_id)
    for name, value in changes.items():
        (source / 'src' / name).write_bytes(value.encode('utf8'))
    return {'board': 'ZG-204Z', 'board_id': 64, 'model': 'ZG-204Z-z',
            'file_version': BASES[build_id][1], 'image_type': '0x0240',
            'illuminance': False, 'battery_sample_seconds': 20,
            'parent_manifest_sha256': hashlib.sha256(base_manifest.read_bytes()).hexdigest(),
            'patched_source_sha256': {f'src/{n}': hashlib.sha256(v.encode()).hexdigest()
                                      for n, v in changes.items()}}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--base-manifest', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(apply(args.source, args.base_manifest), sort_keys=True, indent=2))
