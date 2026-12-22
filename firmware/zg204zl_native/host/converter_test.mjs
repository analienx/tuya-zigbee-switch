import assert from 'node:assert/strict';
import fs from 'node:fs';
import {Zcl} from 'zigbee-herdsman';
import {addExternalDefinition, findByDevice, removeExternalDefinitions} from 'zigbee-herdsman-converters';
import definitions, {zg204zlDefinition as definition, pirOnlyDefinition} from '../../../zigbee2mqtt/converters/zg204zl_native.mjs';

const vectors = JSON.parse(fs.readFileSync(new URL('../vectors.json', import.meta.url)));
const setter = definition.toZigbee.find(c => c.key.includes('native_lighting'));
const base = Buffer.from(vectors.configurations[0].hex, 'hex');
let current, registered, frames, rejectReadback, candidateStatus, loseCommandResponse, rejectCommand;
let dropCommands = 0, failReads = 0;
const device = {addCustomCluster: (name, cluster) => { registered = cluster; }};
const entity = {
    ID: 1,
    read: async (cluster, attrs) => {
        if (failReads > 0) { failReads--; throw new Error('simulated read timeout'); }
        if (cluster === 0x0401) return {16: 13000};
        return {configuration: rejectReadback ? base : current, ...(attrs?.includes('configStatus') ? {configStatus:Buffer.from(candidateStatus)} : {})};
    },
    command: async (name, command, payload, options) => {
        assert.equal(name, 'nativeControl'); assert.equal(command, 'setConfig');
        assert.equal(options.manufacturerCode, 0x1141); assert.equal(options.disableDefaultResponse, false);
        assert.equal(options.sendPolicy, payload.version >= 2 ? 'immediate' : undefined);
        assert.equal(options.disableRecovery, payload.version >= 2 ? true : undefined);
        const frame = Zcl.Frame.create(1, 0, false, options.manufacturerCode, 0, command,
            registered, payload, {}).toBuffer();
        frames.push(frame);
        if (rejectCommand) throw new Zcl.StatusError(Zcl.Status.INVALID_FIELD);
        if (dropCommands > 0) { dropCommands--; throw new Error('simulated missing command'); }
        current = frame.subarray(5);
        if (loseCommandResponse) throw new Error('simulated lost response');
    },
};
for (const vector of vectors.configurations) {
    const expected = Buffer.from(vector.hex, 'hex');
    const legacyFade = vector.ui.fade_in > 10 || vector.ui.fade_out > 10;
    current = legacyFade ? expected : base;
    frames = []; rejectReadback = false;
    const result = await setter.convertSet(entity, 'native_lighting', vector.ui, {device});
    assert.equal(frames[0].subarray(5).toString('hex'), vector.hex);
    assert.deepEqual(result.state.native_lighting, {...vector.ui,
        brightness_percent: Math.round(expected[2] * 1000 / 254) / 10});
}
current = base; frames = []; rejectReadback = false;
await setter.convertSet(entity, 'native_lighting', {time_enabled: true}, {device});
assert.equal(frames[0].subarray(5).toString('hex'), vectors.configurations[1].hex.replace('0103', '0101'));
current = base; frames = [];
const brightness = setter.convertSet(entity, 'native_brightness_percent', 40, {device});
const schedule = setter.convertSet(entity, 'native_lighting_schedule', {time_enabled: true}, {device});
const [brightnessResult, scheduleResult] = await Promise.all([brightness, schedule]);
assert.equal(frames.length, 2);
assert.equal(brightnessResult.state.native_brightness_percent, 40.2);
assert.deepEqual(brightnessResult.state.native_lighting, {...vectors.configurations[0].ui, brightness_percent: 40.2});
assert.equal(scheduleResult.state.native_brightness_percent, 40.2);
assert.equal(scheduleResult.state.native_lighting.brightness_percent, 40.2);
assert.equal(scheduleResult.state.native_lighting_schedule.time_enabled, true);
assert.ok(!Object.hasOwn(scheduleResult.state.native_lighting_schedule, 'brightness_percent'));
const configReport = definition.fromZigbee.find(c => c.cluster === 'nativeControl');
assert.deepEqual(configReport.convert(null, {data: {configuration: current}}), scheduleResult.state);
const parentDevice = {...device, softwareBuildID: '3001-0159'};
const parentRecord = Buffer.from([1, 0x1f, 0xcd, 0xab, 55, 7, 3, 2, 1, 4, 0, 0, 94, 0x34, 0x12, 0]);
assert.deepEqual(JSON.parse(configReport.convert(null, {device: parentDevice, data: {parentLink: parentRecord}}).parent_link), {
    version: 1, rescan_mode: true, poor_link: true, preferred_previous_parent: true,
    lqi_fresh: true, battery_blocked: true, parent_short_address: 0xabcd, parent_average_lqi: 55, parent_cost: 7,
    poll_failures_60m: 3, lighting_first_hop_failures_24h: 2, parent_losses_60m: 1,
    parent_changes: 4, phase_two_attempts: 0, last_phase_two_result: 'none',
    last_lqi_floor: 94, minutes_since_parent_change: 0x1234,
});
const previousDevice = {...device, softwareBuildID: '3001-0158'};
assert.deepEqual(configReport.convert(null, {device: previousDevice, data: {parentLink: parentRecord}}), {});
assert.ok(definition.exposes(parentDevice).some(expose => expose.name === 'parent_link'));
assert.ok(!definition.exposes(previousDevice).some(expose => expose.name === 'parent_link'));
await assert.rejects(setter.convertGet(entity, 'parent_link', {device: previousDevice}), /does not support parent link/);
let parentReads = 0;
await setter.convertGet({ID: 1, read: async (name, attrs, readOptions) => {
    parentReads++;
    assert.equal(name, 'nativeControl');
    assert.deepEqual(attrs, ['parentLink']);
    assert.equal(readOptions.manufacturerCode, 0x1141);
}}, 'parent_link', {device: parentDevice});
assert.equal(parentReads, 1);
assert.throws(() => configReport.convert(null, {device: parentDevice, data: {parentLink: parentRecord.subarray(0, 15)}}),
    /Unsupported parent link record/);
assert.equal(registered.attributes.parentLink.ID, 3);
const recoveredParent = Buffer.from(parentRecord);
recoveredParent[10] = 2;
recoveredParent[11] = 1;
const recoveryDevice = {...device, modelID:'ZG-204ZL-z', softwareBuildID:'3001-0161'};
const recoveryReport = JSON.parse(configReport.convert(null, {
    device: recoveryDevice, data: {parentLink: recoveredParent}
}).parent_link);
assert.equal(recoveryReport.phase_two_attempts, 2);
assert.equal(recoveryReport.last_phase_two_result, 'moved');
for (const [result, label] of [[2,'same_parent'],[4,'recovery_underway'],[5,'fallback_rejoin'],[6,'disconnected']]) {
    recoveredParent[11] = result;
    assert.equal(JSON.parse(configReport.convert(null, {
        device: recoveryDevice, data: {parentLink: recoveredParent}
    }).parent_link).last_phase_two_result, label);
}
await assert.rejects(setter.convertSet(entity, 'native_lighting_schedule', {brightness_percent: 100}, {device}),
    /Unknown native_lighting_schedule setting brightness_percent/);
assert.equal(frames.length, 2);

const livenessDevice = {...recoveryDevice, softwareBuildID: '3001-0162'};
const livenessRecord = Buffer.from([2, 0x14, 0xcd, 0xab, 55, 7, 3, 2, 1, 4, 2, 3, 0, 0x34, 0x12,
    2, 3, 0x21, 0x01, 1, 2]);
const livenessReport = JSON.parse(configReport.convert(null, {
    device: livenessDevice, data: {parentLink: livenessRecord}
}).parent_link);
assert.equal(livenessReport.version, 2);
assert.equal(livenessReport.rejoin_in_progress, false);
assert.equal(livenessReport.battery_ok, false);
assert.equal(livenessReport.poll_failures_60m, 3);
assert.equal(livenessReport.poll_no_ack_60m, undefined);
assert.equal(livenessReport.last_recovery_trigger, 'parent_probe');
assert.equal(livenessReport.last_rejoin_result, 'joined');
assert.equal(livenessReport.last_lqi_floor, 0);
assert.equal(livenessReport.last_parent_probe, 'unreachable');
assert.equal(livenessReport.consecutive_coordinator_failures, 3);
assert.equal(livenessReport.minutes_since_coordinator_contact, 0x121);
assert.equal(livenessReport.recovery_resets, 1);
assert.equal(livenessReport.boot_reason, 'last_resort_reset');

current = base; frames = [];
const message = {native_lighting_schedule: {time_enabled: true}, native_brightness_percent: 25};
const combined = await setter.convertSet(entity, 'native_lighting_schedule', message.native_lighting_schedule, {device, message});
assert.equal(frames.length, 1);
assert.equal(combined.state.native_brightness_percent, 25.2);
assert.equal(combined.state.native_lighting_schedule.time_enabled, true);
for (const [fade_in, fade_out] of [[0, 10], [10, 0]]) {
    const result = await setter.convertSet(entity, 'native_lighting_schedule', {fade_in, fade_out}, {device});
    assert.equal(result.state.native_lighting_schedule.fade_in, fade_in);
    assert.equal(result.state.native_lighting_schedule.fade_out, fade_out);
    assert.equal(current.readUInt16LE(8), fade_in * 10);
    assert.equal(current.readUInt16LE(10), fade_out * 10);
}
for (const value of [{fade_in:10.1}, {fade_out:10.1}]) {
    frames = []; current = base;
    await assert.rejects(setter.convertSet(entity, 'native_lighting_schedule', value, {device}), /from 0 to 10/);
    assert.equal(frames.length, 0);
}
for (const value of [{start:'25:00'}, {brightness_percent:NaN}, {fade_in:10.1},
    {fade_out:0.05}, {time_enabled:'true'}, {unexpected:1},
    {time_enabled:true,start:'00:00',end:'00:00'}]) {
    frames = []; current = base;
    await assert.rejects(setter.convertSet(entity, 'native_lighting', value, {device}));
    assert.equal(frames.length, 0);
}
current = base; frames = []; rejectReadback = true;
await assert.rejects(setter.convertSet(entity, 'native_lighting', {fade_in:2}, {device}), /readback/);
assert.equal(frames.length, 1);
rejectReadback = false;
assert.equal((await setter.convertSet(entity, 'native_brightness_percent', 60, {device})).state.native_brightness_percent, 59.8);
assert.equal(definition.ota, true);
const candidateDevice = {...device, softwareBuildID:'3001-0157'};
current = base; frames = []; candidateStatus = Buffer.from([1,7,0,1,0xb8,0x0b,0,1,5,2,0,0,1,0]);
const candidateResult = await setter.convertSet(entity, 'brightness_mode', 'previous_target_owned',
    {device:candidateDevice, message:{brightness_mode:'previous_target_owned', responsiveness_mode:'balanced'}});
assert.equal(frames[0][5], 2);
assert.equal(frames[0][6] & 4, 4);
assert.equal(frames[0][8], 2);
assert.equal(candidateResult.state.brightness_mode, 'previous_target_owned');
assert.equal(candidateResult.state.responsiveness_mode, 'balanced');
assert.equal(JSON.parse(candidateResult.state.native_config_status).stage, 'committed');
await setter.convertSet(entity, 'responsiveness_mode', 'balanced', {device:candidateDevice});
assert.equal(frames.length, 1, 'candidate duplicate must not write');
loseCommandResponse = true;
assert.equal((await setter.convertSet(entity,'responsiveness_mode','responsive',{device:candidateDevice})).state.responsiveness_mode,'responsive');
loseCommandResponse = false;
assert.equal(frames.length, 2, 'lost response is reconciled by reading, not rewriting');
candidateStatus[6] = 1;
await assert.rejects(setter.convertSet(entity,'brightness_mode','fixed',{device:candidateDevice}), /Persistence uncertain/);
assert.equal(frames.length, 2);
candidateStatus[6] = 0;
await assert.rejects(setter.convertSet(entity, 'brightness_mode', 'previous_timed_unicast', {device:candidateDevice}), /Invalid brightness/);
const before = frames.length;
dropCommands = 1;
failReads = 1;
const retried = await setter.convertSet(entity, 'responsiveness_mode', 'balanced', {device:candidateDevice});
assert.equal(retried.state.responsiveness_mode, 'balanced');
assert.equal(frames.length, before + 2);
assert.deepEqual(frames[before].subarray(5), frames[before+1].subarray(5));
rejectCommand = true;
await assert.rejects(setter.convertSet(entity, 'responsiveness_mode', 'responsive', {device:candidateDevice}), /readback differs/);
assert.equal(frames.length, before + 3, 'a ZCL rejection must not be replayed, even with an unchanged counter');
await assert.rejects(setter.convertSet(entity,'brightness_mode','fixed',{device}), /does not support/);
const luxRulesDevice = {...device, modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0160'};
current = base; frames = []; rejectCommand = false;
const anyRule = await setter.convertSet(entity, 'condition_mode', 'any', {device: luxRulesDevice,
    message: {native_lighting_schedule: {time_enabled: true, lux_enabled: true, start: '16:00', end: '23:55'}}});
assert.equal(frames[0][5], 3);
assert.equal(frames[0][6], 11);
assert.equal(anyRule.state.condition_mode, 'any');
assert.equal(anyRule.state.lux_qualified, false);
assert.equal((await setter.convertSet(entity, 'lux_qualified', true, {device: luxRulesDevice})).state.lux_qualified, true);
assert.equal(frames[1][6], 27);
await assert.rejects(setter.convertSet(entity, 'condition_mode', 'any', {device: parentDevice}), /configurable lux rules/);
await assert.rejects(setter.convertSet(entity, 'lux_qualified', 'true', {device: luxRulesDevice}), /lux qualification/);
const luxRecord = Buffer.from([1, 2, 0x78, 0x56, 0x34, 0x12, 0xff, 0xff]);
assert.deepEqual(JSON.parse(configReport.convert(null, {
    device: luxRulesDevice, data: {luxDiagnostics: luxRecord},
}).lux_diagnostics), {version: 1, status: 'below_range', supply_adc: 0x5678, light_adc: 0x1234, sample_age_seconds: null});
assert.deepEqual(configReport.convert(null, {device: parentDevice, data: {luxDiagnostics: luxRecord}}), {});
assert.throws(() => configReport.convert(null, {device: parentDevice, data: {configuration: current}}), /Unsupported/);
const invalidRule = Buffer.from(current);
invalidRule[1] |= 32;
assert.throws(() => configReport.convert(null, {device: luxRulesDevice, data: {configuration: invalidRule}}), /Unsupported/);
const luxMeasurement = definition.extend.flatMap((extension) => extension.fromZigbee ?? [])
    .find((converter) => converter.cluster === 'msIlluminanceMeasurement');
assert.deepEqual(luxMeasurement.convert(null, {device: luxRulesDevice, data: {measuredValue: 0xffff}}), {illuminance: null});
const remote = definition.toZigbee.find(c => c.key.includes('remote_on_off'));
const remoteCalls = [];
let onOff = 1;
const remoteEntity = {
    command: async (cluster, command, payload, options) => {
        assert.equal(cluster, 'genOnOff');
        assert.deepEqual(payload, {});
        assert.deepEqual(options, {disableDefaultResponse: false, timeout: 8000, sendPolicy: 'immediate', disableRecovery: true});
        remoteCalls.push(command);
        if (command === 'off') onOff = 0;
        throw new Error('simulated missing Default Response');
    },
    read: async (cluster, attributes, options) => {
        assert.equal(cluster, 'genOnOff');
        assert.deepEqual(attributes, ['onOff']);
        assert.deepEqual(options, {disableDefaultResponse: false, timeout: 8000});
        remoteCalls.push('read');
        return {onOff};
    },
};
assert.deepEqual(await remote.convertSet(remoteEntity, 'remote_on_off', 'OFF', {device:candidateDevice}),
    {state: {remote_on_off: 'OFF'}});
await assert.rejects(remote.convertSet(remoteEntity, 'remote_on_off', 'ON', {device:candidateDevice}), /readback differs/);
assert.deepEqual(remoteCalls, ['off', 'read', 'on', 'read']);
const onoffReport = definition.fromZigbee.find(c => c.cluster === 'genOnOff');
assert.deepEqual(onoffReport.convert(null,{data:{onOff:192}}), {});
const converterName = 'zg204zl_native.mjs';
const sensor = {type: 'EndDevice', modelID: 'ZG-204ZL-z'};
const properties = (definition, dev = {isDummyDevice: true}) => Array.isArray(definition.exposes)
    ? definition.exposes : definition.exposes(dev, {});
for (const item of definitions) addExternalDefinition({...item, externalConverterName: converterName});
try {
    for (const softwareBuildID of ['3001-0149', '3001-0156']) {
        const selected = await findByDevice({...sensor, softwareBuildID});
        assert.equal(selected?.externalConverterName, converterName);
        const supported = properties(selected);
        const lighting = supported.find(expose => expose.property === 'native_lighting_schedule');
        assert.equal(lighting?.type, 'composite');
        assert.deepEqual(lighting.features.map(feature => feature.property),
            ['time_enabled', 'lux_enabled', 'start', 'end', 'fade_in', 'fade_out']);
        for (const key of ['fade_in', 'fade_out']) {
            const fade = lighting.features.find(feature => feature.property === key);
            assert.deepEqual([fade.value_min, fade.value_max, fade.value_step], [0, 10, 0.1]);
        }
        assert.equal(supported.find(expose => expose.property === 'native_brightness_percent')?.type, 'numeric');
        for (const property of ['illuminance_threshold', 'remote_on_off', 'native_diagnostics', 'occupancy']) {
            assert.ok(supported.some(expose => expose.property === property), property);
        }
    }
    for (const softwareBuildID of ['3001-0157', '3001-0158', '3001-0159', '3001-0160', '3001-0161', '3001-0162', '3001-0163', '3001-0164', '3001-0165']) {
        const candidateSensor = {...sensor, softwareBuildID};
        const selected = await findByDevice(candidateSensor);
        assert.equal(selected?.externalConverterName, converterName);
        for (const key of ['brightness_mode','responsiveness_mode','native_config_status'])
            assert.ok(properties(selected, candidateSensor).some(expose => expose.property === key), key);
        assert.equal(properties(selected, candidateSensor).some(expose => expose.property === 'parent_link'),
            ['3001-0159', '3001-0160', '3001-0161', '3001-0162', '3001-0163', '3001-0164', '3001-0165'].includes(softwareBuildID));
        for (const key of ['condition_mode', 'lux_qualified', 'lux_diagnostics'])
            assert.equal(properties(selected, candidateSensor).some(expose => expose.property === key),
                ['3001-0160', '3001-0161', '3001-0162', '3001-0163', '3001-0164', '3001-0165'].includes(softwareBuildID));
        const diagnosticsConverter = selected.fromZigbee.find(c => c.cluster === 'nativeControl');
        const diagnostics = Buffer.from([1, 9 << 2, 0, 0, 0, 0xff, 0xff, 0x10, 0, 0, 6, 0]);
        const decode = () => JSON.parse(diagnosticsConverter.convert(null, {data: {diagnostics}}).native_diagnostics);
        assert.equal(decode().binding_capacity_exceeded, true);
        assert.equal(decode().reason, 'binding_capacity_exceeded');
        diagnostics[7] = 0;
        assert.equal(decode().binding_capacity_exceeded, false);
    }
    const noLux = {type:'EndDevice', modelID:'ZG-204Z-z', manufacturerName:'HOBEIAN', softwareBuildID:'3001-0159'};
    const selectedPIR = await findByDevice(noLux);
    assert.equal(selectedPIR?.externalConverterName, converterName);
    const pirExposes = properties(selectedPIR, noLux);
    assert.ok(!pirExposes.some(x => ['illuminance','illuminance_threshold'].includes(x.property)));
    const schedule = pirExposes.find(x => x.property === 'native_lighting_schedule');
    assert.deepEqual(schedule.features.map(x => x.property), ['time_enabled','start','end','fade_in','fade_out']);
    for (const property of ['occupancy','remote_on_off','pir_timeout','parent_link','native_config_status'])
        assert.ok(pirExposes.some(x => x.property === property), property);
    const pirRecovery = {...noLux, softwareBuildID: '3001-0165'};
    const recoveryExposes = properties(await findByDevice(pirRecovery), pirRecovery).map(x => x.property);
    assert.ok(['parent_link', 'responsiveness_mode'].every(x => recoveryExposes.includes(x)));
    assert.ok(!['condition_mode', 'lux_diagnostics', 'illuminance'].some(x => recoveryExposes.includes(x)));
    const pirSetter = pirOnlyDefinition.toZigbee.find(c => c.key.includes('native_lighting'));
    await assert.rejects(() => pirSetter.convertSet({},'native_lighting_schedule',{lux_enabled:true},{device:noLux}), /no illuminance sensor/);
    const stockPIR = await findByDevice({...noLux, modelID:'ZG-204Z', softwareBuildID:'0102012026'});
    assert.notEqual(stockPIR?.externalConverterName,converterName);
    for (const softwareBuildID of ['3001-0148', '3001-0166', undefined]) {
        const fallback = await findByDevice({...sensor, softwareBuildID});
        assert.ok(fallback);
        assert.notEqual(fallback.externalConverterName, converterName);
        assert.ok(!properties(fallback).some(expose => setter.key.includes(expose.property)));
    }
} finally {
    removeExternalDefinitions(converterName);
}
console.log('Converter: wire frames, validation, readback, and Zigbee2MQTT definition selection passed');
