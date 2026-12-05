import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
from zg204zl_targeted_ota import (
    build_version, ensure_no_prior_target_lock, matching_offer, ota_result, read_profile,
)


def test_checks_bind_the_installed_version_and_exact_candidate_url():
    ieee = '0x0000000000000001'
    source = build_version('3001-0156')
    destination = build_version('3001-0159')
    assert (source, destination) == (0x01563001, 0x01593001)
    url = 'http://example.test/firmware.ota'
    offer = {'status': 'ok', 'data': {'id': ieee, 'update_available': True, 'source': url}}
    assert matching_offer(offer, ieee, url, source, source)
    assert not matching_offer(offer, ieee, url, destination, source)
    assert not matching_offer(offer, ieee, url + '.other', source, source)
    assert not matching_offer(offer, '0x0000000000000002', url, source, source)
    transfer = {'status': 'ok', 'data': {'id': ieee, 'from': {'file_version': source},
                                        'to': {'file_version': destination}}}
    assert ota_result(transfer, ieee, source, destination)
    assert not ota_result(transfer, ieee, source, destination + 1)


def test_sealed_profile_rejects_mismatched_native_payload(tmp_path):
    def write_json(name, data):
        path = tmp_path / name
        path.write_text(json.dumps(data), encoding='utf8')
        return path

    native = b'firmware'
    data = bytes(62) + native
    image_path = tmp_path / 'firmware.ota'
    image_path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    manifest = {'board': 'ZG-204ZL-3.0', 'chip': 'TLSR8258F512ET32',
                'manufacturer_code': '0x1141', 'image_type': '0x0232',
                'file_version': '0x01593001', 'ota': {'bytes': len(data), 'sha256': digest},
                'native': {'sha256': hashlib.sha256(native).hexdigest()}}
    manifest_path = write_json('manifest.json', manifest)
    site = write_json('site.json', {'network_id': 'example', 'network_lock_dir': str(tmp_path / 'lock')})
    profile = write_json('profile.json', {'device': 'TestMotion', 'manifest': str(manifest_path),
                         'preflash_build': '3001-0156', 'postflash_build': '3001-0159',
                         'sha256': digest, 'image': str(image_path), 'workdir': str(tmp_path / 'work')})
    assert read_profile(site, profile)[2] == data
    manifest['native']['sha256'] = '0' * 64
    write_json('manifest.json', manifest)
    with pytest.raises(ValueError, match='OTA and native digests'):
        read_profile(site, profile)


def test_prior_lock_search_includes_hidden_and_ignored_campaigns(tmp_path):
    profile = {'device': 'TestMotion', 'ieee': '0x0000000000000001',
               'workdir': str(tmp_path / 'new')}
    earlier = tmp_path / '.previous'
    earlier.mkdir()
    (tmp_path / '.ignore').write_text('.previous\n', encoding='utf8')
    (earlier / 'ACTIVE_LOCK.json').write_text(
        json.dumps({**profile, 'phase': 'ota_transfer_ok_postflash_unverified'}),
        encoding='utf8',
    )
    site = {'campaign_root': str(earlier), 'lock_search_roots': [str(tmp_path)]}
    with pytest.raises(RuntimeError, match='previous campaign still holds'):
        ensure_no_prior_target_lock(site, profile)

