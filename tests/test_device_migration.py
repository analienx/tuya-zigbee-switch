"""Crash-safe transaction tests for the BSEED TS0726-3-BS swapped-pin migration.

The firmware-side migration is a phased transaction (see
``src/device_config/device_migration.c``): every durable write boundary must
leave the NVM in a state that is safe under either pin map, and every crash or
injected NVM failure must resume to a safe state on the next boot.

NV layout used by the tests (see ``src/device_config/nvm_items.h``):

- item 0x02: device config (uint16 length prefix + data, 130 bytes total)
- item 0x09 + relay_idx: relay cluster record (on_off, startup_mode,
  indicator_led_mode, indicator_led_on)
- item 0x23 + relay_idx: physical relay mode (uint8)
- item 0x28: migration marker (uint32 state)
"""

import os
import shutil
import struct
import subprocess
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pytest

from tests.client import StubProc
from tests.conftest import Device
from tests.zcl_consts import (
    ZCL_ATTR_BASIC_DEVICE_CONFIG,
    ZCL_ATTR_ONOFF,
    ZCL_ATTR_ONOFF_INDICATOR_MODE,
    ZCL_ATTR_ONOFF_INDICATOR_STATE,
    ZCL_ATTR_ONOFF_PHYSICAL_RELAY_MODE,
    ZCL_CLUSTER_BASIC,
    ZCL_CLUSTER_ON_OFF,
    ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED,
    ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF,
    ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON,
)

SWAPPED_CONFIG = (
    "iedhxgyi;TS0726-3-BS;LC4;SB1u;RC0;IC2;SB7u;RD7;IC3;SB4u;RD2;IB5;M;"
)
CANONICAL_CONFIG = (
    "iedhxgyi;TS0726-3-BS;LC4;SB1u;RC2;IC0;SB7u;RC3;ID7;SB4u;RD2;IB5;M;"
)
UNRELATED_CONFIG = "StubManufacturer;StubDevice;LC0;SA0u;RB0;IA1;M;"

# Endpoints: three switches (EP1-3), then three relays (EP4-6).
RELAY_LEFT_ENDPOINT = 4  # relay_idx 0, swapped
RELAY_MIDDLE_ENDPOINT = 5  # relay_idx 1, swapped
RELAY_RIGHT_ENDPOINT = 6  # relay_idx 2, canonical in both forms

INDICATOR_MODE_MANUAL = 2
INDICATOR_MODE_SAME = 0
INDICATOR_ON = 1

# Mains (physically energised) and panel-LED pins per pin map.
MAINS_LEFT_PIN = "C2"
MAINS_MIDDLE_PIN = "C3"
MAINS_RIGHT_PIN = "D2"
LED_LEFT_PIN = "C0"
LED_MIDDLE_PIN = "D7"
LED_RIGHT_PIN = "B5"

NV_CONFIG_ITEM = 0x02
NV_CONFIG_SIZE = 2 + 128
NV_RELAY_RECORD_BASE = 0x09  # 3 + MAX_SWITCHES(5) + 1 + relay_idx
NV_PHYSICAL_MODE_BASE = 0x23  # 35 + relay_idx
NV_MARKER_ITEM = 0x28  # 40

MIG_NONE = 0
MIG_FORWARD_IN_PROGRESS = 1
MIG_FORWARD_COMPLETE = 2
MIG_REVERT_IN_PROGRESS = 3

STUB_BINARY = Path("build/stub/stub_device")


def build_stub(**flags: str | None) -> None:
    if shutil.which("make") is None:
        pytest.skip("make is required to build the stub device")
    env = dict(os.environ)
    env.update({key: value for key, value in flags.items() if value is not None})
    subprocess.run(
        ["make", "-C", "src/stub", "build"],
        check=True,
        env=env,
        stdout=subprocess.DEVNULL,
    )


@pytest.fixture(scope="module")
def forward_stub() -> Iterator[None]:
    build_stub(MIGRATION_FROM_CONFIG=SWAPPED_CONFIG, MIGRATION_TO_CONFIG=CANONICAL_CONFIG)
    yield
    build_stub()


@contextmanager
def booted(device_config: str | None = None) -> Iterator[Device]:
    """Boot the stub. ``device_config=None`` keeps whatever NV already holds."""
    with StubProc(device_config=device_config) as proc:
        yield Device(proc)


def nv_path(item: int) -> Path:
    return Path("stub_nvm_data") / f"item_{item:02x}.bin"


def write_nv(item: int, payload: bytes) -> None:
    path = nv_path(item)
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(payload)


def read_nv(item: int) -> bytes | None:
    path = nv_path(item)
    return path.read_bytes() if path.exists() else None


def seed_config(config: str) -> None:
    payload = struct.pack("<H", len(config)) + config.encode()
    write_nv(NV_CONFIG_ITEM, payload.ljust(NV_CONFIG_SIZE, b"\x00"))


def seed_marker(state: int) -> None:
    write_nv(NV_MARKER_ITEM, struct.pack("<I", state))


def read_marker() -> int | None:
    raw = read_nv(NV_MARKER_ITEM)
    return struct.unpack("<I", raw)[0] if raw is not None else None


def seed_relay_record(
    relay_idx: int,
    on_off: int = 0,
    startup_mode: int = 0,
    indicator_mode: int = INDICATOR_MODE_SAME,
    indicator_on: int = 0,
) -> None:
    write_nv(
        NV_RELAY_RECORD_BASE + relay_idx,
        bytes([on_off, startup_mode, indicator_mode, indicator_on]),
    )


def seed_physical_mode(relay_idx: int, mode: int) -> None:
    write_nv(NV_PHYSICAL_MODE_BASE + relay_idx, bytes([mode]))


def read_config(device: Device) -> str:
    return device.read_zigbee_attr(
        1, ZCL_CLUSTER_BASIC, ZCL_ATTR_BASIC_DEVICE_CONFIG
    )


def read_physical_mode(device: Device, endpoint: int) -> int:
    return int(
        device.read_zigbee_attr(
            endpoint, ZCL_CLUSTER_ON_OFF, ZCL_ATTR_ONOFF_PHYSICAL_RELAY_MODE
        )
    )


def read_indicator_mode(device: Device, endpoint: int) -> int:
    return int(
        device.read_zigbee_attr(
            endpoint, ZCL_CLUSTER_ON_OFF, ZCL_ATTR_ONOFF_INDICATOR_MODE
        )
    )


def read_indicator_state(device: Device, endpoint: int) -> int:
    return int(
        device.read_zigbee_attr(
            endpoint, ZCL_CLUSTER_ON_OFF, ZCL_ATTR_ONOFF_INDICATOR_STATE
        )
    )


def assert_forward_complete(device: Device) -> None:
    assert read_config(device) == CANONICAL_CONFIG
    assert (
        read_physical_mode(device, RELAY_LEFT_ENDPOINT)
        == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON
    )
    assert (
        read_physical_mode(device, RELAY_MIDDLE_ENDPOINT)
        == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON
    )
    assert (
        read_physical_mode(device, RELAY_RIGHT_ENDPOINT)
        == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON
    )
    # Firmware stops at the electrical-safety boundary. LEFT/MIDDLE stay
    # MANUAL+ON until post-OTA readback + operator continuity proof authorizes
    # the separate panel-LED transition to SAME.
    assert (
        read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
        == INDICATOR_MODE_MANUAL
    )
    assert read_indicator_state(device, RELAY_LEFT_ENDPOINT) == INDICATOR_ON
    assert (
        read_indicator_mode(device, RELAY_MIDDLE_ENDPOINT)
        == INDICATOR_MODE_MANUAL
    )
    assert read_indicator_state(device, RELAY_MIDDLE_ENDPOINT) == INDICATOR_ON
    assert read_marker() == MIG_FORWARD_COMPLETE


def assert_blocked_no_parse(device: Device) -> None:
    """BLOCK_INIT: parse_config() must not have run at all."""
    res = device.p.exec("zcl_read 1 0x0000 0xFF00")
    assert not res.ok, "parse_config() ran despite BLOCK_INIT"
    # Mains contacts stay at power-on defaults: no unsafe initialization.
    assert not device.get_gpio(MAINS_LEFT_PIN, refresh=True)
    assert not device.get_gpio(MAINS_MIDDLE_PIN, refresh=True)
    assert not device.get_gpio(MAINS_RIGHT_PIN, refresh=True)


def read_config_file() -> str:
    raw = read_nv(NV_CONFIG_ITEM)
    assert raw is not None
    size = struct.unpack("<H", raw[:2])[0]
    return raw[2 : 2 + size].decode()



def test_forward_migration_full_transaction(forward_stub: None) -> None:
    with booted(SWAPPED_CONFIG) as device:
        assert_forward_complete(device)
        # Canonical C0/D7 are now panel LEDs, but migration deliberately
        # leaves LEFT/MIDDLE in MANUAL+ON. The later SAME transition is an
        # operator-gated step after real-device continuity proof.
        assert (
            read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
            == INDICATOR_MODE_MANUAL
        )
        assert read_indicator_state(device, RELAY_LEFT_ENDPOINT) == INDICATOR_ON
        assert (
            read_indicator_mode(device, RELAY_MIDDLE_ENDPOINT)
            == INDICATOR_MODE_MANUAL
        )
        assert read_indicator_state(device, RELAY_MIDDLE_ENDPOINT) == INDICATOR_ON
        assert device.get_gpio(LED_LEFT_PIN, refresh=True)
        assert device.get_gpio(LED_MIDDLE_PIN, refresh=True)
        # All smart-light mains feeds stay energised even with virtual state off.
        assert device.get_gpio(MAINS_LEFT_PIN, refresh=True)
        assert device.get_gpio(MAINS_MIDDLE_PIN, refresh=True)
        assert device.get_gpio(MAINS_RIGHT_PIN, refresh=True)
        for endpoint, pin in (
            (RELAY_LEFT_ENDPOINT, MAINS_LEFT_PIN),
            (RELAY_MIDDLE_ENDPOINT, MAINS_MIDDLE_PIN),
            (RELAY_RIGHT_ENDPOINT, MAINS_RIGHT_PIN),
        ):
            device.zcl_relay_off(endpoint)
            assert device.get_gpio(pin, refresh=True)


def test_forward_is_one_shot_for_hand_reverted_config(forward_stub: None) -> None:
    with booted(SWAPPED_CONFIG):
        assert read_marker() == MIG_FORWARD_COMPLETE

    # A later manual write of the swapped config must NOT re-trigger the
    # migration: FORWARD_COMPLETE makes it strictly one-shot.
    seed_config(SWAPPED_CONFIG)

    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_marker() == MIG_FORWARD_COMPLETE


def test_forward_resumes_after_crash_after_in_progress(forward_stub: None) -> None:
    seed_config(SWAPPED_CONFIG)
    seed_marker(MIG_FORWARD_IN_PROGRESS)

    with booted() as device:
        assert_forward_complete(device)


def test_forward_resumes_after_crash_after_left_mode_write(
    forward_stub: None,
) -> None:
    seed_config(SWAPPED_CONFIG)
    seed_marker(MIG_FORWARD_IN_PROGRESS)
    seed_physical_mode(0, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)

    with booted() as device:
        assert_forward_complete(device)


def test_forward_resumes_after_crash_after_two_mode_writes(
    forward_stub: None,
) -> None:
    seed_config(SWAPPED_CONFIG)
    seed_marker(MIG_FORWARD_IN_PROGRESS)
    seed_physical_mode(0, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)
    seed_physical_mode(1, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)

    with booted() as device:
        assert_forward_complete(device)


def test_forward_resumes_after_crash_after_all_three_mode_writes(
    forward_stub: None,
) -> None:
    seed_config(SWAPPED_CONFIG)
    seed_marker(MIG_FORWARD_IN_PROGRESS)
    for relay_idx in range(3):
        seed_physical_mode(
            relay_idx, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON
        )

    with booted() as device:
        assert_forward_complete(device)


def test_forward_resumes_after_crash_after_config_write(forward_stub: None) -> None:
    seed_config(CANONICAL_CONFIG)
    seed_marker(MIG_FORWARD_IN_PROGRESS)
    seed_physical_mode(0, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)
    seed_physical_mode(1, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)
    seed_physical_mode(2, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)

    # Canonical + IN_PROGRESS must NOT be treated as a skip: the transaction
    # re-ensures safety and then completes.
    with booted() as device:
        assert_forward_complete(device)


def test_forward_blocks_on_foreign_config_under_in_progress(
    forward_stub: None,
) -> None:
    seed_config(UNRELATED_CONFIG)
    seed_marker(MIG_FORWARD_IN_PROGRESS)
    before = {item: read_nv(item) for item in (NV_CONFIG_ITEM, NV_MARKER_ITEM)}

    with booted() as device:
        # Protected invariant failure: BLOCK_INIT, never parse, never mutate.
        assert_blocked_no_parse(device)

    assert {item: read_nv(item) for item in (NV_CONFIG_ITEM, NV_MARKER_ITEM)} == before


def test_forward_blocks_on_corrupt_marker(forward_stub: None) -> None:
    seed_config(SWAPPED_CONFIG)
    seed_marker(0xDEADBEEF)
    before = {item: read_nv(item) for item in (NV_CONFIG_ITEM, NV_MARKER_ITEM)}

    with booted() as device:
        # Corruption must fail closed, never be treated as "absent".
        assert_blocked_no_parse(device)

    assert {item: read_nv(item) for item in (NV_CONFIG_ITEM, NV_MARKER_ITEM)} == before


def test_forward_blocks_when_indicator_safety_write_fails(
    forward_stub: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_config(SWAPPED_CONFIG)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_SAME)
    seed_relay_record(1, indicator_mode=INDICATOR_MODE_SAME)
    monkeypatch.setenv("STUB_NVM_FAIL_WRITE", "9@1")

    with booted() as device:
        # Swapped map active with unproven (unsafe SAME) indicator NVM and a
        # failed safety write: parse_config() must not run.
        assert_blocked_no_parse(device)

    monkeypatch.delenv("STUB_NVM_FAIL_WRITE")

    with booted() as device:
        assert_forward_complete(device)
        assert device.get_gpio(MAINS_LEFT_PIN, refresh=True)


def test_forward_forces_preexisting_mode_to_detached_on(
    forward_stub: None,
) -> None:
    # ATTACHED, DETACHED_OFF and an invalid byte must all be overwritten -
    # the migration is the authorization to establish DETACHED_ON exactly.
    for pre_mode in (
        ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED,
        ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF,
        0xAB,
    ):
        seed_config(SWAPPED_CONFIG)
        seed_physical_mode(0, pre_mode)
        seed_physical_mode(1, pre_mode)
        # Each loop iteration simulates a fresh device: drop the marker the
        # previous iteration's completed transaction left behind.
        nv_path(NV_MARKER_ITEM).unlink(missing_ok=True)

        with booted() as device:
            assert_forward_complete(device)


def test_revert_blocks_on_foreign_config_byte_identical(forward_stub: None) -> None:
    seed_config(UNRELATED_CONFIG)
    seed_marker(MIG_FORWARD_COMPLETE)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_SAME)
    seed_physical_mode(0, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)
    watched = (NV_CONFIG_ITEM, NV_RELAY_RECORD_BASE, NV_PHYSICAL_MODE_BASE, NV_MARKER_ITEM)
    before = {item: read_nv(item) for item in watched}

    build_revert_image()
    with booted() as device:
        assert_blocked_no_parse(device)

    assert {item: read_nv(item) for item in watched} == before


def test_revert_blocks_on_corrupt_marker(forward_stub: None) -> None:
    seed_config(CANONICAL_CONFIG)
    seed_marker(0x7FFFFFFF)
    before = {item: read_nv(item) for item in (NV_CONFIG_ITEM, NV_MARKER_ITEM)}

    build_revert_image()
    with booted() as device:
        assert_blocked_no_parse(device)

    assert {item: read_nv(item) for item in (NV_CONFIG_ITEM, NV_MARKER_ITEM)} == before



def test_forward_skips_fresh_canonical_device(forward_stub: None) -> None:
    seed_config(CANONICAL_CONFIG)

    with booted() as device:
        # A factory-canonical device (no marker) is not ours to touch.
        assert read_config(device) == CANONICAL_CONFIG
        assert read_marker() is None
        assert read_nv(NV_PHYSICAL_MODE_BASE) is None


def test_forward_blocks_on_canonical_mode_write_failure(
    forward_stub: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # CRITICAL 8: canonical + FORWARD_IN_PROGRESS + failed mode write must
    # never parse - C2/C3 are R and DETACHED_ON is unproven.
    for pre_mode in (None, ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED):
        build_forward_image()
        seed_config(CANONICAL_CONFIG)
        seed_marker(MIG_FORWARD_IN_PROGRESS)
        if pre_mode is not None:
            seed_physical_mode(0, pre_mode)
            seed_physical_mode(1, pre_mode)

        monkeypatch.setenv("STUB_NVM_FAIL_WRITE", "0x23@1")
        with booted() as device:
            assert_blocked_no_parse(device)
        monkeypatch.delenv("STUB_NVM_FAIL_WRITE")

        with booted() as device:
            assert_forward_complete(device)


def test_forward_complete_preserves_valid_user_physical_modes(
    forward_stub: None,
) -> None:
    run_forward_migration()

    # These represent valid user choices made through the writable 0xff03
    # attribute after migration. Completed-state boot validation must not
    # overwrite them back to the migration default.
    seed_physical_mode(0, ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED)
    seed_physical_mode(1, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF)
    seed_physical_mode(2, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)

    build_forward_image()
    with booted() as device:
        assert (
            read_physical_mode(device, RELAY_LEFT_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED
        )
        assert (
            read_physical_mode(device, RELAY_MIDDLE_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF
        )
        assert (
            read_physical_mode(device, RELAY_RIGHT_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON
        )
        assert read_marker() == MIG_FORWARD_COMPLETE


def test_forward_complete_preserves_user_indicator_mode(
    forward_stub: None,
) -> None:
    run_forward_migration()

    # MANUAL+ON is the migration safety default. After the operator has
    # physically proved continuity, SAME is a valid user choice and completed
    # migration boots must preserve it rather than restoring MANUAL.
    seed_relay_record(
        0,
        indicator_mode=INDICATOR_MODE_SAME,
        indicator_on=0,
    )

    build_forward_image()
    with booted() as device:
        assert (
            read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
            == INDICATOR_MODE_SAME
        )
        # SAME is the post-continuity user mode: the panel LED follows the
        # current LOGICAL relay state. indicator_on is only authoritative in
        # MANUAL mode, so completed-state boot must not force the old migration
        # safety value ON after the operator has selected SAME.
        logical_state = int(
            device.read_zigbee_attr(
                RELAY_LEFT_ENDPOINT, ZCL_CLUSTER_ON_OFF, ZCL_ATTR_ONOFF
            )
        )
        assert (
            read_indicator_state(device, RELAY_LEFT_ENDPOINT) == logical_state
        )
        assert read_marker() == MIG_FORWARD_COMPLETE


def test_forward_has_no_post_canonical_indicator_write_before_physical_proof(
    forward_stub: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    build_forward_image()

    # item 9 write #1 is the required pre-canonical MANUAL+ON safety write.
    # A hypothetical write #2 would be the forbidden automatic transition to
    # SAME. Fail that second write: migration must still COMPLETE because no
    # second indicator write is attempted by firmware.
    monkeypatch.setenv("STUB_NVM_FAIL_WRITE", "9@2")
    with booted(SWAPPED_CONFIG) as device:
        assert_forward_complete(device)
        assert (
            read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
            == INDICATOR_MODE_MANUAL
        )
        assert read_indicator_state(device, RELAY_LEFT_ENDPOINT) == INDICATOR_ON
        assert (
            read_indicator_mode(device, RELAY_MIDDLE_ENDPOINT)
            == INDICATOR_MODE_MANUAL
        )
        assert read_indicator_state(device, RELAY_MIDDLE_ENDPOINT) == INDICATOR_ON
        assert device.get_gpio(MAINS_LEFT_PIN, refresh=True)
        assert device.get_gpio(MAINS_MIDDLE_PIN, refresh=True)
        assert device.get_gpio(MAINS_RIGHT_PIN, refresh=True)

    monkeypatch.delenv("STUB_NVM_FAIL_WRITE")

def test_forward_complete_state_reproves_detached_on(forward_stub: None) -> None:
    run_forward_migration()
    # Simulate a later corruption/deletion of a safety-critical slot.
    nv_path(NV_PHYSICAL_MODE_BASE).unlink()

    build_forward_image()
    with booted() as device:
        # FORWARD_COMPLETE repairs a missing/corrupt slot to the safe
        # DETACHED_ON default, but preserves valid user-selected modes.
        assert_forward_complete(device)


def test_forward_blocks_when_completed_state_mode_write_fails(
    forward_stub: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_forward_migration()
    nv_path(NV_PHYSICAL_MODE_BASE).unlink()

    build_forward_image()
    monkeypatch.setenv("STUB_NVM_FAIL_WRITE", "0x23@1")
    with booted() as device:
        assert_blocked_no_parse(device)
    monkeypatch.delenv("STUB_NVM_FAIL_WRITE")

    with booted() as device:
        assert_forward_complete(device)


@pytest.mark.parametrize(
    "pre_mode",
    [
        None,  # slot absent
        ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED,
        ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF,
        0xAB,  # invalid byte
    ],
)
def test_revert_canonical_forces_modes_to_detached_on(
    forward_stub: None, pre_mode: int | None
) -> None:
    # CRITICAL 9: recovery on the canonical map must prove DETACHED_ON from
    # current state, not from the historical FORWARD_COMPLETE marker.
    seed_config(CANONICAL_CONFIG)
    seed_marker(MIG_FORWARD_COMPLETE)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_SAME)
    seed_relay_record(1, indicator_mode=INDICATOR_MODE_SAME)
    if pre_mode is not None:
        seed_physical_mode(0, pre_mode)
        seed_physical_mode(1, pre_mode)

    build_revert_image()
    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_nv(NV_PHYSICAL_MODE_BASE) is None
        assert read_marker() is None
        assert (
            read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
            == INDICATOR_MODE_MANUAL
        )
        assert device.get_gpio(MAINS_LEFT_PIN, refresh=True)


def test_revert_blocks_when_canonical_mode_write_fails(
    forward_stub: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_config(CANONICAL_CONFIG)
    seed_marker(MIG_FORWARD_COMPLETE)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_SAME)

    build_revert_image()
    monkeypatch.setenv("STUB_NVM_FAIL_WRITE", "0x23@1")
    with booted() as device:
        assert_blocked_no_parse(device)
    monkeypatch.delenv("STUB_NVM_FAIL_WRITE")

    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_marker() is None


def test_forward_retries_when_config_write_fails(
    forward_stub: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    build_forward_image()  # a preceding revert test may have swapped the binary
    # Write #1 to item 0x02 is the stub's own config seed; #2 is the
    # migration's canonical write.
    monkeypatch.setenv("STUB_NVM_FAIL_WRITE", "2@2")

    with booted(SWAPPED_CONFIG) as device:
        # Safe partial: parse runs on swapped + verified MANUAL/ON.
        assert read_config(device) == SWAPPED_CONFIG
        assert read_marker() == MIG_FORWARD_IN_PROGRESS
        assert (
            read_physical_mode(device, RELAY_LEFT_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON
        )
        assert device.get_gpio(MAINS_LEFT_PIN, refresh=True)

    monkeypatch.delenv("STUB_NVM_FAIL_WRITE")

    with booted() as device:
        assert_forward_complete(device)


def test_forward_retries_when_physical_mode_write_fails(
    forward_stub: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    build_forward_image()
    monkeypatch.setenv("STUB_NVM_FAIL_WRITE", "0x23@1")

    with booted(SWAPPED_CONFIG) as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_marker() == MIG_FORWARD_IN_PROGRESS
        assert read_nv(NV_PHYSICAL_MODE_BASE) is None

    monkeypatch.delenv("STUB_NVM_FAIL_WRITE")

    with booted() as device:
        assert_forward_complete(device)


def test_forward_retries_when_complete_marker_write_fails(
    forward_stub: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    build_forward_image()
    # Marker writes: #1 = FORWARD_IN_PROGRESS, #2 = FORWARD_COMPLETE.
    monkeypatch.setenv("STUB_NVM_FAIL_WRITE", "40@2")

    with booted(SWAPPED_CONFIG) as device:
        assert read_config(device) == CANONICAL_CONFIG
        assert read_marker() == MIG_FORWARD_IN_PROGRESS
        assert (
            read_physical_mode(device, RELAY_MIDDLE_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON
        )
        assert (
            read_physical_mode(device, RELAY_RIGHT_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON
        )

    monkeypatch.delenv("STUB_NVM_FAIL_WRITE")

    with booted() as device:
        assert_forward_complete(device)


def test_plain_build_does_not_migrate() -> None:
    build_stub()  # plain build: no migration defines

    with booted(SWAPPED_CONFIG) as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_marker() is None
        assert (
            read_physical_mode(device, RELAY_LEFT_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED
        )


def build_forward_image() -> None:
    build_stub(MIGRATION_FROM_CONFIG=SWAPPED_CONFIG, MIGRATION_TO_CONFIG=CANONICAL_CONFIG)


def build_revert_image() -> None:
    build_stub(
        MIGRATION_FROM_CONFIG=SWAPPED_CONFIG,
        MIGRATION_TO_CONFIG=CANONICAL_CONFIG,
        MIGRATION_REVERT="1",
    )


def run_forward_migration() -> None:
    """Build the forward image and migrate a fresh swapped device."""
    build_forward_image()
    with booted(SWAPPED_CONFIG):
        assert read_marker() == MIG_FORWARD_COMPLETE


def test_revert_restores_swapped_state() -> None:
    run_forward_migration()
    build_revert_image()

    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert (
            read_physical_mode(device, RELAY_LEFT_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED
        )
        assert (
            read_physical_mode(device, RELAY_MIDDLE_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED
        )
        assert (
            read_physical_mode(device, RELAY_RIGHT_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED
        )
        assert (
            read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
            == INDICATOR_MODE_MANUAL
        )
        assert (
            read_indicator_state(device, RELAY_LEFT_ENDPOINT) == INDICATOR_ON
        )
        assert read_marker() is None
        # Mains stays energised via MANUAL + ON indicator; LEDs off (attached).
        assert device.get_gpio(MAINS_LEFT_PIN, refresh=True)
        assert device.get_gpio(MAINS_MIDDLE_PIN, refresh=True)
        assert not device.get_gpio(LED_LEFT_PIN, refresh=True)
        assert not device.get_gpio(LED_MIDDLE_PIN, refresh=True)


def test_revert_forces_indicator_safety_after_same_mode() -> None:
    run_forward_migration()

    # During canonical operation the operator changes the indicator mode to
    # SAME on EP4 (the exact hazard precondition for rollback).
    build_forward_image()
    with booted() as device:
        device.write_zigbee_attr(
            RELAY_LEFT_ENDPOINT, ZCL_CLUSTER_ON_OFF,
            ZCL_ATTR_ONOFF_INDICATOR_MODE, INDICATOR_MODE_SAME,
        )

    build_revert_image()
    with booted() as device:
        # Revert must restore MANUAL + ON BEFORE mapping the indicator back
        # onto the mains relays.
        assert (
            read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
            == INDICATOR_MODE_MANUAL
        )
        assert (
            read_indicator_state(device, RELAY_LEFT_ENDPOINT) == INDICATOR_ON
        )
        assert read_config(device) == SWAPPED_CONFIG
        assert read_marker() is None
        assert device.get_gpio(MAINS_LEFT_PIN, refresh=True)


def test_revert_resumes_after_in_progress() -> None:
    seed_config(CANONICAL_CONFIG)
    seed_marker(MIG_REVERT_IN_PROGRESS)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_SAME)
    seed_relay_record(1, indicator_mode=INDICATOR_MODE_SAME)
    seed_physical_mode(0, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)
    seed_physical_mode(1, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)

    build_revert_image()
    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert (
            read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
            == INDICATOR_MODE_MANUAL
        )
        assert read_nv(NV_PHYSICAL_MODE_BASE) is None
        assert read_marker() is None


def test_revert_resumes_after_safety_write() -> None:
    seed_config(CANONICAL_CONFIG)
    seed_marker(MIG_REVERT_IN_PROGRESS)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_MANUAL, indicator_on=1)
    seed_relay_record(1, indicator_mode=INDICATOR_MODE_MANUAL, indicator_on=1)
    seed_physical_mode(0, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)
    seed_physical_mode(1, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)

    build_revert_image()
    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_nv(NV_PHYSICAL_MODE_BASE) is None
        assert read_marker() is None


def test_revert_resumes_after_swapped_config_write() -> None:
    seed_config(SWAPPED_CONFIG)
    seed_marker(MIG_REVERT_IN_PROGRESS)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_MANUAL, indicator_on=1)
    seed_relay_record(1, indicator_mode=INDICATOR_MODE_MANUAL, indicator_on=1)
    seed_physical_mode(0, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)
    seed_physical_mode(1, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)

    build_revert_image()
    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_nv(NV_PHYSICAL_MODE_BASE) is None
        assert read_marker() is None


def test_revert_resumes_after_partial_mode_delete() -> None:
    seed_config(SWAPPED_CONFIG)
    seed_marker(MIG_REVERT_IN_PROGRESS)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_MANUAL, indicator_on=1)
    seed_relay_record(1, indicator_mode=INDICATOR_MODE_MANUAL, indicator_on=1)
    seed_physical_mode(1, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON)

    build_revert_image()
    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_nv(NV_PHYSICAL_MODE_BASE) is None
        assert read_nv(NV_PHYSICAL_MODE_BASE + 1) is None
        assert read_nv(NV_PHYSICAL_MODE_BASE + 2) is None
        assert read_marker() is None


def test_revert_retries_when_mode_delete_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_forward_migration()
    build_revert_image()

    monkeypatch.setenv("STUB_NVM_FAIL_DELETE", "0x23@1")

    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_marker() == MIG_REVERT_IN_PROGRESS
        assert read_nv(NV_PHYSICAL_MODE_BASE) is not None

    monkeypatch.delenv("STUB_NVM_FAIL_DELETE")

    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_nv(NV_PHYSICAL_MODE_BASE) is None
        assert read_marker() is None


def test_revert_retries_when_marker_delete_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_forward_migration()
    build_revert_image()

    monkeypatch.setenv("STUB_NVM_FAIL_DELETE", "40@1")

    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_nv(NV_PHYSICAL_MODE_BASE) is None
        assert read_marker() == MIG_REVERT_IN_PROGRESS

    monkeypatch.delenv("STUB_NVM_FAIL_DELETE")

    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_marker() is None


def test_forward_complete_swapped_forces_indicator_safety(
    forward_stub: None,
) -> None:
    # CRITICAL 10: FORWARD_COMPLETE + swapped config re-proves MANUAL+ON
    # (C2/C3 are the indicator/mains side again), one-shot preserved.
    run_forward_migration()
    seed_config(SWAPPED_CONFIG)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_SAME)
    seed_relay_record(1, indicator_mode=INDICATOR_MODE_SAME)

    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_marker() == MIG_FORWARD_COMPLETE
        assert (
            read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
            == INDICATOR_MODE_MANUAL
        )
        assert read_indicator_state(device, RELAY_LEFT_ENDPOINT) == INDICATOR_ON
        assert device.get_gpio(MAINS_LEFT_PIN, refresh=True)


def test_forward_complete_swapped_reproves_right_permanent_power(
    forward_stub: None,
) -> None:
    run_forward_migration()
    seed_config(SWAPPED_CONFIG)
    # Simulate a lost/corrupted RIGHT policy slot while the completed marker
    # remains. Forward boot must repair it because RIGHT is real mains under
    # both pin maps.
    seed_physical_mode(2, ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED)

    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_marker() == MIG_FORWARD_COMPLETE
        assert (
            read_physical_mode(device, RELAY_RIGHT_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON
        )
        assert device.get_gpio(MAINS_RIGHT_PIN, refresh=True)


def test_forward_complete_swapped_blocks_when_right_policy_cannot_be_repaired(
    forward_stub: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_forward_migration()
    seed_config(SWAPPED_CONFIG)
    seed_physical_mode(2, ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED)

    build_forward_image()
    monkeypatch.setenv("STUB_NVM_FAIL_WRITE", "0x25@1")
    with booted() as device:
        assert_blocked_no_parse(device)
    monkeypatch.delenv("STUB_NVM_FAIL_WRITE")

    with booted() as device:
        assert (
            read_physical_mode(device, RELAY_RIGHT_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON
        )
        assert device.get_gpio(MAINS_RIGHT_PIN, refresh=True)


def test_forward_complete_blocks_on_swapped_safety_write_failure(
    forward_stub: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_forward_migration()
    seed_config(SWAPPED_CONFIG)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_SAME)

    build_forward_image()
    monkeypatch.setenv("STUB_NVM_FAIL_WRITE", "9@1")
    with booted() as device:
        assert_blocked_no_parse(device)
    monkeypatch.delenv("STUB_NVM_FAIL_WRITE")

    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert (
            read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
            == INDICATOR_MODE_MANUAL
        )


def test_forward_complete_blocks_on_foreign_config_byte_identical(
    forward_stub: None,
) -> None:
    run_forward_migration()
    seed_config(UNRELATED_CONFIG)
    watched = (
        NV_CONFIG_ITEM,
        NV_RELAY_RECORD_BASE,
        NV_PHYSICAL_MODE_BASE,
        NV_MARKER_ITEM,
    )
    before = {item: read_nv(item) for item in watched}

    with booted() as device:
        assert_blocked_no_parse(device)

    assert {item: read_nv(item) for item in watched} == before


def test_forward_zero_marker_behaves_like_absent(forward_stub: None) -> None:
    # CRITICAL 11: a physically present zero marker must behave exactly like
    # marker absence - the migration runs to completion.
    seed_config(SWAPPED_CONFIG)
    seed_marker(0)

    with booted() as device:
        assert_forward_complete(device)


def test_revert_zero_marker_leaves_device_untouched(forward_stub: None) -> None:
    # CRITICAL 11: recovery must not treat a zero marker as migration-owned.
    seed_config(CANONICAL_CONFIG)
    seed_marker(0)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_SAME)
    watched = (NV_CONFIG_ITEM, NV_RELAY_RECORD_BASE, NV_MARKER_ITEM)
    before = {item: read_nv(item) for item in watched}

    build_revert_image()
    with booted() as device:
        assert read_config(device) == CANONICAL_CONFIG
        assert read_marker() == 0
        assert {item: read_nv(item) for item in watched} == before



# Option edits the TS0726 commit guard accepts: debounce, SLP, pull and
# indicator inversion. None of them moves a relay or indicator pin.
CANONICAL_OPTION_EDIT = (
    "iedhxgyi;TS0726-3-BS;LC4;SB1d;RC2;IC0i;SB7u;RC3;ID7;SB4u;RD2;IB5;M;"
    "D20;SLP;"
)
SWAPPED_OPTION_EDIT = SWAPPED_CONFIG + "D20;"
# Swapped IC2/IC3 drive mains: inverting one is a different map, not an option.
SWAPPED_MAINS_INVERTED = SWAPPED_CONFIG.replace(";IC2;", ";IC2i;")
# Structurally valid for the guard (unique pins, 3/3/3/1), different pin map.
REORDERED_CONFIG = (
    "iedhxgyi;TS0726-3-BS;LC4;SB1u;RC3;IC0;SB7u;RC2;ID7;SB4u;RD2;IB5;M;"
)


def test_forward_complete_accepts_canonical_option_edit(
    forward_stub: None,
) -> None:
    # Before the fix, exact strcmp classified this as foreign and blocked
    # init on every boot: a permanent 300 ms reboot loop.
    run_forward_migration()
    seed_config(CANONICAL_OPTION_EDIT)
    seed_physical_mode(0, ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF)

    with booted() as device:
        assert read_config(device) == CANONICAL_OPTION_EDIT
        assert read_marker() == MIG_FORWARD_COMPLETE
        assert (
            read_physical_mode(device, RELAY_LEFT_ENDPOINT)
            == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF
        )
    assert read_config_file() == CANONICAL_OPTION_EDIT


def test_forward_complete_swapped_option_edit_reproves_safety(
    forward_stub: None,
) -> None:
    run_forward_migration()
    seed_config(SWAPPED_OPTION_EDIT)
    seed_relay_record(0, indicator_mode=INDICATOR_MODE_SAME)

    with booted() as device:
        assert read_config(device) == SWAPPED_OPTION_EDIT
        assert (
            read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
            == INDICATOR_MODE_MANUAL
        )
        assert device.get_gpio(MAINS_LEFT_PIN, refresh=True)


def test_forward_complete_still_blocks_moved_relay_pins(
    forward_stub: None,
) -> None:
    run_forward_migration()
    seed_config(REORDERED_CONFIG)

    with booted() as device:
        assert_blocked_no_parse(device)


def test_ts0726_guard_rejects_pin_maps_the_migration_would_block() -> None:
    from tests.test_device_config_transport import commit_payload, stage
    from tests.zcl_consts import ZCL_CMD_BASIC_DEVICE_CONFIG_COMMIT

    build_stub(
        MIGRATION_FROM_CONFIG=SWAPPED_CONFIG,
        MIGRATION_TO_CONFIG=CANONICAL_CONFIG,
        DEVICE_CONFIG_GUARD="BSEED_TS0726_3GANG",
    )
    try:
        for tx, candidate, accepted in (
            (21, CANONICAL_OPTION_EDIT, True),
            (22, REORDERED_CONFIG, False),
            (23, SWAPPED_MAINS_INVERTED, False),
        ):
            data = candidate.encode()
            with booted(CANONICAL_CONFIG) as device:
                stage(device, tx, data)
                result = device.call_zigbee_cmd_raw(
                    1,
                    ZCL_CLUSTER_BASIC,
                    ZCL_CMD_BASIC_DEVICE_CONFIG_COMMIT,
                    commit_payload(tx, data),
                )
                assert (result["result"] != "INVALID_VALUE") == accepted
                assert read_config_file() == (
                    candidate if accepted else CANONICAL_CONFIG
                )

        # The rule is for commits only: a map older firmware stored on an
        # unmigrated device still parses at boot instead of the default.
        nv_path(NV_MARKER_ITEM).unlink(missing_ok=True)
        seed_config(REORDERED_CONFIG)
        with booted() as device:
            assert read_config(device) == REORDERED_CONFIG

        # Migration classification requires a valid config, which on the
        # TS0726 image runs this board guard: both known maps must pass it.
        seed_config(SWAPPED_CONFIG)
        seed_marker(MIG_FORWARD_COMPLETE)
        with booted() as device:
            assert (
                read_indicator_mode(device, RELAY_LEFT_ENDPOINT)
                == INDICATOR_MODE_MANUAL
            )
            assert device.get_gpio(MAINS_LEFT_PIN, refresh=True)

        seed_config(SWAPPED_OPTION_EDIT)
        seed_marker(MIG_FORWARD_IN_PROGRESS)
        with booted() as device:
            assert_forward_complete(device)
    finally:
        build_stub()


def test_forward_resumes_swapped_option_edit(forward_stub: None) -> None:
    # SAFE_PARTIAL devices (in progress, swapped map) may commit option edits.
    build_forward_image()  # a preceding revert test may have swapped the binary
    seed_config(SWAPPED_OPTION_EDIT)
    seed_marker(MIG_FORWARD_IN_PROGRESS)

    with booted() as device:
        assert_forward_complete(device)


def test_forward_complete_bounds_a_corrupt_config_size(
    forward_stub: None,
) -> None:
    # A size field past the 128-byte buffer must not widen the pin-map scan
    # into adjacent RAM: the string up to its NUL classifies, as strcmp did.
    run_forward_migration()
    payload = struct.pack("<H", 0x100) + CANONICAL_CONFIG.encode()
    write_nv(NV_CONFIG_ITEM, payload.ljust(NV_CONFIG_SIZE, b"\x00"))

    with booted() as device:
        assert device.p.exec("zcl_read 1 0x0000 0xFF00").ok
        assert read_marker() == MIG_FORWARD_COMPLETE


def test_forward_complete_blocks_a_corrupt_trimmed_suffix(
    forward_stub: None,
) -> None:
    # Pin-map trimming must not let a byte the parser rejects match a map.
    run_forward_migration()
    seed_config(CANONICAL_CONFIG.replace(";SB1u;", ";SB1\x07;"))

    with booted() as device:
        assert_blocked_no_parse(device)


def test_revert_accepts_canonical_option_edit() -> None:
    run_forward_migration()
    seed_config(CANONICAL_OPTION_EDIT)
    build_revert_image()

    with booted() as device:
        assert read_config(device) == SWAPPED_CONFIG
        assert read_marker() is None
        assert device.get_gpio(MAINS_LEFT_PIN, refresh=True)
