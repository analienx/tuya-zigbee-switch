"""Verify the PIR-only v0159 build, not a relabelled ZG-204ZL binary."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'zg204zl_reliability'))
import apply as baseline
import verify_image
from verify_native import verify_switch_dispatch, verify_parent_receive_hook


def verify(directory, commit):
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('Expected exact candidate commit')
    overlay = json.loads((directory / 'pir-only-overlay.json').read_text())
    if (overlay['board_id'], overlay['image_type'], overlay['illuminance']) != (64, '0x0240', False):
        raise ValueError('Wrong hardware specialization')
    baseline.VARIANTS['v0159'] = baseline.Variant(0x01593001, 'RF_POWER_INDEX_P3p01dBm', 3.01)
    native = directory / 'ZG204Z_v0159.bin'
    result = verify_image.verify(native, directory / '1141-0240-01593001-ZG204Z.zigbee',
                                 'v0159', image_type=0x0240, board='ZG-204Z',
                                 model='ZG204Z')
    if result['native']['bytes'] > 0x20000 - 256:
        raise ValueError('PIR-only build exceeds 128 KiB application with 256 byte reserve')
    size = json.loads((directory / 'size.json').read_text())
    if not 0 < size['new_ram_budgeted_bytes'] <= 512:
        raise ValueError('Native state RAM budget exceeded')
    listing = (directory / 'ZG204Z.lst').read_text()
    result['checkedSwitchFunctions'] = verify_switch_dispatch(listing)
    verify_parent_receive_hook(listing)
    # Discarded sections are not live symbols. Require the actual linked
    # native control functions, and no linked illuminance implementation.
    symbols = set(re.findall(r'^[0-9a-f]+ <([^>]+)>:$', listing, re.MULTILINE))
    required = {'nc_motion', 'nc_absence', 'nc_service', 'nc_rx', 'nc_aps_confirm'}
    if not required <= symbols:
        raise ValueError('Missing native motion/control symbols: ' + str(sorted(required-symbols)))
    if symbols & {'read_illumi_sensor', 'zcl_illuminanceLevelSensing_register',
                  'zcl_illuminanceMeasure_register'}:
        raise ValueError('Unexpected linked illuminance code')
    result.update(sourceCommit=commit, upstreamCommit=baseline.UPSTREAM_COMMIT,
                  model='ZG-204Z-z', physicalPCB='ZG-204ZL-3.0 without illuminance',
                  illuminance=False, benchOnly=True, deployment='HARDWARE_UNQUALIFIED',
                  feature='native conditional binding, time, dimming, parent recovery',
                  patchedSourcesManifestSha256=hashlib.sha256(
                      (directory / 'pir-only-overlay.json').read_bytes()).hexdigest())
    (directory / 'manifest.json').write_text(json.dumps(result, indent=2)+'\n')
    return result


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--directory', type=Path, required=True)
    p.add_argument('--source-commit', required=True)
    args = p.parse_args()
    print(json.dumps(verify(args.directory,args.source_commit), indent=2))
