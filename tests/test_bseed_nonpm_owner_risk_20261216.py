"""Exact 2026-12-16 non-PM owner-risk grants. GitHub-hosted CI only."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
from bseed_nonpm_recovery_gate import verify_recovery, verify_transition_recovery  # noqa: E402

COMMON = {
    'manufacturer': 'o1jzcxou', 'model': 'TS011F-BS',
    'block_bytes': 48, 'response_delay_ms': 1200,
    'preflash_relay_physical_mode': 'follow_state', 'relay_get_key': 'state_relay',
    'require_pm': False, 'non_pm': True, 'force_test_transition': False,
}
ENTRANCE = dict(COMMON, device='WRSocketEntrance', ieee='0xa4c1387b13e9436d',
                preflash_role='Router', postflash_role='Router',
                preflash_build='1.1.3-bseedr21', postflash_build='1.1.3-bseedr23',
                sha256='956c9d087bc56ce37fddc2c40ea97a86859b06d81912482934a5dae65ca388e8',
                expect_relay='ON')
BALCONY = dict(COMMON, device='BedroomSocketBalcony', ieee='0xa4c138ac993cc245',
               preflash_role='EndDevice', postflash_role='EndDevice',
               preflash_build='1.1.3-bseedc19', postflash_build='1.1.3-bseedc21',
               sha256='eba9911ac54482cfdc5556113837dfd92c25fb212869513da11245a5a3c46bca',
               expect_relay='OFF')


@pytest.mark.parametrize('base', [ENTRANCE, BALCONY])
def test_exact_grant_passes_only_with_the_load_gate(base):
    for relay in ('ON', 'OFF'):
        result = verify_recovery(dict(base, expect_relay=relay), confirm_unloaded=True)
        assert result['operator_risk_accepted'] is True
        assert result['recovery_available'] is False and result['readback_verified'] is False
        assert result['hardware_acceptance'] is False
    with pytest.raises(ValueError, match='preserve-state owner risk'):
        verify_recovery(base, confirm_unloaded=False)


@pytest.mark.parametrize('base', [ENTRANCE, BALCONY])
@pytest.mark.parametrize('field, value', [
    ('device', 'WRSocketWindowRightL'), ('ieee', '0xa4c1387b13e9436e'),
    ('preflash_build', '1.1.3-bseedr22'), ('postflash_build', '1.1.3-bseedr24'),
    ('sha256', '0' * 64), ('preflash_relay_physical_mode', 'power_on'),
    ('expect_relay', None), ('relay_get_key', 'state'), ('require_pm', True),
    ('force_test_transition', True), ('parallel_ota_max', 2),
    ('concurrent_ota_ieees', ['0xa4c138c5f07ee732']), ('block_bytes', 64),
    ('manufacturer', 'b28wrpvx'),
])
def test_any_other_ota_is_not_authorized(base, field, value):
    with pytest.raises((ValueError, TypeError)):
        verify_recovery(dict(base, **{field: value}), confirm_unloaded=True)


def test_grants_do_not_cross_devices():
    with pytest.raises(ValueError):
        verify_recovery(dict(ENTRANCE, sha256=BALCONY['sha256']), confirm_unloaded=True)
    with pytest.raises(ValueError):
        verify_recovery(dict(BALCONY, ieee=ENTRANCE['ieee']), confirm_unloaded=True)


@pytest.mark.parametrize('base, role', [(ENTRANCE, 'EndDevice'), (BALCONY, 'Router')])
def test_never_a_role_transition(base, role):
    with pytest.raises(ValueError):
        verify_transition_recovery(dict(base, postflash_role=role), confirm_unloaded=True)
