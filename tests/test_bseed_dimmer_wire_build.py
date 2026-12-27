"""Offline check of the direct swBuildId read; never connects to a network."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
from bseed_z2m_device_state import parse_basic_build


def reply(build=b'1.1.11-bseedboot1', address=4660, status=0):
    frame = bytes([0x18, 1, 1, 0x00, 0x40, status, 0x42, len(build)]) + build
    return {'status': 'ok', 'data': {'address': address, 'endpoint': 1, 'clusterID': 0,
                                     'data': {'type': 'Buffer', 'data': list(frame)}}}


def test_build_is_read_from_the_targets_own_answer():
    assert parse_basic_build(reply(), 4660) == '1.1.11-bseedboot1'


@pytest.mark.parametrize('bad', [reply(address=1), reply(status=0x86), {'status': 'error', 'error': 'timeout'}])
def test_other_device_failed_attribute_or_error_is_refused(bad):
    with pytest.raises(ValueError):
        parse_basic_build(bad, 4660)
