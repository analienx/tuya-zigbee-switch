"""Normally-closed polarity must survive reboot (audit 3.3.1/3.3.3)."""

from tests.client import StubProc
from tests.conftest import Device
from tests.zcl_consts import (
    ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY,
    ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY_NC,
)

DEVICE_CONFIG = "X;Y;SA0u;RB0;"
SWITCH_EP = 1
RELAY_EP = 2
PIN = "A0"


def test_nc_polarity_survives_reboot() -> None:
    with StubProc(device_config=DEVICE_CONFIG) as proc:
        Device(proc).zcl_switch_mode_set(
            SWITCH_EP, ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY_NC)

    with StubProc(device_config=DEVICE_CONFIG) as proc:
        d = Device(proc)
        relay = d.zcl_relay_get(RELAY_EP)

        # NC: low is released. Before the fix the lost polarity read it as a
        # press; the contact held "pressed" since boot must not fire actions.
        d.press_button(PIN)
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"
        assert d.zcl_relay_get(RELAY_EP) == relay

        d.release_button(PIN)  # high: pressed under NC
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "1"


def test_mode_flip_does_not_report_a_held_press() -> None:
    with StubProc(device_config=DEVICE_CONFIG) as proc:
        d = Device(proc)
        d.zcl_switch_mode_set(
            SWITCH_EP, ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY_NC)
        d.press_button(PIN)  # low: an NC contact at rest
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"
        relay = d.zcl_relay_get(RELAY_EP)

        # The same low level reads pressed under NO polarity. Before the fix
        # this reported a long press (hold) and its release a level stop.
        d.zcl_switch_mode_set(
            SWITCH_EP, ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY)
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"
        # A later same-mode rewrite (Z2M reconfigure) must not invent it.
        d.zcl_switch_mode_set(
            SWITCH_EP, ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY)
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"

        d.release_button(PIN)
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"
        assert d.zcl_relay_get(RELAY_EP) == relay


def test_leaving_toggle_mode_does_not_report_a_closed_rocker() -> None:
    with StubProc(device_config=DEVICE_CONFIG) as proc:
        d = Device(proc)
        d.press_button(PIN)  # toggle (default): rocker ON
        relay = d.zcl_relay_get(RELAY_EP)

        d.zcl_switch_mode_set(
            SWITCH_EP, ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY)
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"
        d.step_time(1000)  # past the long press armed while still toggle
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"
        assert d.zcl_relay_get(RELAY_EP) == relay

        d.release_button(PIN)  # rocker OFF: no action for an unseen press
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"
        assert d.zcl_relay_get(RELAY_EP) == relay


def test_mode_rewrite_keeps_a_press_in_progress() -> None:
    with StubProc(device_config=DEVICE_CONFIG) as proc:
        d = Device(proc)
        d.zcl_switch_mode_set(
            SWITCH_EP, ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY)
        d.press_button(PIN)
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "1"

        # Same polarity: the held press must survive so its release (and a
        # level stop after a hold) still runs.
        d.zcl_switch_mode_set(
            SWITCH_EP, ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY)
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "1"

        d.release_button(PIN)
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"


def test_nc_contact_closed_at_boot_takes_the_first_press() -> None:
    # The stub boots a floating pin low: an NC switch resting closed to ground.
    config = DEVICE_CONFIG.replace("SA0u", "SA0f")
    with StubProc(device_config=config) as proc:
        Device(proc).zcl_switch_mode_set(
            SWITCH_EP, ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY_NC)

    with StubProc(device_config=config) as proc:
        d = Device(proc)
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"

        # btn_init() ran before the NV load; under the config polarity it
        # latched this resting contact as pressed and dropped this press.
        d.release_button(PIN)  # high: pressed under NC
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "1"

        d.press_button(PIN)  # low: released
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"


def test_pull_down_input_keeps_its_polarity() -> None:
    # Pull-down: a normally open contact is pressed high, a closed one low.
    config = DEVICE_CONFIG.replace("SA0u", "SA0d")
    with StubProc(device_config=config) as proc:
        d = Device(proc)
        d.zcl_switch_mode_set(
            SWITCH_EP, ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY)
        d.release_button(PIN)  # high: pressed
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "1"
        d.press_button(PIN)
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"
        d.zcl_switch_mode_set(
            SWITCH_EP, ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY_NC)

    with StubProc(device_config=config) as proc:
        d = Device(proc)
        d.release_button(PIN)  # high: NC contact at rest
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "0"
        d.press_button(PIN)  # low: NC contact opened
        assert d.zcl_switch_get_multistate_value(SWITCH_EP) == "1"
