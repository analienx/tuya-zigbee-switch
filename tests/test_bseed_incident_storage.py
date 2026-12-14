"""Exercise the actual V3.7.2.0 APP compactor with deterministic power cuts."""
from pathlib import Path
import subprocess
import sys

from tests.test_telink_counter_persistence import sdk_file

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'helper_scripts'))
from patch_telink_router_runtime import patch_nv


def _compile_storage_harness(tmp_path, name, sdk_source, extra_flags=()):
    (tmp_path / 'drv_nv.h').write_text(sdk_file('proj/drivers/drv_nv.h'))
    sdk = sdk_source.replace('#include "../tl_common.h"', '#include "storage_host.h"')
    (tmp_path / 'sdk.c').write_text(sdk)
    binary = tmp_path / name
    fixture = ROOT / 'tests/incident_storage'
    subprocess.run(
        ['cc', '-std=c11', '-O2', '-Wno-pointer-to-int-cast',
         '-Wno-int-to-pointer-cast', '-I', str(tmp_path), '-I', str(fixture),
         *extra_flags, str(fixture / 'compaction.c'), '-o', str(binary)],
        check=True,
    )
    return binary


def test_pm_incident_storage(tmp_path):
    patched = patch_nv(sdk_file('proj/drivers/drv_nv.c'))
    binary = _compile_storage_harness(
        tmp_path, 'nv-patched', patched, extra_flags=('-DBSEED_PM_B28WRPVX=1',))
    subprocess.run([str(binary)], check=True, timeout=90)


def test_unpatched_sdk_nv_promotion_cut_reproduces_bug(tmp_path):
    raw = sdk_file('proj/drivers/drv_nv.c')
    binary = _compile_storage_harness(
        tmp_path, 'nv-unpatched', raw, extra_flags=('-DEXPECT_UNPATCHED_FAILURE=1',))
    subprocess.run([str(binary)], check=True, timeout=90)
