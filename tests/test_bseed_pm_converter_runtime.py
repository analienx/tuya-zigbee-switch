"""Execute the generated helper against the deployed ZHC version, on CI."""
import subprocess
import json
import sys

from test_bseed_socket_converter_exposes import ROOT, _render
sys.path.insert(0, str(ROOT / 'helper_scripts'))
from bseed_pm_provision import REPORTS, missing_reports
from bseed_pm_release import CANDIDATES
from bseed_nonpm_release import CANDIDATES as NONPM_CANDIDATES


def test_real_converter_dispatch_reads_relay_for_plain_and_scoped_state(tmp_path):
    converter = tmp_path / 'switch_custom.js'
    converter.write_text(_render())
    script = r'''
const assert = require('node:assert/strict');
const {prepareDefinition} = require('zigbee-herdsman-converters');
const {onOff} = require('zigbee-herdsman-converters/lib/modernExtend');
const originalGet = onOff().toZigbee.find(c => c.key.includes('state')).convertGet;
const definitions = require(process.argv[1]);
// Same endpoint predicate as deployed Z2M 2.14.0 publish.ts. This must be
// exercised before convertGet: a direct callback test misses selection bugs.
const select = (cs, endpointName) => cs.find(c =>
    (!c.key || c.key.includes('state')) &&
    (!c.endpoints || (endpointName && c.endpoints.includes(endpointName))));
(async () => {
    for (const model of ['TS011F-BS-PM', 'TS011F-BS']) {
        const def = prepareDefinition(definitions.find(d => d.zigbeeModel?.includes(model)));
        const calls = [];
        const ep1 = {ID: 1, read: async () => {throw Error('wrong endpoint');}};
        const ep2 = {ID: 2, read: async (cluster, attrs) => calls.push([cluster, attrs])};
        const meta = {device: {getEndpoint: id => id === 2 ? ep2 : ep1}};
        const plain = select(def.toZigbee, undefined), scoped = select(def.toZigbee, 'relay');
        assert.equal(typeof plain.convertGet, 'function');
        assert.equal(plain.convertSet, undefined);
        assert.equal(typeof scoped.convertSet, 'function');
        assert.deepEqual(scoped.endpoints, ['relay']);
        // Availability selects by key only; preserve this path too.
        const availability = def.toZigbee.find(c => c.key.includes('state'));
        for (const c of [plain, scoped, availability]) await c.convertGet(ep1, 'state', meta);
        assert.deepEqual(calls, Array(3).fill(['genOnOff', ['onOff']]));
        await assert.rejects(plain.convertGet(ep1, 'state', {device: {getEndpoint: () => null}}),
            /endpoint 2 unavailable/);
    }
    assert.equal(onOff().toZigbee.find(c => c.key.includes('state')).convertGet, originalGet);
})().catch(e => {console.error(e); process.exit(1);});
'''
    subprocess.run(['node', '-e', script, str(converter)], cwd=ROOT,
                   check=True, capture_output=True, text=True)


def test_generated_converter_loads_and_pm_nonpm_contracts_stay_separate(tmp_path):
    converter = tmp_path / 'switch_custom.js'
    rendered = _render()
    # The converter recognises the BSEED PM build family (same scale
    # contract), not a per-release list; tests/test_bseed_converter_family.py
    # pins the bounds and the firmware scales.
    assert r'const fixedScaleFamily = /^1\.2\.5-bseed(r|cli)(\d+)$/;' in rendered
    assert 'knownBuilds' not in rendered
    converter.write_text(rendered)
    script = r'''
const assert = require('node:assert/strict');
const {prepareDefinition} = require('zigbee-herdsman-converters');
// Surface errors ZHC swallows inside per-device exposes functions.
const zhc = require('zigbee-herdsman-converters');
if (zhc.setLogger) zhc.setLogger({debug() {}, info() {}, warning(m) {console.error('ZHC-W', m);},
                                 error(m) {console.error('ZHC-E', m);}});
const definitions = require(process.argv[1]);
const find = name => prepareDefinition(definitions.find(d => d.zigbeeModel?.includes(name)));
const pm = find('TS011F-BS-PM'), nonpm = find('TS011F-BS');
// Exposes depend on the device's build (LED brightness): resolve per device.
const exposed = (def, build) => typeof def.exposes === 'function' ?
    def.exposes({softwareBuildID: build, endpoints: []}, {}) : def.exposes;
assert.deepEqual(pm.endpoint({}), {switch: 1, relay: 2});
for (const property of ['power', 'current', 'voltage', 'energy']) {
    assert.ok(exposed(pm, '1.2.5-bseedcli27').some(e => e.property === property));
    assert.ok(pm.meta.multiEndpointSkip.includes(property));
    assert.ok(!exposed(nonpm, '1.1.3-bseedr21').some(e => e.property === property));
}
// LED brightness only for builds that have Basic 0xFF03.
// Endpoint-scoped: the property carries the endpoint suffix, the name does not.
const led = (def, build) => exposed(def, build).some(e => e.name === 'led_brightness');
const names = (def, build) => JSON.stringify(exposed(def, build).map(
    e => typeof e === 'function' ? 'fn' : `${e.name}/${e.property}`));
for (const build of ['1.2.5-bseedr24', '1.2.5-bseedcli27', '1.2.5-bseedr30'])
    assert.ok(led(pm, build), `${build}: ${names(pm, build)}`);
for (const build of ['1.2.5-bseedr23', '1.2.5-bseedcli26', '1.2.5-bseedv8u4', '', undefined])
    assert.ok(!led(pm, build), String(build));
for (const build of ['1.1.3-bseedr21', '1.1.3-bseedc19'])
    assert.ok(led(nonpm, build), build);
for (const build of ['1.1.3-bseedr20', '1.1.3-bseedc18', '1.1.3-bseedv8'])
    assert.ok(!led(nonpm, build), build);
// Check the actual release definitions too: changing a future build family
// must update the converter rather than silently dropping this setting.
const candidates = JSON.parse(process.argv[2]);
for (const [family, builds] of Object.entries(candidates)) {
    for (const build of builds) assert.ok(led(family === 'pm' ? pm : nonpm, build), build);
}
assert.ok(pm.fromZigbee.some(f => f.cluster === 'haElectricalMeasurement'));
assert.ok(pm.fromZigbee.some(f => f.cluster === 'seMetering'));
assert.ok(!nonpm.fromZigbee.some(f => f.cluster === 'haElectricalMeasurement' || f.cluster === 'seMetering'));
assert.equal(typeof pm.configure, 'function');
assert.ok(pm.options.some(o => o.property === 'bseed_pm_telemetry_quarantine'));
assert.ok(!nonpm.options.some(o => o.property === 'bseed_pm_telemetry_quarantine'));
'''
    candidates = {'pm': [c['build'] for c in CANDIDATES.values()],
                  'nonpm': [c['build'] for c in NONPM_CANDIDATES.values()]}
    subprocess.run(['node', '-e', script, str(converter), json.dumps(candidates)], cwd=ROOT,
                   check=True, capture_output=True, text=True)


def test_pm_configure_uses_real_modern_extend_and_preserves_legacy_scales():
    helper = _render().split('// BSEED_PM_METER_START')[1].split('// BSEED_PM_METER_END')[0]
    script = r'''
const assert = require('node:assert/strict');
const {electricityMeter} = require('zigbee-herdsman-converters/lib/modernExtend');
class Endpoint {
    constructor() {
        this.ID = 1; this.deviceIeeeAddress = '0x0000000000000001';
        this.cache = {}; this.binds = []; this.reports = []; this.reads = [];
    }
    getInputClusters() { return [{name: 'haElectricalMeasurement', ID: 2820}, {name: 'seMetering', ID: 1794}]; }
    saveClusterAttributeKeyValue(cluster, values) { this.cache[cluster] = {...this.cache[cluster], ...values}; }
    getClusterAttributeValue(cluster, key) { return this.cache[cluster]?.[key]; }
    save() {}
    async bind(cluster) { this.binds.push(cluster); }
    async configureReporting(cluster, items) { this.reports.push({cluster, items}); }
    async read(cluster, attributes) {
        this.reads.push({cluster, attributes});
        if (attributes.some(a => /multiplier|divisor/i.test(a))) throw Error('scale-read-failed');
        return {};
    }
}
const makeDevice = (build, manufacturer = 'b28wrpvx') => {
    const ep = new Endpoint();
    return {modelID: 'TS011F-BS-PM', manufacturerName: manufacturer, softwareBuildID: build,
        endpoints: [ep], getEndpoint: () => ep, ieeeAddr: ep.deviceIeeeAddress};
};
''' + helper + r'''
const assertSampled = (result, expected, watts) => {
    assert.equal(result.bseed_pm_sample_power_w, watts);
    assert.ok(Number.isFinite(result.bseed_pm_sample_time_ms));
    const {bseed_pm_sample_time_ms, bseed_pm_sample_power_w, ...standard} = result;
    assert.deepEqual(standard, expected);
};
(async () => {
    let sequence = 1;
    for (const build of ['1.2.5-bseedcli6', '1.2.5-bseedcli12', '1.2.5-bseedr23']) {
      for (const staleCache of [false, true]) {
        const device = makeDevice(build), ep = device.endpoints[0];
        if (staleCache) ep.cache = {haElectricalMeasurement: {acVoltageDivisor: 1}, seMetering: {divisor: 100}};
        const extension = bseedPmElectricityMeter();
        const earlyModel = {meta: {multiEndpoint: true, multiEndpointSkip: ['power', 'current', 'voltage', 'energy']}};
        const early = (cluster, data) => extension.fromZigbee.find(f => f.cluster === cluster).convert(earlyModel,
            {cluster, data, device, endpoint: ep, type: 'attributeReport', meta: {zclTransactionSequenceNumber: sequence++}},
            () => {}, {}, {device});
        assertSampled(early('haElectricalMeasurement', {rmsVoltage: 23000, rmsCurrent: 1250, activePower: 288}),
            {voltage: 230, current: 1.25, power: 288}, 288);
        assert.deepEqual(early('seMetering', {currentSummDelivered: 12345}), {energy: 12.345});
        // Decode real ZCL UINT48 frames with the pinned Herdsman runtime, then
        // pass them through the real ZHC converter. Invalid totals must never
        // become a numeric spike or zero, and must not poison a later report.
        const {Zcl} = require('zigbee-herdsman');
        for (const type of ['attributeReport', 'readResponse']) {
            for (const [raw, expected] of [[12345, 12.345], [0xffffffffffff, undefined], [12346, 12.346]]) {
                const payload = type === 'attributeReport'
                    ? Buffer.from([0x18, sequence++, 0x0a, 0, 0, 0x25, 0, 0, 0, 0, 0, 0])
                    : Buffer.from([0x18, sequence++, 0x01, 0, 0, 0, 0x25, 0, 0, 0, 0, 0, 0]);
                payload.writeUIntLE(raw, payload.length - 6, 6);
                const frame = Zcl.Frame.fromBuffer(0x0702, Zcl.Header.fromBuffer(payload), payload, {});
                const data = {currentSummDelivered: frame.payload[0].attrData, instantaneousDemand: 7};
                const msg = {cluster: 'seMetering', data, device, endpoint: ep, type,
                    meta: {zclTransactionSequenceNumber: sequence++}};
                const snapshot = structuredClone(data);
                const result = extension.fromZigbee.find(f => f.cluster === 'seMetering')
                    .convert(earlyModel, msg, () => {}, {}, {device});
                assert.equal(result.energy, expected);
                assert.equal(result.power, 7); // unrelated reading survives
                assert.deepEqual(data, snapshot); // never mutate a shared message
            }
        }
        // Still test configure independently from the early-report repair.
        ep.cache = staleCache ? {haElectricalMeasurement: {acVoltageDivisor: 1}, seMetering: {divisor: 100}} : {};
        for (const configure of extension.configure) await configure(device, {}, {});
        assert.deepEqual(new Set(ep.binds), new Set(['haElectricalMeasurement', 'seMetering']));
        assert.deepEqual(new Set(ep.reports.flatMap(r => r.items.map(i => i.attribute))),
            new Set(['activePower', 'rmsCurrent', 'rmsVoltage', 'currentSummDelivered']));
        assert.equal(ep.cache.haElectricalMeasurement.acVoltageDivisor, 100);
        assert.equal(ep.cache.haElectricalMeasurement.acCurrentDivisor, 1000);
        assert.equal(ep.cache.seMetering.divisor, 1000);
        assert.ok(!ep.reads.some(r => r.attributes.some(a => /multiplier|divisor/i.test(a))));
        const model = {meta: {multiEndpoint: true, multiEndpointSkip: ['power', 'current', 'voltage', 'energy']},
            endpoint: () => ({switch: 1, relay: 2})};
        const decode = (cluster, data) => extension.fromZigbee.find(f => f.cluster === cluster).convert(model,
            {cluster, data, device, endpoint: ep, type: 'attributeReport', meta: {zclTransactionSequenceNumber: sequence++}},
            () => {}, {}, {device});
        assertSampled(decode('haElectricalMeasurement', {rmsVoltage: 23000, rmsCurrent: 1250, activePower: 288}),
            {voltage: 230, current: 1.25, power: 288}, 288);
        assert.deepEqual(decode('seMetering', {currentSummDelivered: 12345}), {energy: 12.345});
        assertSampled(decode('haElectricalMeasurement', {rmsCurrent: 0, activePower: 0}),
            {current: 0, power: 0}, 0);
        assert.deepEqual(decode('haElectricalMeasurement', {rmsVoltage: 22900}),
            {voltage: 229});
        console.log(JSON.stringify(ep.reports));
      }
    }
    for (const build of ['1.2.5-bseedv8u4', 'unknown', undefined]) {
        const device = makeDevice(build), ep = device.endpoints[0];
        ep.cache = {haElectricalMeasurement: {acVoltageDivisor: 1}, seMetering: {divisor: 100}};
        const before = structuredClone(ep.cache);
        const extension = bseedPmElectricityMeter();
        const model = {meta: {publishDuplicateTransaction: true}};
        const msg = {cluster: 'haElectricalMeasurement', data: {rmsVoltage: 230}, device, endpoint: ep};
        assert.deepEqual(extension.fromZigbee.find(f => f.cluster === msg.cluster).convert(model, msg, () => {}, {}, {device}), {voltage: 230});
        await assert.rejects(extension.configure[0](device, {}, {}), /scale-read-failed/);
        assert.deepEqual(ep.cache, before);
    }
    const wrongBoard = makeDevice('1.2.5-bseedcli11', 'another-board');
    await assert.rejects(bseedPmElectricityMeter().configure[0](wrongBoard, {}, {}), /scale-read-failed/);
    assert.deepEqual(wrongBoard.endpoints[0].cache, {});
    // A transition can report new raw units before Basic metadata catches up.
    // The campaign sets this persistent option before OTA and leaves it set
    // after a failed interview. Do not publish guessed values in that window.
    for (const build of ['1.2.5-bseedv8u4', 'unknown', undefined, '1.2.5-bseedcli11']) {
        const device = makeDevice(build), ep = device.endpoints[0];
        const extension = bseedPmElectricityMeter();
        for (const [cluster, data] of [
            ['haElectricalMeasurement', {rmsVoltage: 23000, rmsCurrent: 1250, activePower: 288}],
            ['seMetering', {currentSummDelivered: 12345}],
        ]) {
            const converter = extension.fromZigbee.find(f => f.cluster === cluster);
            const result = converter.convert({}, {device, endpoint: ep, cluster, data},
                () => {throw Error('quarantined publication');}, {bseed_pm_telemetry_quarantine: true}, {device});
            assert.deepEqual(result, {});
        }
        assert.deepEqual(ep.cache, {});
    }
})().catch(e => {console.error(e); process.exit(1);});
'''
    result = subprocess.run(['node', '-e', script], cwd=ROOT, check=True, capture_output=True, text=True)
    batches = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('[{')]
    assert len(batches) == 6
    for batch in batches:
        rows = [{'cluster': r['cluster'], 'attribute': item['attribute'],
                 'minimum_report_interval': item['minimumReportInterval'],
                 'maximum_report_interval': item['maximumReportInterval'],
                 'reportable_change': item['reportableChange']}
                for r in batch for item in r['items']]
        assert not missing_reports({'endpoints': {'1': {'configured_reportings': rows}}})
        for cluster, attr, _, min_s, max_s, change in REPORTS:
            assert next(r for r in rows if r['cluster'] == cluster and r['attribute'] == attr) == {
                'cluster': cluster, 'attribute': attr, 'minimum_report_interval': min_s,
                'maximum_report_interval': max_s, 'reportable_change': change}


def test_incident_diagnostics_converter_runtime(tmp_path):
    """Exercise romasku.incidentDiagnostics() against the pinned ZHC runtime."""
    converter = tmp_path / 'switch_custom.js'
    converter.write_text(_render())
    script = r'''
const assert = require('node:assert/strict');
const {prepareDefinition} = require('zigbee-herdsman-converters');
const definitions = require(process.argv[1]);
const candidates = JSON.parse(process.argv[2]);
const find = name => prepareDefinition(definitions.find(d => d.zigbeeModel?.includes(name)));
const pm = find('TS011F-BS-PM'), nonpm = find('TS011F-BS');
const exposed = (def, build) => typeof def.exposes === 'function' ?
    def.exposes({softwareBuildID: build, endpoints: []}, {}) : def.exposes;
const hasIncident = (def, build) => exposed(def, build).some(e => e.property === 'incident_boot_epoch');

for (const build of ['1.2.5-bseedr27', '1.2.5-bseedcli30', '1.2.5-bseedr35', '1.2.5-bseedcli99', ...candidates.pm]) {
    assert.ok(hasIncident(pm, build), `expected incident exposes on ${build}`);
}
for (const build of ['1.2.5-bseedr26', '1.2.5-bseedcli29', '1.2.5-bseedr25', '1.2.5-bseedv8u4', '', undefined]) {
    assert.ok(!hasIncident(pm, build), `unexpected incident exposes on ${String(build)}`);
}
for (const build of ['1.1.3-bseedr22', '1.1.3-bseedc20', '1.1.3-bseedr30']) {
    assert.ok(!hasIncident(nonpm, build), `non-PM must not expose incident diagnostics on ${build}`);
}

const keys = ['incident_boot_epoch', 'incident_crit_count', 'incident_trans_count',
              'incident_last_critical', 'incident_status'];
const probeMsg = {
    cluster: 'genBasic',
    type: 'readResponse',
    endpoint: {ID: 1},
    data: {0xff14: Buffer.alloc(48, 1)},
    device: {softwareBuildID: '1.2.5-bseedr27'},
};
const fz = pm.fromZigbee.find(f => {
    if (f.cluster !== 'genBasic' || typeof f.convert !== 'function') return false;
    try {
        return f.convert(pm, probeMsg, () => {}, {}, {device: probeMsg.device})?.incident_boot_epoch !== undefined;
    } catch {
        return false;
    }
});
assert.ok(fz, 'missing incidentDiagnostics fromZigbee converter');

// Case 1: clock valid + last critical protection_trip.
const okBuf = Buffer.alloc(48, 0);
okBuf.writeUInt8(1, 0);            // schema 1
okBuf.writeUInt8(0xC1, 1);         // CLOCK_VALID | LAST_CONTROLLED | HAS_LAST_CRIT
okBuf.writeUInt16LE(7, 2);         // boot_epoch = 7
okBuf.writeUInt32LE(43, 4);        // next_seq
okBuf.writeUInt32LE(1, 8);         // oldest_seq
okBuf.writeUInt8(19, 12);          // crit_count
okBuf.writeUInt8(60, 13);          // crit_cap
okBuf.writeUInt8(11, 14);          // trans_count
okBuf.writeUInt8(24, 15);          // trans_cap
okBuf.writeUInt32LE(42, 24);       // rec.seq
okBuf.writeUInt32LE(1254, 28);     // rec.uptime_ds = 125.4s
okBuf.writeUInt16LE(7, 32);        // rec.boot_id
okBuf.writeUInt8(5, 34);           // protection_trip
okBuf.writeUInt8(0x63, 35);        // clock_ok | meter_valid | joined | router
okBuf.writeUInt8(5, 36);           // origin = protection
okBuf.writeUInt8(0x04, 37);        // relay_state
okBuf.writeUInt16LE(23150, 38);    // 231.5V
okBuf.writeUInt16LE(18100, 40);    // 18.10A
okBuf.writeInt16LE(4120, 42);      // 4120W
const decodedOk = fz.convert(pm, {cluster: 'genBasic', data: {0xff14: okBuf},
    device: {softwareBuildID: '1.2.5-bseedr27'}});
assert.equal(decodedOk.incident_boot_epoch, 7);
assert.equal(decodedOk.incident_crit_count, 19);
assert.equal(decodedOk.incident_trans_count, 11);
assert.equal(decodedOk.incident_status, 'last_boot_controlled');
assert.ok(decodedOk.incident_last_critical.includes('#42 boot=7 protection_trip(protection) 231.5V 18.10A 4120W @+125.4s [clock_ok]'),
    decodedOk.incident_last_critical);

// Case 2: unsynced clock, torn NV, crit wrapped, coalesced, no last critical.
const degBuf = Buffer.alloc(48, 0);
degBuf.writeUInt8(1, 0);
degBuf.writeUInt8(0x0A, 1);        // CRIT_WRAPPED | TORN_SEEN, clock unsynced
degBuf.writeUInt16LE(12, 2);
degBuf.writeUInt8(60, 12);
degBuf.writeUInt8(24, 14);
degBuf.writeUInt16LE(9, 16);       // crit_overwritten
degBuf.writeUInt16LE(2, 20);       // torn_count
degBuf.writeUInt16LE(50, 22);      // coalesced
const decodedDeg = fz.convert(pm, {cluster: 'genBasic', data: {0xff14: degBuf},
    device: {softwareBuildID: '1.2.5-bseedcli30'}});
assert.equal(decodedDeg.incident_last_critical, 'none');
assert.equal(decodedDeg.incident_status, 'clock_unsynced,crit_wrapped(9),torn(2),coalesced(50)');

// Older build must ignore 0xFF14 silently.
assert.equal(fz.convert(pm, {cluster: 'genBasic', data: {0xff14: okBuf},
    device: {softwareBuildID: '1.2.5-bseedr26'}}), undefined);

// Read-only toZigbee: convertGet reads genBasic [0xff14] on EP 1, zero convertSet!
const tz = pm.toZigbee.find(t => t.key?.includes('incident_boot_epoch'));
assert.ok(tz && typeof tz.convertGet === 'function' && tz.convertSet === undefined);
for (const k of keys) assert.ok(tz.key.includes(k), k);
(async () => {
    const reads = [];
    const ep1 = {ID: 1, read: async (c, a) => reads.push([c, a]), write: async () => {throw Error('write forbidden');}};
    const dev = {softwareBuildID: '1.2.5-bseedr27', getEndpoint: id => id === 1 ? ep1 : null};
    await tz.convertGet(ep1, 'incident_boot_epoch', {device: dev});
    assert.deepEqual(reads, [['genBasic', [0xff14]]]);
    const oldDev = {softwareBuildID: '1.2.5-bseedr26', getEndpoint: id => id === 1 ? ep1 : null};
    await tz.convertGet(ep1, 'incident_boot_epoch', {device: oldDev});
    assert.deepEqual(reads, [['genBasic', [0xff14]]]); // no read for unsupported build
})().catch(e => {console.error(e); process.exit(1);});
'''
    candidates = {'pm': [c['build'] for c in CANDIDATES.values()]}
    subprocess.run(['node', '-e', script, str(converter), json.dumps(candidates)], cwd=ROOT,
                   check=True, capture_output=True, text=True)


def test_protection_reset_is_gated_by_firmware(tmp_path):
    converter = tmp_path / 'switch_custom.js'
    converter.write_text(_render())
    script = r'''
const assert = require('node:assert/strict');
const {prepareDefinition} = require('zigbee-herdsman-converters');
const definitions = require(process.argv[1]);
const find = name => prepareDefinition(definitions.find(d => d.zigbeeModel?.includes(name)));
const pm = find('TS011F-BS-PM');
const shown = build => pm.exposes({softwareBuildID: build, endpoints: []}, {})
    .some(e => e.property === 'protection_reset');
assert.ok(shown('1.2.5-bseedr30') && shown('1.2.5-bseedcli33'));
assert.ok(!shown('1.2.5-bseedr29') && !shown('1.2.5-bseedcli32') && !shown(undefined));
const tz = pm.toZigbee.find(t => t.key?.includes('protection_reset'));
assert.ok(!find('TS011F-BS').toZigbee.some(t => t.key?.includes('protection_reset')));
(async () => {
    const writes = [];
    const ep1 = {ID: 1, write: async (c, a) => writes.push([c, a])};
    const meta = build => ({device: {softwareBuildID: build, getEndpoint: id => id === 1 ? ep1 : null}});
    await assert.rejects(tz.convertSet(ep1, 'protection_reset', 'reset', meta('1.2.5-bseedr29')), /unavailable/);
    await assert.rejects(tz.convertSet(ep1, 'protection_reset', 'none', meta('1.2.5-bseedr30')), /accepts only/);
    assert.deepEqual(writes, []);
    await tz.convertSet(ep1, 'protection_reset', 'reset', meta('1.2.5-bseedr30'));
    assert.deepEqual(writes, [['haElectricalMeasurement', {0xff36: {value: 0, type: 0x30}}]]);
})().catch(e => {console.error(e); process.exit(1);});
'''
    subprocess.run(['node', '-e', script, str(converter)], cwd=ROOT,
                   check=True, capture_output=True, text=True)


def test_incident_backend_pins_device_and_awaits_write():
    subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
const Backend = require('./zigbee2mqtt/extensions/bseed_incident.js');
const {Zcl} = require('zigbee-herdsman');
const ieee = '0xa4c1380000000001', build = '1.2.5-bseedr28';
let writes = 0, responses = [], committed = false;
const ep = {
    read: async (cluster, [key]) => {
        assert.equal(cluster, 'genBasic');
        if (key === 'swBuildId') return {swBuildId: build};
        if (key === 0xff15) assert.ok(committed);
        const len = key === 0xff14 ? 48 : 10;
        const frame = Buffer.concat([Buffer.from([0x18, 1, 1, key & 255, 255, 0, 0x41, len]), Buffer.alloc(len)]);
        const record = Zcl.Frame.fromBuffer(0, Zcl.Header.fromBuffer(frame), frame, {}).payload[0];
        return {[record.attrId]: record.attrData};
    },
    write: async (cluster, attrs, opts) => {
        assert.equal(opts.disableResponse, false);
        assert.deepEqual(attrs, {0xff15: {type: 0x41, value: Buffer.from([1,0,1,0,0,0])}});
        writes++;
        await new Promise(resolve => setImmediate(resolve));
        committed = true;
    },
};
const zh = {ieeeAddr: ieee, manufacturerName: 'b28wrpvx', modelID: 'TS011F-BS-PM',
            getEndpoint: id => id === 1 ? ep : null};
const backend = new Backend({resolveEntity: () => ({zh})},
    {publish: async (topic, body, options) => {
        assert.equal(options.retain, false);
        responses.push(JSON.parse(body));
    }}, null, null, null, null, null, null, {get: () => ({mqtt: {base_topic:'base'}})});
const send = (id, params) => backend.onMessage({topic:'base/bridge/request/bseed/incident',
    message:JSON.stringify({request_id:id.repeat(32), issued_at:Date.now()/1000,
        ieee, build, cursor:'010001000000', ...params})});
(async () => {
    await send('1', {cursor:null});
    assert.equal(responses.pop().hex.length, 96);
    await send('2', {ieee:'0xa4c1380000000002'});
    assert.equal(responses.pop().passed, false);
    await send('3', {build:'1.2.5-bseedr29'});
    assert.equal(responses.pop().passed, false);
    await send('4', {cursor:'010301000000'});
    await send('5', {issued_at:0});
    assert.equal(writes, 0);
    const first = send('6');
    await send('7');
    assert.equal(responses.pop().passed, false);
    await first;
    assert.equal(responses.pop().hex.length, 20);
    await send('6');
    assert.equal(writes, 1);
    assert.deepEqual(responses, []);
})().catch(err => {console.error(err); process.exitCode = 1;});
"""], cwd=ROOT, check=True, timeout=15)
