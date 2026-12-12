"""Artifact redirects retain signed URL auth without forwarding GitHub tokens."""
import io
from pathlib import Path
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
from bseed_ci_finalize import api_request


def test_artifact_redirect_does_not_forward_api_authorization(monkeypatch):
    def open_request(request, *, timeout):
        assert request.get_header('Authorization') == 'Bearer synthetic-test-token'
        assert timeout == 60
        redirected = urllib.request.HTTPRedirectHandler().redirect_request(
            request, None, 302, 'Found', {},
            'https://artifact-storage.example.invalid/signed-artifact.zip')
        assert redirected.get_header('Authorization') is None
        return io.BytesIO(b'archive-fixture')

    monkeypatch.setattr(urllib.request, 'urlopen', open_request)
    assert api_request('https://api.github.com/repos/example/repo/actions/artifacts/1/zip',
                       'synthetic-test-token', binary=True) == b'archive-fixture'


def test_candidate_package_preserves_verified_native_payloads(tmp_path, monkeypatch):
    import hashlib
    import json
    import runpy
    from bseed_ci_finalize import package_candidates
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    monkeypatch.setenv('RUNNER_ENVIRONMENT', 'github-hosted')
    rows = []
    make_ota_image = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                                      'src/telink/make_ota.py'))['make_ota_image']
    for image_type in (43556, 65024, 43555, 65026):
        folder = tmp_path / str(image_type)
        folder.mkdir()
        raw = b'native-payload-' + str(image_type).encode() + bytes(37)
        ota = make_ota_image(raw, 4417, image_type, 0x12053019, 'Telink OTA Image')
        assert ota[62:] != raw  # header/length/padding/CRC conversion is expected
        source = folder / 'forward.ota'
        source.write_bytes(ota)
        source.with_suffix('.bin').write_bytes(raw)
        (folder / 'manifest.json').write_text('{}')
        rows.append({'role': 'Router' if image_type < 65000 else 'EndDevice',
                     'imageType': image_type, 'build': 'test-fixture',
                     'nativeIntegrityVerified': True, 'basicBuildIdVerified': True,
                     'hardwareAcceptance': False, 'artifact': str(source),
                     'sha256': hashlib.sha256(ota).hexdigest()})
    report = {'sourceCommit': 'a' * 40, 'artifacts': rows[:2],
              'nonpmArtifacts': rows[2:], 'publicActions': {}}
    matrix = tmp_path / 'ROLE_MATRIX.json'
    matrix.write_text(json.dumps({'sourceCommit': report['sourceCommit']}))
    metadata = package_candidates(report, tmp_path, matrix)
    package = tmp_path / 'flash-candidates'
    assert (package / 'pm-role-matrix.json').read_bytes() == matrix.read_bytes()
    manifest = json.loads((package / 'zigbee2mqtt/converter-release.json').read_text())
    assert manifest['source_commit'] == report['sourceCommit']
    assert 'incident_last_critical' in manifest['capabilities']
    assert manifest['sha256'] == metadata['companionSha256']['zigbee2mqtt/switch_custom.js']
    assert 'zigbee2mqtt/bseed_incident.js' in metadata['companionSha256']
    for name, digest in metadata['companionSha256'].items():
        assert hashlib.sha256((package / name).read_bytes()).hexdigest() == digest
    assert len(metadata['entries']) == 4
    for entry, row in zip(metadata['entries'], rows):
        folder = tmp_path / 'flash-candidates' / entry['variant']
        ota = (folder / 'firmware.ota').read_bytes()
        raw = (folder / 'firmware.bin').read_bytes()
        assert ota == Path(row['artifact']).read_bytes()
        assert raw == ota[62:]
        assert entry['nativeSha256'] == hashlib.sha256(raw).hexdigest()
        assert entry['otaSha256'] == row['sha256']
        assert entry['fileVersion'] == 0x12053019
    assert json.loads((tmp_path/'flash-candidates/CANDIDATE_PACKAGE.json').read_text()) == metadata
