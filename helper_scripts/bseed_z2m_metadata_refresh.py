"""Refresh stale Zigbee2MQTT role metadata after a cross-role OTA, without removing a device.

Each attempt performs exactly one transaction-matched target interview and requires a
fresh non-retained inventory plus a final live ZDO descriptor, so the evidence
is sufficient for quarantine release. A cached build plus fresh ZDO alone is
never labeled a fresh identity check. Stock conversions retry transient errors.
"""
import argparse, datetime as dt, json, re, threading, time, uuid
from pathlib import Path
import paho.mqtt.client as mqtt
import yaml
from bseed_zdo_live import read_node_descriptor

def metadata_status(inventory, ieee, expected_role, expected_build, live):
    matches=[d for d in (inventory or []) if d.get('ieee_address')==ieee]
    if len(matches)!=1: raise ValueError('Target IEEE not unique in live inventory')
    device=matches[0]
    if not live or live.get('role')!=expected_role: raise ValueError('Live ZDO role does not match intended firmware')
    if device.get('software_build_id')!=expected_build or device.get('interview_completed') is not True:
        raise ValueError('Expected custom build/interview has not been verified')
    return device, device.get('type')==expected_role

def read_node_with_retries(config, broker, ieee, nwk, attempts=3):
    if not 1<=attempts<=3: raise ValueError('Bounded ZDO attempts required')
    for attempt in range(attempts):
        try: return read_node_descriptor(config,broker,ieee,nwk)
        except (TimeoutError,OSError,ValueError):
            if attempt+1>=attempts: raise
            time.sleep(3*(attempt+1))

# Boot/announce and Z2M's own interview can overlap the OTA success response.
# Keep the repair bounded and retain every failed attempt as private evidence.
STOCK_REPAIR_DELAYS = (30, 120, 300)


def stock_required_exposes(build):
    match = re.fullmatch(r'1\.2\.5-bseed(r|cli)(\d+)', build)
    if not match:
        raise ValueError('Stock repair requires a recognized PM BSEED build')
    role, version = match[1], int(match[2])
    required = set()
    if version >= (24 if role == 'r' else 27):
        required.add('led_brightness_switch')
    if version >= (19 if role == 'r' else 22):
        required.update(('zigbee_uplink', 'zigbee_uplink_lqi', 'zigbee_uplink_cost', 'zigbee_link_failures_1h'))
    if version >= (25 if role == 'r' else 28):
        required.update(('relay_schedule', 'relay_schedule_clock'))
    return required


def missing_stock_exposes(device, build):
    properties = {e.get('property') for e in (device.get('definition') or {}).get('exposes', [])}
    return sorted(stock_required_exposes(build) - properties)


class TargetBasicTimeout(TimeoutError):
    """The bridge specifically reported no response from this target."""


def parse_stock_basic(reply, address, expected):
    """Require a transaction-matched Basic read from endpoint 1 (no cache)."""
    if reply.get('status') != 'ok':
        error = str(reply.get('error', ''))
        if any(word in error.lower() for word in ('timeout', 'timed out', 'after 10000ms', 'no response')):
            raise TargetBasicTimeout('No live Basic response: ' + error)
        raise ValueError('Basic read refused: ' + error)
    body = reply.get('data') or {}
    payload = body.get('data') or {}
    if (body.get('address'), body.get('endpoint'), body.get('clusterID')) != (address, 1, 0):
        raise ValueError('Basic response is not from the intended endpoint')
    if payload.get('type') != 'Buffer':
        raise ValueError('Unexpected Basic payload')
    raw = bytes(payload.get('data') or [])
    if len(raw) < 3 or (raw[0] & 15) != 8 or raw[2] != 1:
        raise ValueError('Not a Basic read-attributes response')
    values = {}
    i = 3
    while i < len(raw):
        if i + 5 > len(raw):
            raise ValueError('Truncated Basic response')
        attr = int.from_bytes(raw[i:i + 2], 'little')
        end = i + 5 + raw[i + 4]
        if (raw[i + 2:i + 4] != b'\x00\x42' or end > len(raw)
                or attr not in expected or attr in values):
            raise ValueError('Unexpected Basic attribute')
        values[attr] = raw[i + 5:end].decode('utf8')
        i = end
    if values != expected:
        raise ValueError('Live Basic identity differs from expected target firmware')
    return values


def read_stock_basic(args, selected):
    # Reuse the repository's transaction-correlated raw MQTT bridge transport.
    from zg204zl_z2m_refresh import Bridge
    with Bridge(Path(args.mqtt_config)) as bridge:
        bridge.host = args.broker
        try:
            bridge.start()
        except TimeoutError as error:
            raise RuntimeError('No fresh broker inventory for Basic read') from error
        matches = [d for d in bridge.inventory if d.get('ieee_address') == args.ieee]
        if len(matches) != 1 or (matches[0].get('friendly_name'), matches[0].get('network_address')) != (
                args.device, selected['network_address']):
            raise ValueError('Target identity changed before Basic read')
        request = {'action': 'raw', 'params': {
            'ieee_address': args.ieee, 'network_address': selected['network_address'],
            'dst_endpoint': 1, 'profile_id': 0x0104, 'cluster_key': 'genBasic',
            'zcl': {'frame_type': 0, 'direction': 0, 'command_key': 'read',
                    'payload': [{'attrId': attr} for attr in (4, 5, 0x4000)]},
            'disable_response': False, 'timeout': 10000,
        }}
        # A broker/bridge failure is not proof that the target is unreachable.
        try:
            reply = bridge.request('action', request, 15)
        except TimeoutError as error:
            raise RuntimeError('No transaction-matched raw action response') from error
        return parse_stock_basic(reply, selected['network_address'],
                                 {4: args.expect_manufacturer, 5: args.expect_model, 0x4000: args.expect_build})


def repair_attempts(args, output, attempt, sleep=None):
    """Retry transient stock conversion failures, not identity/authority failures.

    Each invocation has a fresh transaction, inventory and evidence file.
    The canonical output is always the last actual attempt, never synthetic proof.
    """
    sleep = sleep or time.sleep
    delays = STOCK_REPAIR_DELAYS if args.stock_repair else ()
    all_unreachable = True
    for index in range(len(delays) + 1):
        if index:
            sleep(delays[index - 1])
        path = (output.with_name(output.stem + '_attempt_' + str(index + 1) + output.suffix)
                if args.stock_repair else output)
        if path.exists():
            raise ValueError('Metadata attempt evidence already exists')
        evidence = attempt(args, path)
        if args.stock_repair:
            all_unreachable &= (evidence.get('repair_stage') == 'basic_before'
                                and evidence.get('target_unreachable') is True)
            evidence = dict(evidence, all_attempts_unreachable=all_unreachable and index == len(delays))
            # Leave individual receipts untouched, including unsuccessful ones.
            output.write_text(json.dumps(evidence, indent=2, default=str), encoding='utf8')
        if not evidence['error'] or not evidence.get('retryable'):
            return evidence
        if index < len(delays):
            print('STOCK_METADATA_RETRY', index + 2, 'after', delays[index], 'seconds', flush=True)
    return evidence


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for field in ('device','ieee','confirm-ieee','expect-role','expect-build','mqtt-config','broker','output'):p.add_argument('--'+field,required=True)
    p.add_argument('--expect-manufacturer')
    p.add_argument('--expect-model')
    p.add_argument('--stock-repair', action='store_true', help='Bounded post-conversion metadata repair')
    args=p.parse_args();root=Path(__file__).resolve().parents[1]
    output=Path(args.output).expanduser().resolve()
    if output.is_relative_to(root) or output.exists():raise ValueError('Use fresh private evidence outside repository')
    if args.confirm_ieee!=args.ieee or len(args.ieee)!=18:raise ValueError('Exact IEEE confirmation required')
    if args.stock_repair:
        if (args.expect_manufacturer, args.expect_model) != ('b28wrpvx', 'TS011F-BS-PM'):
            raise ValueError('Stock repair is only for supported PM stock conversions')
        stock_required_exposes(args.expect_build)
    evidence = repair_attempts(args, output, run_attempt)
    if evidence['error']:
        raise SystemExit(2)


def run_attempt(args, output):
    config=yaml.safe_load(Path(args.mqtt_config).read_text(encoding='utf8'))['mqtt']
    base=config.get('base_topic','zigbee2mqtt');token='bseed-metadata-'+uuid.uuid4().hex
    state={'inventory':None,'bridge':None,'response':None,'requested':False,'fresh_inventory':False};changed=threading.Event();ready=threading.Event()
    client=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,client_id=token)
    client.username_pw_set(config.get('user',''),config.get('password',''))
    def on_connect(c,_u,_f,reason,_p):
        if not reason.is_failure:
            c.subscribe([(base+'/bridge/devices',1),(base+'/bridge/state',1),
                         (base+'/bridge/response/device/interview',1)]);ready.set()
    def on_message(_c,_u,m):
        try:d=json.loads(m.payload)
        except (ValueError,UnicodeDecodeError):return
        if m.topic==base+'/bridge/devices' and isinstance(d,list):
            state['inventory']=d
            if state['requested'] and not m.retain:state['fresh_inventory']=True
            changed.set()
        elif m.topic==base+'/bridge/state':state['bridge']=d.get('state') if isinstance(d,dict) else d;changed.set()
        elif m.topic==base+'/bridge/response/device/interview' and isinstance(d,dict) and not m.retain and state['requested'] and d.get('transaction')==token:
            state['response']=d;changed.set()
    client.on_connect=on_connect;client.on_message=on_message
    before=None;after=None;live=None;live_after=None;result='unconfirmed';reason=None;interview_ok=False
    stage='connect'; retryable=False; missing=[]; basic=None; target_unreachable=False
    try:
        client.connect(args.broker,1883,10);client.loop_start()
        if not ready.wait(10):raise TimeoutError('MQTT did not subscribe')
        deadline=time.monotonic()+12
        while time.monotonic()<deadline and (state['inventory'] is None or state['bridge'] is None):
            changed.wait(.3);changed.clear()
        if state['bridge']!='online':raise RuntimeError('Zigbee2MQTT bridge not online')
        stage='identity'
        selected=[d for d in (state['inventory'] or []) if d.get('ieee_address')==args.ieee]
        if len(selected)!=1 or selected[0].get('friendly_name')!=args.device:
            raise ValueError('Exact target name/IEEE mismatch')
        if args.stock_repair:
            stage='basic_before'
            basic=read_stock_basic(args, selected[0])
        stage='zdo_before'
        try:
            live=read_node_with_retries(args.mqtt_config,args.broker,args.ieee,selected[0]['network_address'])
        except (TimeoutError, OSError, ValueError) as error:
            # A fresh exact Basic read proves the new firmware is reachable.
            # Do not let a transient pre-interview descriptor timeout prevent
            # repairing cached metadata. The final live ZDO remains mandatory.
            if not (args.stock_repair and basic and
                    (isinstance(error, (TimeoutError, OSError)) or
                     str(error).startswith('ZDO request failed:'))):
                raise
        stage='identity'
        if (not live and not basic) or (live and live.get('role')!=args.expect_role):
            raise ValueError('Live ZDO role does not match intended firmware')
        # Cached build and interview status are the data this interview repairs.
        # Only the final fresh inventory may establish the expected identity.
        before=selected[0]
        # One bounded interview per invocation, even when cached metadata looks
        # correct: release-grade evidence requires fresh proof, not a cache hit.
        stage='interview'
        state['requested']=True
        client.publish(base+'/bridge/request/device/interview',
            json.dumps({'id':args.ieee,'transaction':token}),qos=1).wait_for_publish(5)
        deadline=time.monotonic()+150
        while time.monotonic()<deadline and state['response'] is None:
            changed.wait(.3);changed.clear()
        if (not state['response'] or state['response'].get('status')!='ok' or
                (state['response'].get('data') or {}).get('id') != args.ieee):
            raise RuntimeError('Targeted interview failed or timed out: '+repr(state['response']))
        interview_ok=True
        stage='inventory'
        deadline=time.monotonic()+12
        while time.monotonic()<deadline:
            observed=state['inventory'] or []
            match=next((d for d in observed if d.get('ieee_address')==args.ieee),{})
            if (state['fresh_inventory'] and match.get('type')==args.expect_role and
                    match.get('software_build_id')==args.expect_build and match.get('interview_completed') is True):break
            changed.wait(.3);changed.clear()
        if not state['fresh_inventory']:
            raise RuntimeError('No fresh nonretained bridge inventory after interview')
        stage='zdo_after'
        live_after=read_node_with_retries(args.mqtt_config,args.broker,args.ieee,before['network_address'])
        stage='inventory'
        after,correct=metadata_status(state['inventory'],args.ieee,args.expect_role,args.expect_build,live_after)
        if not correct:raise RuntimeError('Interview succeeded but cached role remains stale; do not remove device automatically')
        stage='identity'
        if after.get('friendly_name') != args.device:
            raise ValueError('Postflash target name mismatch')
        if args.expect_manufacturer and after.get('manufacturer') != args.expect_manufacturer:
            raise ValueError('Postflash manufacturer mismatch')
        if args.expect_model and after.get('model_id') != args.expect_model:
            raise ValueError('Postflash model mismatch')
        if before['ieee_address']!=after['ieee_address'] or before['network_address']!=after['network_address']:
            raise RuntimeError('IEEE or NWK address changed during metadata refresh')
        if args.stock_repair:
            stage='exposes'
            missing=missing_stock_exposes(after, args.expect_build)
            if missing:
                raise RuntimeError('Missing post-conversion controls: ' + ', '.join(missing))
        result='metadata_refreshed' if any(before.get(key)!=after.get(key) for key in ('type','software_build_id','interview_completed')) else 'metadata_already_correct'
    except (ValueError,RuntimeError,TimeoutError,OSError,KeyError) as error:
        reason=repr(error)
        target_unreachable = stage == 'basic_before' and isinstance(error, TargetBasicTimeout)
        # A wrong IEEE/name, role or manufacturer is not a transient condition.
        # ZDO malformed/mismatched responses are likewise never retried here.
        retryable = ((stage == 'basic_before' and isinstance(error, (TimeoutError, RuntimeError, OSError))) or
                     stage in ('connect', 'interview', 'inventory', 'exposes') or
                     (stage in ('zdo_before', 'zdo_after') and
                      (isinstance(error, (TimeoutError, OSError)) or
                       (isinstance(error, ValueError) and str(error).startswith('ZDO request failed:')))))
        if stage == 'interview' and state['response'] and state['response'].get('status') == 'ok':
            retryable = False
        if stage == 'inventory' and live_after and live_after.get('role') != args.expect_role:
            retryable = False
        if stage == 'inventory':
            matches = [d for d in (state['inventory'] or []) if d.get('ieee_address') == args.ieee]
            if len(matches) != 1 or matches[0].get('friendly_name') != args.device:
                retryable = False
    finally:
        client.loop_stop();client.disconnect()
        evidence={'at':dt.datetime.now().astimezone().isoformat(),'ieee':args.ieee,'device':args.device,
            'result':result,'error':reason,'interview_ok':interview_ok,
            'fresh_inventory_observed':state['fresh_inventory'],
            'live_zdo_before':live,'live_zdo_after':live_after,
            'inventory_role_before':before.get('type') if before else None,
            'inventory_role_after':after.get('type') if after else None,
            'after':after,'interview_response':state['response'],
            'automatic_remove_or_factory_reset':False,
            'repair_stage':stage,'retryable':retryable,'missing_exposes':missing,'live_basic_before':basic,'target_unreachable':target_unreachable}
        output.parent.mkdir(parents=True,exist_ok=True)
        output.write_text(json.dumps(evidence,indent=2,default=str),encoding='utf8')
        print(json.dumps(evidence,indent=2,default=str),flush=True)
    return evidence

if __name__=='__main__':main()
