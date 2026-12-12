"""Exercise the actual V3.7.2.0 APP compactor with deterministic power cuts."""
from pathlib import Path
import subprocess

from tests.test_telink_counter_persistence import sdk_file

ROOT = Path(__file__).resolve().parents[1]


def test_pm_incident_storage(tmp_path):
    (tmp_path / 'drv_nv.h').write_text(sdk_file('proj/drivers/drv_nv.h'))
    sdk = sdk_file('proj/drivers/drv_nv.c').replace(
        '#include "../tl_common.h"', '#include "storage_host.h"')
    (tmp_path / 'sdk.c').write_text(sdk)
    binary = tmp_path / 'nv'
    fixture = ROOT / 'tests/incident_storage'
    subprocess.run(['cc', '-std=c11', '-O2', '-I', str(tmp_path), '-I', str(fixture),
                    str(fixture / 'compaction.c'), '-o', str(binary)], check=True)
    subprocess.run([binary], check=True, timeout=90)
