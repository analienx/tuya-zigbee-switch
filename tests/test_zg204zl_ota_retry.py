"""Fake-clock checks for wake-aware retry policy; no live radio."""
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helper_scripts'))
import zg204zl_ota_retry as retry

ERROR = {'status':'error','error':"Device didn't respond to OTA request"}
OK = {'status':'ok','data':{'update_available':True}}


class Clock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now


class Bridge:
    def __init__(self, clock, results, events=()):
        self.clock, self.results, self.events = clock, iter(results), list(events)
        self.requests = []

    def next_message(self, deadline):
        if self.events:
            return self.events.pop(0)
        self.clock.now = deadline
        raise TimeoutError()

    def request_ota(self, path, payload, token, timeout):
        self.requests.append((path, payload, token))
        self.clock.now += 60
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


def qualify(b, c, saved, probe, **extra):
    return retry.qualify(b, target='PIR', ieee='0x0000000000000001',
                         index_url='http://ha.invalid/index.json', token='run',
                         save=lambda n, r: saved.append((n,r)), probe=probe,
                         clock=c, jitter=lambda lo, hi: lo, **extra)


def test_activity_hints_immediately_retry_only_target(tmp_path):
    c = Clock()
    b = Bridge(c, [ERROR, OK], [
        ('device/Other', {'occupancy':True}, False),
        ('device/PIR', {'occupancy':True}, True),
        ('device/PIR', {'update':{'state':'idle'}}, False),
        ('device/PIR', {'occupancy':True}, False)])
    saved = []
    assert qualify(b, c, saved, lambda: pytest.fail('unexpected probe')) == OK
    assert [r[2] for r in b.requests] == ['run-check-0','run-check-1']
    assert [r[0] for r in b.requests] == [retry.CHECK]*2
    assert c.now == 120
    assert len(saved) == 2


def test_silent_target_probes_and_respects_attempt_limit():
    c = Clock()
    b = Bridge(c, [ERROR]*3)
    saved, probes = [], []
    assert qualify(b, c, saved, lambda: probes.append(c.now) or False, attempts=3) == ERROR
    assert len(b.requests) == 3 and len(saved) == 3 and len(probes) == 2


def test_probe_required_prevents_ota_check_for_silent_target():
    c = Clock()
    b = Bridge(c, [])
    with pytest.raises(retry.OtaTargetAsleep):
        qualify(b, c, [], lambda: False, attempts=3, require_probe=True)
    assert not b.requests


def test_probe_required_sends_check_after_a_basic_response():
    c = Clock()
    b = Bridge(c, [OK])
    results = iter([False, True])
    assert qualify(b, c, [], lambda: next(results), attempts=3, require_probe=True) == OK
    assert [r[2] for r in b.requests] == ['run-check-1']


def test_budget_does_not_start_another_check():
    c = Clock()
    b = Bridge(c, [ERROR])
    assert qualify(b, c, [], lambda: False, budget_seconds=100) == ERROR
    assert len(b.requests) == 1


@pytest.mark.parametrize('result',[OK, {'status':'error','error':'invalid image'}])
def test_nontransient_result_is_not_retried(result):
    c = Clock()
    b = Bridge(c, [result])
    assert qualify(b, c, [], lambda: False) == result
    assert len(b.requests) == 1


def test_ambiguous_request_never_replayed():
    c = Clock()
    b = Bridge(c, [TimeoutError('Broker acknowledgement is unconfirmed')])
    with pytest.raises(TimeoutError, match='acknowledgement'):
        qualify(b, c, [], lambda: False)
    assert len(b.requests) == 1


def test_identity_mismatch_stops_before_next_query():
    c = Clock()
    b = Bridge(c, [ERROR])
    def probe():
        raise RuntimeError('Live Basic identity differs')
    with pytest.raises(RuntimeError, match='identity differs'):
        qualify(b, c, [], probe)
    assert len(b.requests) == 1


def test_offer_response_can_precede_version_status():
    c = Clock()
    b = Bridge(c, [])
    url = 'http://ha.invalid/exact-attempt/firmware.ota'
    b.updates = {'PIR': {'state':'available','installed_version':1,
                         'latest_version':2,'latest_source':'old-url'}}
    def next_message(_deadline):
        b.updates['PIR'] = {'state':'available','installed_version':1,
                            'latest_version':2,'latest_source':url}
        c.now += 1
        return ('device/PIR', {'update':b.updates['PIR']}, False)
    b.next_message = next_message
    assert retry.await_offer_state(b,'PIR',url,1,2,clock=c)
    assert c.now == 1


def test_wrong_candidate_offer_does_not_authorize_transfer():
    c = Clock()
    b = Bridge(c, [])
    b.updates = {'PIR': {'state':'available','installed_version':1,
                         'latest_version':2,'latest_source':'old-url'}}
    assert not retry.await_offer_state(b,'PIR','new-url',1,2,clock=c)


def test_contradictory_live_source_is_not_retryable():
    c = Clock()
    b = Bridge(c, [])
    b.updates = {'PIR': {'state':'available','installed_version':3,
                         'latest_version':2,'latest_source':'exact-url'}}
    with pytest.raises(ValueError,match='contradicts'):
        retry.await_offer_state(b,'PIR','exact-url',1,2,clock=c)


@pytest.mark.parametrize('version',[0x01483001,0x01563001,0x01573001,0x01583001])
def test_dynamic_source_is_derived_from_exact_current_offer(version):
    c = Clock()
    b = Bridge(c, [])
    b.updates = {'PIR': {'state':'available','installed_version':version,
                         'latest_version':0x01593001,'latest_source':'current-url'}}
    assert retry.discover_offer_source(b,'PIR','current-url',0x01593001,clock=c)==version
    assert retry.source_build(version,0x01593001)==f'3001-{version >> 16:04x}'


@pytest.mark.parametrize('version',[0x01593001,0x01603001,0x01570001,0x01393001,None])
def test_incompatible_source_is_not_eligible(version):
    with pytest.raises(ValueError,match='eligible native'):
        retry.source_build(version,0x01593001)


def test_dynamic_discovery_does_not_use_stale_offer():
    c = Clock()
    b = Bridge(c, [])
    b.updates={'PIR':{'state':'available','installed_version':0x01563001,
                     'latest_version':0x01593001,'latest_source':'previous'}}
    assert retry.discover_offer_source(b,'PIR','current',0x01593001,clock=c) is None
