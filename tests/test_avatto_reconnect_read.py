import subprocess
import sys
from pathlib import Path

import pytest

from test_bseed_socket_converter_exposes import _definition

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "helper_scripts/make_z2m_custom_converters.py"


@pytest.mark.parametrize("args", [(), ("--z2m-v1",)])
def test_avatto_reconnect_read_exact_profiles(args):
    source = subprocess.check_output([sys.executable, str(GEN), *args, "device_db.yaml"], cwd=ROOT, text=True)
    assert source.count("avattoRelayOnOff({") == 2
    assert 'avattoRelayOnOff({"relay": 2}),' in _definition(source, "TS0001-AVB")
    assert 'avattoRelayOnOff({"relay_left": 3, "relay_right": 4}),' in _definition(source, "TS0002-AVB")
    assert "avattoRelayOnOff(" not in _definition(source, "TS011F-BS")
    helper = source.split("// AVATTO_RECONNECT_READ_START", 1)[1].split("// AVATTO_RECONNECT_READ_END", 1)[0]
    fixture = r"""
const assert = require('node:assert/strict');
const events = [];
const onOff = options => ({
    exposes: ['unchanged'],
    toZigbee: [{key: ['state'], convertSet: () => 'unchanged',
        convertGet: async (ep) => ep.read('genOnOff', ['onOff'])}],
});
"""
    validation = r"""
(async () => {
    const endpoints = Object.fromEntries([1,2,3,4].map(id => [id, {
        ID: id, read: async (cluster, attrs) => events.push([id, cluster, attrs])
    }]));
    const device = {getEndpoint: id => endpoints[id]};
    const single = avattoRelayOnOff({relay: 2});
    const dual = avattoRelayOnOff({relay_left: 3, relay_right: 4});
    const get = async (ext, ep, name) => ext.toZigbee[0].convertGet(endpoints[ep], 'state', {device, endpoint_name: name});
    await get(single, 1, undefined);
    await get(dual, 1, undefined);
    await get(dual, 1, 'relay_right');
    await get(dual, 3, undefined);
    await dual.toZigbee[1].convertGet(endpoints[1], 'state', {device});
    assert.deepEqual(events.map(e => e[0]), [2,3,4,4,3,3,4]);
    assert.ok(events.every(e => e[1] === 'genOnOff' && e[2][0] === 'onOff'));
    assert.equal(dual.toZigbee[0].convertSet(), 'unchanged');
    assert.deepEqual(dual.exposes, ['unchanged']);
    assert.equal(dual.toZigbee[1].convertSet, undefined);
    await assert.rejects(() => get(dual, 1, 'switch_left'), /Unknown AVATTO/);
    delete endpoints[4];
    await assert.rejects(() => get(dual, 1, undefined), /endpoint 4 unavailable/);
    assert.equal(events.length, 7);
})().catch(e => {console.error(e); process.exitCode = 1;});
"""
    result = subprocess.run(["node", "-e", fixture + helper + validation], cwd=ROOT, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
