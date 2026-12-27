"""OTA never intentionally disconnects appliances: relay state preservation."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helper_scripts"))
import bseed_relay_state_policy as p


def profile(**overrides):
    baseline = dict(
        relay_state_policy="preserve",
        auto_relay_off=False,
        expect_relay="ON",
        relay_get_key="state_relay",
        preflash_role="Router",
        postflash_role="Router",
        require_pm=True,
        non_pm=False,
        pm_preflash_load_proof="meter",
        max_reported_watts=100.0,
        operator_connected_load_risk_accepted=True,
        device="FixtureSocket",
        ieee="0xa4c138aed67ea773",
    )
    baseline.update(overrides)
    return baseline


@pytest.mark.parametrize("state", ["ON", "OFF"])
def test_both_existing_relay_states_allowed(state):
    assert p.validate(profile(expect_relay=state)) is True


@pytest.mark.parametrize("bad", [
    {"auto_relay_off": True},
    {"auto_relay_off": None},
    {"operator_connected_load_risk_accepted": False},
    {"expect_relay": "UNKNOWN"},
    {"relay_get_key": "relay"},
])
def test_fail_closed_if_policy_unverifiable(bad):
    with pytest.raises(ValueError):
        p.validate(profile(**bad))


@pytest.mark.parametrize("watts", [None, -1, 0, 101, 5000, float("nan"), float("inf"), True])
def test_reported_power_never_prevents_relay_preservation(watts):
    assert p.validate(profile(max_reported_watts=watts)) is True


def test_same_and_cross_role_support_nonpm_without_load_proof():
    assert p.validate(profile(require_pm=False, non_pm=True,
                              preflash_role="EndDevice", postflash_role="Router")) is True


def test_state_check_never_sends_relay_command():
    class ReadOnly:
        def __init__(self, actual):
            self.actual = actual
            self.calls = []
        def read(self, key):
            self.calls.append(("read", key))
            return self.actual
        def set(self, *args):
            raise AssertionError("Relay write must never be sent")

    reader = ReadOnly("ON")
    assert p.verify_after_flash(profile(), reader) == "ON"
    assert reader.calls == [("read", "state_relay")]
    reader = ReadOnly("OFF")
    with pytest.raises(ValueError, match="Postflash relay changed"):
        p.verify_after_flash(profile(), reader)
    assert reader.calls == [("read", "state_relay")]


def test_historical_profile_still_readable():
    assert p.validate({"device": "legacy"}) is False
    assert p.verify_after_flash({"device": "legacy"}) is None


@pytest.mark.parametrize("key", ["state_relay_left", "state_relay_middle", "state_relay_right"])
def test_dimmer_channel_passes_both_gates_and_is_restored_on_that_channel(key, tmp_path):
    import json
    import bseed_operator_load_policy as load
    import bseed_relay_postflash_restore as restore

    dimmer = profile(relay_get_key=key, require_pm=False, sha256="0" * 64, workdir=str(tmp_path))
    assert p.validate(dimmer) is True
    assert load.require_preserve_state_for_flash(dimmer) is True
    (tmp_path / "ACTIVE_LOCK.json").write_text(json.dumps(
        {"device": dimmer["device"], "ieee": dimmer["ieee"], "sha256": dimmer["sha256"],
         "phase": "postflash_candidate"}), encoding="utf8")

    class Relay:
        state, calls = "OFF", []

        def read(self, name):
            self.calls.append(("read", name))
            return self.state

        def set(self, name, value):
            self.calls.append(("set", name))
            self.state = value

    restore.restore_preserved_on(dimmer, "before_acceptance", client=Relay(),
                                 identity_checker=lambda _: {})
    assert Relay.calls == [("read", key), ("set", key), ("read", key)]
