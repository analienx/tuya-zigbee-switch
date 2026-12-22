"""Validate hosted native-control candidates; never authorizes deployment."""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'zg204zl_reliability'))
import apply as baseline
import verify_image
from startup_diagnostic import PROFILES


def verify_switch_dispatch(listing):
    affected = {
        'bdb_task', 'zb_bdbCommissioningCb', 'zcl_foundationCmdHandler',
        'reportableChangeValueChk', 'zcl_ota_cmdHandler', 'ota_imageDataProcess',
    }
    seen = set()
    function = None
    for line in listing.splitlines():
        header = re.fullmatch(r'[0-9a-f]+ <([^>]+)>:', line)
        if header:
            function = header[1]
            if function in affected:
                seen.add(function)
        if function in affected and re.search(r'\btmov\s+pc,\s*r\d+\b', line):
            raise ValueError(f'Computed switch dispatch still present in {function}')
    if seen != affected:
        raise ValueError(f'Missing compiled switch functions: {sorted(affected - seen)}')
    return sorted(seen)


def verify_parent_receive_hook(listing):
    wrapper = re.search(r'^([0-9a-f]+) <__wrap_af_aps_data_entry>:$', listing, re.MULTILINE)
    if not wrapper:
        raise ValueError('Missing parent APS receive wrapper')
    address = f'{int(wrapper[1], 16) | 1:08x}'
    for receiver in ('aps_deliver_group_msg', 'aps_data_indication_process',
                     'aps_interPanDataIndCb', 'bindingTxBack'):
        body = re.search(rf'^[0-9a-f]+ <{receiver}>:\n(.*?)(?=\n[0-9a-f]+ <|\Z)',
                         listing, re.MULTILINE | re.DOTALL)
        if not body or not re.search(rf'\.word\s+0x{address}\b', body[1]):
            raise ValueError(f'{receiver} does not use the parent APS receive wrapper')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--directory', type=Path, required=True)
    p.add_argument('--source-commit', required=True)
    diagnostics = {tag: (version, mode) for tag, version, mode in PROFILES.values()}
    diagnostics['v0157'] = (0x01573001, 'disable_broken_tc32_jump_tables')
    diagnostics['v0158'] = (0x01583001, 'disable_broken_tc32_jump_tables')
    diagnostics['v0159'] = (0x01593001, 'disable_broken_tc32_jump_tables')
    diagnostics['v0160'] = (0x01603001, 'disable_broken_tc32_jump_tables')
    diagnostics['v0161'] = (0x01613001, 'disable_broken_tc32_jump_tables')
    diagnostics['v0162'] = (0x01623001, 'disable_broken_tc32_jump_tables')
    diagnostics['v0163'] = (0x01633001, 'disable_broken_tc32_jump_tables')
    diagnostics['v0164'] = (0x01643001, 'disable_broken_tc32_jump_tables')
    diagnostics['v0165'] = (0x01653001, 'disable_broken_tc32_jump_tables')
    p.add_argument('--variant', choices=['v0149', *diagnostics], default='v0149')
    args = p.parse_args()
    version, mode = diagnostics.get(args.variant, (0x01493001, None))
    adaptive = ('v0157', 'v0158', 'v0159', 'v0160', 'v0161', 'v0162', 'v0163', 'v0164', 'v0165')
    tx = ('RF_POWER_INDEX_P3p01dBm', 3.01) if args.variant in adaptive else ('RF_POWER_INDEX_P2p61dBm', 2.61)
    baseline.VARIANTS[args.variant] = baseline.Variant(version, *tx)
    result = verify_image.verify(args.directory / f'ZG204ZL_{args.variant}.bin',
                                 args.directory / f'1141-0232-{version:08X}-ZG204ZL.zigbee', args.variant)
    if result['native']['bytes'] > 0x20000 - 256:
        raise SystemExit('Native feature does not fit with the required 256-byte reserve')
    if args.variant == 'v0159' and result['native']['bytes'] > 0x20000 - 256 - 200:
        raise SystemExit('v0159 must retain 200 usable flash bytes beyond the 256-byte reserve')
    sealed = {
        'v0160': ('dcd71987ab166ec85f128c44165ec83425e142421c97da92eb5f40f569c26f22',
                  '9be1a06feae61b615362774862fe869d11e7ed063057a2ed3c4dabb7ab357cf9'),
        'v0158': ('6047d8bff6f3d817a62b10df626e1c9aadb943b998c7048c9a26b82d3b404bb3',
                  'def6b212eeb5e9a05738cd2adbca4c5986dccf8e328e404d34cf5ee4afe80bd5'),
        'v0159': ('863db6f8be8abf477900c311483256c34fea7ac092c061ef36702f4f92eb0fc5',
                  'f1104824ce722236e2159d85cbc617758dcc93397b371c154adcc9dfece267b6'),
    }
    if args.variant in sealed and (result['native']['sha256'], result['ota']['sha256']) != sealed[args.variant]:
        raise SystemExit(f'{args.variant} differs from the sealed native or OTA image')
    result.update(sourceCommit=args.source_commit, upstreamCommit=baseline.UPSTREAM_COMMIT,
                  feature='native conditional binding', deployment='HARDWARE_UNQUALIFIED')
    overlays = {'v0158': 'release-overlay.json', 'v0159': 'parent-overlay.json',
                'v0160': 'next-overlay.json', 'v0161': 'degraded-parent-overlay.json',
                'v0162': 'liveness-overlay.json', 'v0163': 'liveness-overlay.json',
                'v0164': 'liveness-overlay.json', 'v0165': 'liveness-overlay.json'}
    if args.variant in overlays:
        result['patchedSourcesManifestSha256'] = verify_image.sha256(
            (args.directory / overlays[args.variant]).read_bytes())
    if mode:
        result['benchOnly'] = True
        result['diagnostic'] = mode
    if mode == 'disable_broken_tc32_jump_tables':
        listing = (args.directory / 'ZG204ZL.lst').read_text()
        result['checkedSwitchFunctions'] = verify_switch_dispatch(listing)
        if args.variant in ('v0159', 'v0160', 'v0161', 'v0162', 'v0163', 'v0164', 'v0165'):
            verify_parent_receive_hook(listing)
        if args.variant in ('v0162', 'v0163', 'v0164', 'v0165'):
            for symbol in ('drv_wd_start', 'drv_wd_clear', 'zb_zdoNodeDescReq', 'liveness_response'):
                if f'<{symbol}>:' not in listing:
                    raise SystemExit(f'{args.variant} is missing linked {symbol}')
    (args.directory / 'manifest.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))
