"""Exact transaction and lease recovery tests; no live radio."""
import json
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
import zg204zl_ota_recovery as recovery
import bseed_network_campaign_lock as locks


def setup(tmp_path, phase='update_error'):
    work = tmp_path / 'work'
    work.mkdir()
    profile = dict(device='PIR', ieee='0x0000000000000001', sha256='a'*64,
                   workdir=str(work), network_id='pan',
                   preflash_build='3001-0156',postflash_build='3001-0159')
    path = locks.authority_path(tmp_path/'authority','pan')
    token = 'transaction'
    locks.acquire(path, network_id='pan',token=token,device='PIR',
                  ieee=profile['ieee'],image_sha256=profile['sha256'])
    locks.update(path,token,phase)
    receipt = dict(device='PIR',ieee=profile['ieee'],sha256=profile['sha256'],
                   token=token,network_lock=str(path),phase=phase,
                   response={'status':'error','transaction':token})
    recovery.atomic(work/'ACTIVE_LOCK.json',receipt)
    return profile,path,receipt


class Bridge:
    def __init__(self, profile, events=()):
        self.info = {'coordinator':{'ieee_address':'pan'},'permit_join':False}
        self.inventory = [{'friendly_name':'PIR','ieee_address':profile['ieee'],
                           'model_id':'ZG-204ZL-z','type':'EndDevice','network_address':12}]
        self.updates = {}
        self.events = list(events)

    def next_message(self, _deadline):
        if not self.events:
            raise TimeoutError()
        topic, body, retained = self.events.pop(0)
        if 'update' in body:
            self.updates['PIR'] = body['update']
        return topic,body,retained

    def request(self,*_args):
        return {'status':'ok'}


def test_terminal_error_and_exact_source_release_only_own_lease(tmp_path,monkeypatch):
    profile,path,receipt = setup(tmp_path)
    def verify(_reply,_address,expected_build):
        if expected_build != profile['preflash_build']:
            raise RuntimeError('not target')
    monkeypatch.setattr(recovery,'verify_live_identity',verify)
    assert recovery.reconcile(Bridge(profile),profile,receipt,path) == 'source'
    assert not path.exists()
    assert json.loads((Path(profile['workdir'])/'ACTIVE_LOCK.json').read_text())['phase']=='source_unchanged_reconciled'


def test_unknown_transfer_requires_fresh_inactive_state(tmp_path,monkeypatch):
    profile,path,receipt = setup(tmp_path,'update_timeout_or_unconfirmed')
    def verify(_reply,_address,expected_build):
        if expected_build != profile['preflash_build']:
            raise RuntimeError('not target')
    monkeypatch.setattr(recovery,'verify_live_identity',verify)
    assert recovery.reconcile(Bridge(profile),profile,receipt,path)=='pending'
    assert path.exists()
    event=('device/PIR',{'update':{'state':'idle'}},False)
    assert recovery.reconcile(Bridge(profile,[event]),profile,receipt,path)=='source'
    assert not path.exists()


def test_active_transport_is_never_replayed(tmp_path,monkeypatch):
    profile,path,receipt=setup(tmp_path)
    event=('device/PIR',{'update':{'state':'updating'}},False)
    monkeypatch.setattr(recovery,'verify_live_identity',lambda *_a,**_k:pytest.fail('active transport'))
    assert recovery.reconcile(Bridge(profile,[event]),profile,receipt,path)=='pending'
    assert path.exists()


def test_live_destination_reconciles_without_reflash(tmp_path,monkeypatch):
    profile,path,receipt=setup(tmp_path,'ota_transfer_ok_postflash_unverified')
    monkeypatch.setattr(recovery,'verify_live_identity',lambda *_a,**_k:None)
    assert recovery.reconcile(Bridge(profile),profile,receipt,path)=='installed'
    assert not path.exists()


def test_unrelated_response_does_not_authorize_replay(tmp_path):
    profile,path,receipt=setup(tmp_path)
    receipt['response']['transaction']='different'
    assert not recovery.terminal_error(receipt)
    receipt['token']='wrong'
    with pytest.raises(ValueError,match='token'):
        recovery.exact_owner(profile,path,receipt)
