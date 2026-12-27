"""Relay config must not be destroyed by partial or failed NVM operations."""
import subprocess
from pathlib import Path
from typing import Iterator

import pytest

from tests.client import StubProc
from tests.conftest import Device
from tests.zcl_consts import (
    ZCL_ATTR_ONOFF,
    ZCL_ATTR_ONOFF_INDICATOR_MODE,
    ZCL_ATTR_ONOFF_INDICATOR_STATE,
    ZCL_CLUSTER_ON_OFF,
    ZCL_ONOFF_INDICATOR_MODE_MANUAL,
)

# The fixes are built into the TS0726 Router only; its first relay is endpoint 4.
CONFIG = 'iedhxgyi;TS0726-3-BS;LC4;SB1u;RC2;IC0;SB7u;RC3;ID7;SB4u;RD2;IB5;M;'
RELAY_RECORD = Path('stub_nvm_data/item_09.bin')
STORED = bytes([1, 0xFF, 4, 1])  # On, restore previous, binding-status LED, LED on.


@pytest.fixture(scope='module')
def guarded_stub() -> Iterator[None]:
    subprocess.run(['make', '-C', 'src/stub', 'build', 'DEVICE_CONFIG_GUARD=BSEED_TS0726_3GANG'], check=True)
    yield
    subprocess.run(['make', '-C', 'src/stub', 'build'], check=True)


pytestmark = pytest.mark.usefixtures('guarded_stub')


def seed() -> None:
    RELAY_RECORD.parent.mkdir(parents=True, exist_ok=True)
    RELAY_RECORD.write_bytes(STORED)


def test_transient_startup_read_error_must_not_overwrite_indicator(monkeypatch: pytest.MonkeyPatch) -> None:
    seed()
    monkeypatch.setenv('STUB_NVM_FAIL_READ', '9@1')
    with StubProc(device_config=CONFIG) as proc:
        device = Device(proc)
        # An unrelated indicator-state write must never rewrite the stale,
        # default-filled config after the original record failed to load.
        device.write_zigbee_attr(4, ZCL_CLUSTER_ON_OFF,
                                 ZCL_ATTR_ONOFF_INDICATOR_STATE, '0')
        assert RELAY_RECORD.read_bytes() == STORED
    monkeypatch.delenv('STUB_NVM_FAIL_READ')
    with StubProc(device_config=CONFIG) as proc:
        device = Device(proc)
        assert device.read_zigbee_attr(4, ZCL_CLUSTER_ON_OFF,
                                       ZCL_ATTR_ONOFF_INDICATOR_MODE) == '4'


def test_only_one_boot_read_is_used_for_relay_and_indicator(monkeypatch: pytest.MonkeyPatch) -> None:
    seed()
    # The historical code did a SECOND read after applying the first read's
    # data; failure of that second read suppressed previous-state restoration.
    monkeypatch.setenv('STUB_NVM_FAIL_READ', '9@2')
    with StubProc(device_config=CONFIG) as proc:
        device = Device(proc)
        assert device.read_zigbee_attr(4, ZCL_CLUSTER_ON_OFF, ZCL_ATTR_ONOFF) == '1'
        assert device.read_zigbee_attr(4, ZCL_CLUSTER_ON_OFF,
                                       ZCL_ATTR_ONOFF_INDICATOR_MODE) == '4'
        assert RELAY_RECORD.read_bytes() == STORED


def test_boot_restoration_does_not_consume_a_config_write(monkeypatch: pytest.MonkeyPatch) -> None:
    seed()
    monkeypatch.setenv('STUB_NVM_FAIL_WRITE', '9@1')
    with StubProc(device_config=CONFIG) as proc:
        device = Device(proc)
        assert device.read_zigbee_attr(4, ZCL_CLUSTER_ON_OFF, ZCL_ATTR_ONOFF) == '1'
        device.write_zigbee_attr(4, ZCL_CLUSTER_ON_OFF,
                                 ZCL_ATTR_ONOFF_INDICATOR_MODE,
                                 ZCL_ONOFF_INDICATOR_MODE_MANUAL)
        # First genuine user write is deliberately failed; startup must not
        # have exhausted the fault and let the new mode slip through.
        assert RELAY_RECORD.read_bytes() == STORED


def test_all_three_indicator_modes_survive_ordinary_restart() -> None:
    config = CONFIG
    RELAY_RECORD.parent.mkdir(parents=True, exist_ok=True)
    for idx, mode in enumerate((4, 4, 3)):
        RELAY_RECORD.with_name(f'item_{9+idx:02x}.bin').write_bytes(bytes([0, 0xFF, mode, 0]))
    with StubProc(device_config=config) as proc:
        device = Device(proc)
        for endpoint, mode in ((4, 4), (5, 4), (6, 3)):
            assert device.read_zigbee_attr(endpoint, ZCL_CLUSTER_ON_OFF,
                                           ZCL_ATTR_ONOFF_INDICATOR_MODE) == str(mode)
    with StubProc(device_config=config) as proc:
        device = Device(proc)
        for endpoint, mode in ((4, 4), (5, 4), (6, 3)):
            assert device.read_zigbee_attr(endpoint, ZCL_CLUSTER_ON_OFF,
                                           ZCL_ATTR_ONOFF_INDICATOR_MODE) == str(mode)
            assert RELAY_RECORD.with_name(f'item_{9+endpoint-4:02x}.bin').read_bytes()[2] == mode
