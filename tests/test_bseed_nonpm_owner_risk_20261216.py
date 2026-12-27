"""Standing same-role non-PM owner-risk rule (2026-12-16). GitHub-hosted CI only."""
import hashlib
import json
import struct
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
import bseed_nonpm_recovery_gate as gate  # noqa: E402
from bseed_nonpm_recovery_gate import verify_recovery, verify_transition_recovery  # noqa: E402

ROUTER, CLIENT = 43555, 65026
VERSION = 0x11023022


def ota(image_type, build, file_version=VERSION):
    body = b'\0' * 64 + build.encode() + b'\0' * 64
    header = struct.pack('<IHHHHHIH32sI', 0x0BEEF11E, 0x0100, 56, 0, 4417, image_type,
                         file_version, 2, b'test', 56 + len(body))
    return header + body


@pytest.fixture
def sealed(tmp_path, monkeypatch):
    images = {'Router': ota(ROUTER, '1.1.3-bseedr23'), 'EndDevice': ota(CLIENT, '1.1.3-bseedc21')}
    lines = [
        {'image_type': ROUTER, 'board_key': 'o1jzcxou', 'role': 'router', 'versions': [
            {'version_str': '1.1.3-bseedr23', 'file_version': VERSION,
             'sha512': hashlib.sha512(images['Router']).hexdigest()}]},
        {'image_type': CLIENT, 'board_key': 'o1jzcxou', 'role': 'client', 'versions': [
            {'version_str': '1.1.3-bseedc21', 'file_version': VERSION,
             'sha512': hashlib.sha512(images['EndDevice']).hexdigest()}]},
    ]
    registry = tmp_path / 'registry.json'
    registry.write_text(json.dumps({'lines': lines}), encoding='utf8')
    monkeypatch.setattr(gate, 'SEALED_REGISTRY', registry)

    def profile(role, blob=None, **extra):
        blob = images[role] if blob is None else blob
        path = tmp_path / ('%s.ota' % role)
        path.write_bytes(blob)
        build = '1.1.3-bseedr23' if role == 'Router' else '1.1.3-bseedc21'
        base = {
            'device': 'AnySocket', 'ieee': '0xa4c1380000000001',
            'manufacturer': 'o1jzcxou', 'model': 'TS011F-BS',
            'preflash_role': role, 'postflash_role': role,
            'preflash_build': '1.1.3-bseedr21', 'postflash_build': build,
            'image': str(path), 'sha256': hashlib.sha256(blob).hexdigest(),
            'block_bytes': 48, 'response_delay_ms': 1200,
            'preflash_relay_physical_mode': 'follow_state', 'expect_relay': 'ON',
            'relay_get_key': 'state_relay', 'require_pm': False, 'non_pm': True,
            'force_test_transition': False,
        }
        base.update(extra)
        return base
    return profile, images


@pytest.mark.parametrize('role', ['Router', 'EndDevice'])
def test_any_socket_with_a_sealed_image_passes_with_the_load_gate(sealed, role):
    profile, _ = sealed
    for relay in ('ON', 'OFF'):
        result = verify_recovery(profile(role, expect_relay=relay), confirm_unloaded=True)
        assert result['operator_risk_accepted'] is True
        assert result['recovery_available'] is False and result['readback_verified'] is False
        assert result['hardware_acceptance'] is False
    with pytest.raises(ValueError, match='preserve-state owner risk'):
        verify_recovery(profile(role), confirm_unloaded=False)


@pytest.mark.parametrize('role', ['Router', 'EndDevice'])
def test_parallel_transfer_is_allowed(sealed, role):
    # Owner 2026-12-27 removed the one-socket-at-a-time condition.
    profile, _ = sealed
    verify_recovery(profile(role, parallel_ota_max=3, concurrent_ota_ieees=['0xa4c1380000000002']),
                    confirm_unloaded=True)


@pytest.mark.parametrize('role', ['Router', 'EndDevice'])
@pytest.mark.parametrize('field, value', [
    ('postflash_build', '1.1.3-bseedr24'), ('sha256', '0' * 64),
    ('expect_relay', None), ('relay_get_key', 'state'), ('require_pm', True),
    ('force_test_transition', True), ('block_bytes', 64),
    ('manufacturer', 'b28wrpvx'),
])
def test_any_other_shape_is_not_authorized(sealed, role, field, value):
    profile, _ = sealed
    with pytest.raises((ValueError, TypeError)):
        verify_recovery(profile(role, **{field: value}), confirm_unloaded=True)


def test_unsealed_or_foreign_bytes_are_not_authorized(sealed):
    profile, images = sealed
    with pytest.raises(ValueError):  # unregistered bytes under a sealed version
        verify_recovery(profile('Router', blob=ota(ROUTER, '1.1.3-bseedr23') + b'x'),
                        confirm_unloaded=True)
    with pytest.raises(ValueError):  # the Client image on a Router
        verify_recovery(profile('Router', blob=images['EndDevice']), confirm_unloaded=True)
    with pytest.raises(ValueError):  # a missing image file
        verify_recovery(profile('Router', image='Z:/missing.ota'), confirm_unloaded=True)


@pytest.mark.parametrize('role, other', [('Router', 'EndDevice'), ('EndDevice', 'Router')])
def test_never_a_role_transition(sealed, role, other):
    profile, _ = sealed
    with pytest.raises(ValueError):
        verify_transition_recovery(profile(role, postflash_role=other), confirm_unloaded=True)
