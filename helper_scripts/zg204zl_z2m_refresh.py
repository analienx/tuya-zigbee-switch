"""Refresh one wired ZG-204ZL in Zigbee2MQTT after it boots."""

import json
import queue
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

MODEL = 'ZG-204ZL-z'
BUILD = '3001-0156'
POST_BOOT_WAIT_SECONDS = 180
BASIC_IDENTITY = {4: 'Sonoff', 5: MODEL, 0x4000: BUILD}
NATIVE_EXPOSES = {'native_diagnostics', 'illuminance_threshold', 'remote_on_off'}
OUTPUTS = {'genOnOff', 'genLevelCtrl', 'genTime', 'genOta'}


def ieee_from_factory(data):
    """Telink generateIEEEAddr joins the reversed factory MAC and 2-byte suffix."""
    if len(data) != 8 or data[3:6] != bytes.fromhex('38c1a4'):
        raise ValueError('This factory identity layout is unsupported for automatic Zigbee2MQTT refresh.')
    return '0x' + (data[:6][::-1] + data[6:][::-1]).hex()


def basic_request(ieee, network_address, timeout_ms=18000):
    return {'action': 'raw', 'params': {
        'ieee_address': ieee, 'network_address': network_address, 'dst_endpoint': 1,
        'profile_id': 0x0104, 'cluster_key': 'genBasic',
        'zcl': {'frame_type': 0, 'direction': 0, 'command_key': 'read',
                'payload': [{'attrId': attr} for attr in BASIC_IDENTITY]},
        'disable_response': False, 'timeout': timeout_ms,
    }}


def verify_live_identity(response, network_address, *, expected_build=BUILD):
    body = response.get('data')
    if response.get('status') != 'ok' or not isinstance(body, dict):
        raise RuntimeError('Basic read failed. Briefly tap the sensor button, then retry the refresh.')
    payload = body.get('data') or {}
    if (body.get('address'), body.get('endpoint'), body.get('clusterID')) != (network_address, 1, 0):
        raise RuntimeError('Basic reply did not come from the expected device and endpoint.')
    if not isinstance(payload, dict):
        raise RuntimeError('Basic reply has an unexpected payload format.')
    values = payload.get('data')
    if payload.get('type') != 'Buffer' or not isinstance(values, list) or len(values) > 128:
        raise RuntimeError('Basic reply has an unexpected payload format.')
    try:
        data = bytes(values)
        if len(data) < 3 or (data[0] & 0x0F) != 0x08 or data[2] != 1:
            raise ValueError('Expected a Zigbee global Read Attributes response')
        offset = 3
        attrs = {}
        while offset < len(data):
            attr_id = int.from_bytes(data[offset:offset + 2], 'little')
            if (len(data) - offset < 5 or data[offset + 2:offset + 4] != b'\x00\x42'
                    or attr_id not in BASIC_IDENTITY or attr_id in attrs):
                raise ValueError('Unexpected Basic attribute status, type or ID')
            end = offset + 5 + data[offset + 4]
            if end > len(data):
                raise ValueError('Truncated Basic attribute')
            attrs[attr_id] = data[offset + 5:end].decode('utf-8')
            offset = end
    except (TypeError, ValueError) as error:
        raise RuntimeError('Malformed or incomplete Basic reply.') from error
    if attrs != {**BASIC_IDENTITY, 0x4000: expected_build}:
        raise RuntimeError(f'Live Basic identity differs from {MODEL} {expected_build}.')


def select_target(inventory, ieee):
    devices = [d for d in inventory if isinstance(d, dict) and d.get('ieee_address') == ieee]
    if len(devices) != 1 or devices[0].get('type') != 'EndDevice':
        raise ValueError('The flashed IEEE must identify exactly one joined Zigbee end device.')
    target = devices[0]
    address = target.get('network_address')
    if type(address) is not int or not 1 <= address < 0xFFF8:
        raise ValueError('The flashed sensor has no usable Zigbee short address.')
    return target


def native_identity_current(device):
    endpoint = device.get('endpoints', {}).get('1', {})
    return (device.get('model_id') == MODEL and device.get('software_build_id') == BUILD
            and device.get('interview_state') == 'SUCCESSFUL'
            and OUTPUTS.issubset(endpoint.get('clusters', {}).get('output', [])))


def verify_converter(device):
    definition = device.get('definition') or {}
    properties = {e.get('property') for e in definition.get('exposes', [])}
    lighting = ('native_lighting' in properties
                or {'native_lighting_schedule', 'native_brightness_percent'}.issubset(properties))
    if definition.get('source') != 'external' or not NATIVE_EXPOSES.issubset(properties) or not lighting:
        raise RuntimeError('Identity refreshed. Load zg204zl_native.mjs to expose the native lighting controls.')


def read_broker_profile(config_path):
    import yaml

    def load(path):
        try:
            data = yaml.safe_load(path.read_text(encoding='utf-8'))
        except yaml.YAMLError:
            raise ValueError('Invalid private MQTT configuration.') from None
        if not isinstance(data, dict):
            raise ValueError('Use a private MQTT configuration or site profile.')
        return data

    path = Path(config_path).expanduser().resolve()
    data = load(path)
    host_override = None
    if 'mqtt_config' in data and 'broker' in data:
        host_override = data['broker']
        if not isinstance(host_override, str) or not host_override or any(c in host_override for c in '/@?#'):
            raise ValueError('The site broker must be an MQTT hostname or IP address.')
        referenced = Path(data['mqtt_config']).expanduser()
        data = load(path.parent / referenced)
    config = data.get('mqtt')
    if not isinstance(config, dict) or not isinstance(config.get('server'), str):
        raise ValueError('The private MQTT configuration needs a broker URL in mqtt.server.')
    return config, host_override


class BridgeUnavailable(RuntimeError):
    """The broker or Zigbee2MQTT is temporarily unavailable."""


class Bridge:
    """Collect only bridge identity and transaction-matched responses."""

    def __init__(self, config_path):
        import paho.mqtt.client as mqtt

        config, host_override = read_broker_profile(config_path)
        self.base = config.get('base_topic', 'zigbee2mqtt')
        if not isinstance(self.base, str) or not self.base or any(c in self.base for c in '+#\0'):
            raise ValueError('Use an exact MQTT base topic.')
        url = urlsplit(config['server'])
        if (url.scheme not in ('mqtt', 'mqtts') or not url.hostname or url.username is not None
                or url.path not in ('', '/') or url.query or url.fragment):
            raise ValueError('Use an mqtt:// or mqtts:// broker URL without credentials in the URL.')
        self.host = host_override or url.hostname
        self.port = url.port or (8883 if url.scheme == 'mqtts' else 1883)
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=False)
        if config.get('user') is not None:
            self.client.username_pw_set(config['user'], config.get('password'))
        if url.scheme == 'mqtts':
            self.client.tls_set()
        self.events = queue.Queue()
        self.inventory = None
        self.online = None
        self.fresh_inventory = False
        self.client.on_connect = self._connect
        self.client.on_subscribe = self._subscribe
        self.client.on_message = self._message

    def _connect(self, client, user_data, flags, reason, properties):
        if reason.is_failure:
            self.events.put(('failure', 'MQTT authentication or connection was rejected', False))
            return
        client.subscribe([(f'{self.base}/bridge/{topic}', 1) for topic in (
            'state', 'devices', 'response/action', 'response/device/interview')])

    def _subscribe(self, client, user_data, mid, reasons, properties):
        if any(r.is_failure for r in reasons):
            self.events.put(('failure', 'MQTT broker denied a required subscription', False))
        else:
            self.events.put(('subscribed', None, False))

    def _message(self, client, user_data, msg):
        try:
            body = json.loads(msg.payload)
        except (ValueError, UnicodeDecodeError):
            return
        self.events.put((msg.topic[len(self.base + '/bridge/'):], body, msg.retain))

    def __enter__(self):
        try:
            self.client.connect(self.host, self.port, 20)
        except (ConnectionError, TimeoutError) as error:
            raise BridgeUnavailable('MQTT broker is unavailable.') from error
        self.client.loop_start()
        return self

    def __exit__(self, *_):
        self.client.disconnect()
        self.client.loop_stop()

    def next_message(self, deadline):
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise queue.Empty
            topic, body, retained = self.events.get(timeout=remaining)
        except queue.Empty as error:
            raise TimeoutError('Zigbee2MQTT did not confirm the refresh. Tap the sensor briefly and retry.') from error
        if topic == 'failure':
            raise RuntimeError(body)
        if topic == 'state':
            self.online = (body.get('state') if isinstance(body, dict) else body) == 'online'
            if not self.online:
                raise BridgeUnavailable('Zigbee2MQTT is offline.')
        if topic == 'devices' and isinstance(body, list):
            self.inventory = body
            self.fresh_inventory |= not retained
        return topic, body, retained

    def start(self):
        deadline = time.monotonic() + 12
        subscribed = False
        while not subscribed or not self.online or self.inventory is None:
            topic, _, _ = self.next_message(deadline)
            subscribed |= topic == 'subscribed'

    def request(self, path, payload, timeout):
        token = uuid.uuid4().hex
        sent = self.client.publish(f'{self.base}/bridge/request/{path}',
                                   json.dumps(dict(payload, transaction=token)), qos=1, retain=False)
        sent.wait_for_publish(5)
        if not sent.is_published():
            raise TimeoutError('The broker did not confirm the request. Check Zigbee2MQTT before retrying.')
        deadline = time.monotonic() + timeout
        while True:
            topic, body, retained = self.next_message(deadline)
            if (topic == f'response/{path}' and not retained and isinstance(body, dict)
                    and body.get('transaction') == token):
                return body

    def refreshed_device(self, ieee):
        deadline = time.monotonic() + 12
        while True:
            target = select_target(self.inventory, ieee)
            if self.fresh_inventory and native_identity_current(target):
                return target
            self.next_message(deadline)


def wait_for_boot(bridge, ieee, report, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        matches = [d for d in bridge.inventory if isinstance(d, dict) and d.get('ieee_address') == ieee]
        if not matches or (len(matches) == 1 and matches[0].get('type') == 'Unknown'):
            bridge.next_message(deadline)
            continue
        target = select_target(bridge.inventory, ieee)
        remaining = deadline - time.monotonic()
        if remaining < 2:
            break
        address = target['network_address']
        try:
            reply = bridge.request('action', basic_request(ieee, address, timeout_ms=6000),
                                   min(9, remaining))
        except TimeoutError:
            continue
        if reply.get('status') == 'error' and 'timeout' in str(reply.get('error', '')).lower():
            continue
        verify_live_identity(reply, address)
        report('The sensor is awake and reports the verified firmware.')
        return
    raise TimeoutError('The flashed sensor did not answer during the post-boot window.')


def refresh(config_path, ieee, report=print, *, wait_seconds=0):
    with Bridge(config_path) as bridge:
        bridge.start()
        if wait_seconds:
            wait_for_boot(bridge, ieee, report, wait_seconds)
        else:
            target = select_target(bridge.inventory, ieee)
            address = target['network_address']
            report('Reading the live model and firmware build from the flashed sensor...')
            verify_live_identity(bridge.request('action', basic_request(ieee, address), 25), address)
        target = select_target(bridge.inventory, ieee)
        if not native_identity_current(target):
            report("Refreshing this sensor's Zigbee2MQTT interview...")
            bridge.fresh_inventory = False
            reply = bridge.request('device/interview', {'id': ieee}, 155)
            if reply.get('status') != 'ok' or (reply.get('data') or {}).get('id') != ieee:
                raise RuntimeError('Interview incomplete. Briefly tap the sensor button and retry this step.')
            target = bridge.refreshed_device(ieee)
        verify_converter(target)
    report(f'SUCCESS: Zigbee2MQTT reports {MODEL} {BUILD}, Level and Time binding, and native lighting.')
