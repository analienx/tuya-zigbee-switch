"""Offline-only tests; never touch the user's Zigbee network."""
import sys
from pathlib import Path
from unittest.mock import patch
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'helper_scripts'))
from bseed_z2m_metadata_refresh import metadata_status,read_node_with_retries
IEEE='0xa4c138241e3de538'
REC={'ieee_address':IEEE,'friendly_name':'KitchenSocketLeft','network_address':23212,
     'type':'Router','interview_completed':True,'software_build_id':'1.2.5-bseedcli6'}
NODE={'role':'EndDevice','logical_type':2,'rx_on_when_idle':1}

def test_stale_router_metadata_requires_only_targeted_interview():
    device,correct=metadata_status([REC],IEEE,'EndDevice','1.2.5-bseedcli6',NODE)
    assert device['type']=='Router' and not correct
    assert metadata_status([{**REC,'type':'EndDevice'}],IEEE,'EndDevice','1.2.5-bseedcli6',NODE)[1]

def test_wrong_live_role_or_build_blocks_refresh():
    with pytest.raises(ValueError,match='Live ZDO'):metadata_status([REC],IEEE,'EndDevice','1.2.5-bseedcli6',{'role':'Router'})
    with pytest.raises(ValueError,match='custom build'):metadata_status([REC],IEEE,'EndDevice','other',NODE)
    with pytest.raises(ValueError,match='unique'):metadata_status([REC,REC],IEEE,'EndDevice','1.2.5-bseedcli6',NODE)

def test_bounded_live_zdo_retry():
    with patch('bseed_z2m_metadata_refresh.read_node_descriptor',side_effect=[TimeoutError(),NODE]) as read,patch('bseed_z2m_metadata_refresh.time.sleep'):
        assert read_node_with_retries('config','broker',IEEE,23212)==NODE
        assert read.call_count==2
    with pytest.raises(ValueError,match='Bounded'):read_node_with_retries('x','y',IEEE,23212,4)


@pytest.mark.parametrize('stock', [False, True])
@pytest.mark.parametrize('initial_build,initial_complete,final_build,final_complete,role,retained,expected', [
    ('old-build', False, 'new-build', True, 'EndDevice', False, True),
    ('old-build', True, 'new-build', True, 'EndDevice', False, True),
    ('old-build', False, 'old-build', True, 'EndDevice', False, False),
    ('old-build', False, 'new-build', False, 'EndDevice', False, False),
    ('old-build', False, 'new-build', True, 'Router', False, False),
    ('old-build', False, 'new-build', True, 'EndDevice', True, False),
])
def test_main_repairs_stale_build_but_requires_fresh_final_identity(
        tmp_path, monkeypatch, initial_build, initial_complete,
        final_build, final_complete, role, retained, expected, stock):
    import itertools
    import json
    from types import SimpleNamespace
    import bseed_z2m_metadata_refresh as module

    config = tmp_path / 'mqtt.yaml'
    config.write_text('mqtt: {base_topic: test}')
    output = tmp_path / 'evidence.json'
    requests = []
    if stock:
        initial_build = '0.0.3'
        final_build = '1.2.5-bseedcli28' if final_build == 'new-build' else '0.0.3'
    wanted = '1.2.5-bseedcli28' if stock else 'new-build'
    initial = {**REC, 'software_build_id': initial_build, 'interview_completed': initial_complete}
    final = {**REC, 'software_build_id': final_build, 'interview_completed': final_complete, 'type': 'EndDevice'}

    if stock:
        final.update(manufacturer='b28wrpvx', model_id='TS011F-BS-PM',
                     definition={'exposes': [{'property': prop} for prop in module.stock_required_exposes(wanted)]})
        monkeypatch.setattr(module, 'read_stock_basic', lambda *args: {0x4000: wanted})
        monkeypatch.setattr(module, 'STOCK_REPAIR_DELAYS', ())

    class Client:
        def __init__(self, *args, **kwargs): pass
        def username_pw_set(self, *args): pass
        def connect(self, *args): pass
        def subscribe(self, *args): pass
        def disconnect(self): pass
        def loop_stop(self): pass
        def emit(self, topic, data, retain=False):
            self.on_message(self, None, SimpleNamespace(topic='test/' + topic,
                payload=json.dumps(data).encode(), retain=retain))
        def loop_start(self):
            self.on_connect(self, None, None, SimpleNamespace(is_failure=False), None)
            self.emit('bridge/devices', [initial], True)
            self.emit('bridge/state', {'state': 'online'}, True)
        def publish(self, topic, payload, **kwargs):
            requests.append((topic, json.loads(payload)))
            transaction = requests[-1][1]['transaction']
            self.emit('bridge/response/device/interview',
                      {'status': 'ok', 'transaction': transaction, 'data': {'id': IEEE}})
            self.emit('bridge/devices', [final], retained)
            return SimpleNamespace(wait_for_publish=lambda *args: None)

    monkeypatch.setattr(module, 'mqtt', SimpleNamespace(
        Client=Client, CallbackAPIVersion=SimpleNamespace(VERSION2=2)))
    monkeypatch.setattr(module, 'read_node_with_retries', lambda *args: {'role': role})
    monkeypatch.setattr(module.time, 'monotonic', lambda counter=itertools.count(step=20): next(counter))
    monkeypatch.setattr(sys, 'argv', ['metadata', '--device', REC['friendly_name'],
        '--ieee', IEEE, '--confirm-ieee', IEEE, '--expect-role', 'EndDevice',
        '--expect-build', wanted, '--mqtt-config', str(config), '--broker', 'mock',
        '--output', str(output)] + (['--stock-repair', '--expect-manufacturer', 'b28wrpvx',
        '--expect-model', 'TS011F-BS-PM'] if stock else []))
    if expected:
        module.main()
    else:
        with pytest.raises(SystemExit) as error:
            module.main()
        assert error.value.code == 2
    evidence = json.loads(output.read_text())
    assert len(requests) == (0 if role == 'Router' else 1)
    assert (evidence['error'] is None) == expected
    if expected:
        assert requests[0][1]['id'] == IEEE
        assert evidence['after']['software_build_id'] == wanted
        assert evidence['interview_ok'] and evidence['fresh_inventory_observed']

@pytest.mark.parametrize('build,brightness,schedule', [
    ('1.2.5-bseedr23', False, False), ('1.2.5-bseedr24', True, False),
    ('1.2.5-bseedr25', True, True), ('1.2.5-bseedcli26', False, False),
    ('1.2.5-bseedcli27', True, False), ('1.2.5-bseedcli28', True, True),
])
def test_stock_repair_requires_versioned_exposes(build, brightness, schedule):
    from bseed_z2m_metadata_refresh import stock_required_exposes, missing_stock_exposes
    expected = stock_required_exposes(build)
    assert ('led_brightness_switch' in expected) is brightness
    assert ('relay_schedule' in expected) is schedule
    assert 'zigbee_uplink' in expected
    device = {'definition': {'exposes': [{'property': prop} for prop in expected]}}
    assert not missing_stock_exposes(device, build)
    assert missing_stock_exposes({}, build) == sorted(expected)


def test_stock_basic_requires_actual_new_firmware():
    from bseed_z2m_metadata_refresh import parse_stock_basic
    expected = {4: 'b28wrpvx', 5: 'TS011F-BS-PM', 0x4000: '1.2.5-bseedr25'}
    raw = bytearray([24, 146, 1])
    for attr, text in expected.items():
        raw.extend(attr.to_bytes(2, 'little') + bytes([0, 0x42, len(text)]) + text.encode())
    reply = {'status': 'ok', 'data': {'address': 9233, 'endpoint': 1, 'clusterID': 0,
             'data': {'type': 'Buffer', 'data': list(raw)}}}
    assert parse_stock_basic(reply, 9233, expected) == expected
    with pytest.raises(ValueError, match='identity differs'):
        parse_stock_basic(reply, 9233, expected | {0x4000: '0.0.3'})
    with pytest.raises(ValueError, match='intended endpoint'):
        parse_stock_basic(reply, 9234, expected)
    with pytest.raises(TimeoutError):
        parse_stock_basic({'status': 'error', 'error': 'Data request failed: timeout'}, 9233, expected)
    with pytest.raises(ValueError):
        parse_stock_basic({'status': 'error', 'error': 'Unauthorized'}, 9233, expected)


@pytest.mark.parametrize('results,attempts,unreachable', [
    ([('basic_before', True, True), ('ok', False, False)], 2, False),
    ([('identity', False, False)], 1, False),
    ([('basic_before', True, True)] * 4, 4, True),
    ([('basic_before', True, True), ('interview', True, False)] +
     [('basic_before', True, True)] * 2, 4, False),
    ([('exposes', True, False)] * 4, 4, False),
    ([('basic_before', True, False)] * 4, 4, False),
])
def test_stock_repair_bounded_and_only_unreachable_can_trigger_rejoin(
        tmp_path, results, attempts, unreachable):
    import json
    from types import SimpleNamespace
    from bseed_z2m_metadata_refresh import repair_attempts
    calls, sleeps = [], []
    def attempt(args, path):
        stage, retryable, target_unreachable = results[len(calls)]
        calls.append(path)
        evidence = {'error': None if stage == 'ok' else stage, 'repair_stage': stage,
                    'retryable': retryable, 'target_unreachable': target_unreachable}
        path.write_text(json.dumps(evidence))
        return evidence
    output = tmp_path / 'metadata.json'
    result = repair_attempts(SimpleNamespace(stock_repair=True), output, attempt, sleeps.append)
    assert len(calls) == attempts
    assert len(set(calls)) == attempts
    assert sleeps == [30, 120, 300][:attempts - 1]
    assert result['all_attempts_unreachable'] is unreachable
    assert json.loads(output.read_text()) == result
    assert all(path.exists() for path in calls)
