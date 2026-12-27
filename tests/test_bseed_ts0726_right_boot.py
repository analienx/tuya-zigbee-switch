"""Prove the exact TS0726 RIGHT non-latching feed avoids a GPIO OFF->ON pulse."""
import subprocess
from pathlib import Path
from typing import Iterator

import pytest
from tests.client import StubProc
from tests.conftest import Device
from tests.zcl_consts import ZCL_CLUSTER_ON_OFF, ZCL_ATTR_ONOFF

CONFIG = 'iedhxgyi;TS0726-3-BS;LC4;SB1u;RC2;IC0;SB7u;RC3;ID7;SB4u;RD2;IB5;M;'
RECORD = Path('stub_nvm_data/item_0b.bin')
POLICY = Path('stub_nvm_data/item_25.bin')


@pytest.fixture(scope='module')
def guarded_stub() -> Iterator[None]:
    subprocess.run(['make', '-C', 'src/stub', 'build', 'DEVICE_CONFIG_GUARD=BSEED_TS0726_3GANG'], check=True)
    yield
    subprocess.run(['make', '-C', 'src/stub', 'build'], check=True)


def first_enable(device: Device, pin: str) -> int:
    r = device.p.exec('read_pin_init ' + str(device._parse_pin(pin)))
    assert r.ok, f'{pin} never enabled'
    return int(r.payload['value'])


@pytest.mark.parametrize('stored_on,startup,physical,first,final', [
    (1, 255, 0, 1, 1),   # actual live configuration: previous ON, attached
    (1, 1, 0, 1, 1),     # explicitly ON, attached
    (0, 255, 0, 0, 0),   # previous OFF, attached
    (1, 0, 0, 0, 0),     # startup OFF wins over historical ON
    (1, 2, 0, 0, 0),     # toggle historical ON -> OFF, no pre-energization
    (1, 255, 1, 1, 1),   # detached-ON retains its existing physical policy
    (1, 255, 2, 0, 0),   # detached-OFF retains its existing physical policy
])
def test_right_first_enable_matches_guarded_startup(
    guarded_stub, stored_on, startup, physical, first, final,
):
    RECORD.parent.mkdir(exist_ok=True)
    RECORD.write_bytes(bytes([stored_on, startup, 3, 1]))
    POLICY.write_bytes(bytes([physical]))
    with StubProc(device_config=CONFIG) as proc:
        device = Device(proc)
        assert first_enable(device, 'D2') == first
        assert int(device.get_gpio('D2', refresh=True)) == final
        assert int(device.read_zigbee_attr(6, ZCL_CLUSTER_ON_OFF, ZCL_ATTR_ONOFF)) == (
            0 if startup in (0, 2) else stored_on if startup == 255 else 1
        )


def test_right_unreadable_config_still_defaults_electrically_off(guarded_stub, monkeypatch):
    RECORD.parent.mkdir(exist_ok=True)
    RECORD.write_bytes(bytes([1, 255, 3, 1]))
    POLICY.write_bytes(bytes([0]))
    monkeypatch.setenv('STUB_NVM_FAIL_READ', '11@1')
    with StubProc(device_config=CONFIG) as proc:
        device = Device(proc)
        assert first_enable(device, 'D2') == 0


def test_attached_left_is_not_preenergized_by_right_only_guard(guarded_stub):
    RECORD.parent.mkdir(exist_ok=True)
    Path('stub_nvm_data/item_09.bin').write_bytes(bytes([1, 255, 4, 1]))
    Path('stub_nvm_data/item_23.bin').write_bytes(bytes([0]))
    with StubProc(device_config=CONFIG) as proc:
        device = Device(proc)
        assert first_enable(device, 'C2') == 0
        assert int(device.read_zigbee_attr(4, ZCL_CLUSTER_ON_OFF, ZCL_ATTR_ONOFF)) == 1
