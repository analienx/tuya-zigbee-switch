import * as m from 'zigbee-herdsman-converters/lib/modernExtend';
import * as exposes from 'zigbee-herdsman-converters/lib/exposes';
import {Zcl} from 'zigbee-herdsman';

const e = exposes.presets;
const ea = exposes.access;
const manufacturerCode = 0x1141;
const cluster = {
    name: 'nativeControl', ID: 0xfc70, manufacturerCode,
    attributes: {
        configuration: {name: 'configuration', ID: 0, type: 0x41},
        diagnostics: {name: 'diagnostics', ID: 1, type: 0x41},
        configStatus: {name: 'configStatus', ID: 2, type: 0x41},
        parentLink: {name: 'parentLink', ID: 3, type: 0x41},
        luxDiagnostics: {name: 'luxDiagnostics', ID: 4, type: 0x41},
    },
    commands: {
        setConfig: {name: 'setConfig', ID: 0, parameters: [
            {name: 'version', type: 0x20}, {name: 'flags', type: 0x18},
            {name: 'level', type: 0x20}, {name: 'reserved', type: 0x20},
            {name: 'start', type: 0x21}, {name: 'end', type: 0x21},
            {name: 'fadeIn', type: 0x21}, {name: 'fadeOut', type: 0x21},
        ]},
    },
    commandsResponse: {},
};
const options = {manufacturerCode, disableDefaultResponse: false};
const maxFadeSeconds = 10;
const wireMaxFadeSeconds = 120;
const scheduleKeys = ['time_enabled', 'lux_enabled', 'start', 'end', 'fade_in', 'fade_out'];
const configProperties = ['native_lighting', 'native_lighting_schedule', 'native_brightness_percent',
    'brightness_mode', 'responsiveness_mode', 'condition_mode', 'lux_qualified'];
const modes = ['fixed', 'previous_target_owned'];
const profiles = ['legacy', 'battery_saver', 'balanced', 'responsive'];
const conditionModes = ['all', 'any'];
const ruleProperties = ['condition_mode', 'lux_qualified'];
const pirOnly = (device) => device?.modelID === 'ZG-204Z-z';
const hasLuxRules = (device) => device?.modelID === 'ZG-204ZL-z' && ['3001-0160', '3001-0161', '3001-0162', '3001-0163', '3001-0164', '3001-0165'].includes(device.softwareBuildID);
const adaptive = (device) => hasLuxRules(device) || ['3001-0157', '3001-0158', '3001-0159', '3001-0165'].includes(device?.softwareBuildID);
const hasParentLink = (device) => hasLuxRules(device) || ['3001-0159', '3001-0165'].includes(device?.softwareBuildID);
const candidateOptions = {...options, timeout: 8000};
// Let converter readback govern retries instead of herdsman queueing or recovery.
const singleCommandAttempt = {sendPolicy: 'immediate', disableRecovery: true};
const candidateCommandOptions = {...candidateOptions, ...singleCommandAttempt};
const pendingWrites = new WeakMap();

function bytes(value) {
    const b = Buffer.from(value?.data ?? value);
    if (b.length !== 12 || ![1, 2, 3].includes(b[0])) throw new Error('Unsupported native-control record');
    return b;
}
function minute(value) {
    if (typeof value !== 'string' || !/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(value))
        throw new Error('Time must use HH:MM, 00:00 through 23:59');
    return Number(value.slice(0, 2)) * 60 + Number(value.slice(3));
}
function hhmm(value) { return `${String(Math.floor(value / 60)).padStart(2, '0')}:${String(value % 60).padStart(2, '0')}`; }
function decode(raw) {
    const b = bytes(raw);
    return {
        time_enabled: !!(b[1] & 1), lux_enabled: !!(b[1] & 2),
        start: hhmm(b.readUInt16LE(4)), end: hhmm(b.readUInt16LE(6)),
        brightness_percent: Math.round(b[2] * 1000 / 254) / 10,
        fade_in: b.readUInt16LE(8) / 10, fade_out: b.readUInt16LE(10) / 10,
    };
}
function candidateFields(raw, hasRules = false) {
    const b = bytes(raw);
    if ((b[0] === 3 && !hasRules) || b[3] > (b[0] === 1 ? 0 : 3) ||
        (b[1] & ~(b[0] === 3 ? 31 : b[0] === 2 ? 7 : 3)))
        throw new Error('Unsupported candidate configuration flags');
    return {brightness_mode: modes[Number(!!(b[1] & 4))], responsiveness_mode: profiles[b[3]],
        ...(hasRules ? {condition_mode: conditionModes[Number(!!(b[1] & 8))], lux_qualified: !!(b[1] & 16)} : {})};
}
function configState(raw, isCandidate = false, hasRules = false) {
    const lighting = decode(raw);
    const {brightness_percent, ...schedule} = lighting;
    return {native_lighting: lighting, native_lighting_schedule: schedule, native_brightness_percent: brightness_percent,
        ...(isCandidate || bytes(raw)[0] !== 1 ? candidateFields(raw, hasRules) : {})};
}
function configPatch(key, value, message) {
    const patch = {};
    // Zigbee2MQTT calls a shared converter once per set message. Merge any
    // other config properties from that message into the same transaction.
    for (const property of configProperties) {
        const update = property === key ? value : message?.[property];
        if (property !== key && update === undefined) continue;
        if (property === 'brightness_mode' || property === 'responsiveness_mode' || ruleProperties.includes(property)) {
            patch[property] = update;
            continue;
        }
        if (property === 'native_brightness_percent') {
            patch.brightness_percent = update;
            continue;
        }
        if (!update || typeof update !== 'object' || Array.isArray(update))
            throw new Error(`${property} must be an object`);
        for (const field of Object.keys(update)) {
            if (!scheduleKeys.includes(field) && !(property === 'native_lighting' && field === 'brightness_percent'))
                throw new Error(`Unknown ${property} setting ${field}`);
        }
        Object.assign(patch, update);
    }
    return patch;
}
function encode(value, current, isCandidate, hasRules, oldVersion) {
    const number = (key, min, max) => {
        const v = value[key];
        if (typeof v !== 'number' || !Number.isFinite(v) || v < min || v > max)
            throw new Error(`${key} must be a number from ${min} to ${max}`);
        return v;
    };
    for (const key of ['time_enabled', 'lux_enabled'])
        if (typeof value[key] !== 'boolean') throw new Error(`${key} must be true or false`);
    const start = minute(value.start), end = minute(value.end);
    if (value.time_enabled && start === end) throw new Error('Enabled time window must have different start/end');
    // A full schedule form can echo an existing longer fade. Preserve it
    // until that fade is edited, including during unrelated MQTT updates.
    const fade = (key) => number(key, 0, value[key] === current[key] ? wireMaxFadeSeconds : maxFadeSeconds);
    const fadeIn = fade('fade_in'), fadeOut = fade('fade_out');
    if (Math.abs(fadeIn * 10 - Math.round(fadeIn * 10)) > 1e-8 ||
        Math.abs(fadeOut * 10 - Math.round(fadeOut * 10)) > 1e-8)
        throw new Error('Fade durations must use tenths of a second');
    const mode = isCandidate ? modes.indexOf(value.brightness_mode) : 0;
    const profile = isCandidate ? profiles.indexOf(value.responsiveness_mode) : 0;
    if (mode < 0 || profile < 0) throw new Error('Invalid brightness or responsiveness mode');
    const join = hasRules ? conditionModes.indexOf(value.condition_mode) : 0;
    if (join < 0 || (hasRules && typeof value.lux_qualified !== 'boolean'))
        throw new Error('Invalid condition mode or lux qualification');
    const qualified = hasRules && value.lux_qualified;
    return {version: join || qualified || oldVersion === 3 ? 3 : isCandidate ? 2 : 1,
        flags: Number(value.time_enabled) | Number(value.lux_enabled) << 1 | mode << 2 | join << 3 | Number(qualified) << 4,
        level: Math.round(number('brightness_percent', 0.4, 100) * 254 / 100), reserved: profile,
        start, end, fadeIn: Math.round(fadeIn * 10), fadeOut: Math.round(fadeOut * 10)};
}
function wire(value) {
    const b = Buffer.alloc(12);
    b[0] = value.version; b[1] = value.flags; b[2] = value.level; b[3] = value.reserved;
    b.writeUInt16LE(value.start, 4); b.writeUInt16LE(value.end, 6);
    b.writeUInt16LE(value.fadeIn, 8); b.writeUInt16LE(value.fadeOut, 10);
    return b;
}
function setup(meta, entity) {
    if (!meta.device || entity.ID !== 1) throw new Error('Use the sensor endpoint 1, not a Zigbee group');
    meta.device.addCustomCluster('nativeControl', cluster);
}
function luxDiagnostics(raw) {
    const b = Buffer.from(raw?.data ?? raw);
    const statuses = ['never_sampled', 'measurable', 'below_range', 'invalid_supply_or_calibration', 'ambiguous_rail'];
    if (b.length !== 8 || b[0] !== 1 || b[1] >= statuses.length)
        throw new Error('Unsupported illuminance diagnostics record');
    const age = b.readUInt16LE(6);
    return {version: b[0], status: statuses[b[1]], supply_adc: b.readUInt16LE(2), light_adc: b.readUInt16LE(4),
        sample_age_seconds: age === 0xffff ? null : age};
}
function illuminanceExtend() {
    const extend = m.illuminance();
    const [measurement] = extend.fromZigbee;
    const convert = measurement.convert;
    measurement.convert = (model, msg, ...args) =>
        hasLuxRules(msg.device) && msg.data.measuredValue === 0xffff ?
            {illuminance: null} : convert(model, msg, ...args);
    return extend;
}
function diagnostics(raw) {
    const b = bytes(raw);
    if (b[0] !== 1) throw new Error('Unsupported lighting diagnostics record');
    const reasons = ['admitted', 'master_disabled', 'clock_unknown', 'outside_time_window',
        'lux_threshold_missing', 'too_bright_or_lux_invalid', 'resumed_fade', 'no_binding', 'configuration_uncertain',
        'binding_capacity_exceeded'];
    return {version: b[0], phase: ['idle', 'active', 'releasing'][b[1] & 3],
        reason: reasons[b[1] >> 2] ?? 'unknown', clock_valid: !!b[2],
        clock_age_minutes: b.readUInt16LE(3), last_aps_status: b[5], last_zcl_status: b[6],
        configured: !!(b[7] & 1), off_unconfirmed: !!(b[7] & 2), stale_on_dropped: !!(b[7] & 4),
        transport_blocked: !!(b[7] & 8), binding_capacity_exceeded: !!(b[7] & 16),
        onoff_destinations: b[8], level_destinations: b[9], group_destinations: b[10],
        last_zcl_cluster: b[11] & 0x80 ? 8 : 6, last_zcl_command: b[11] & 0x7f};
}

function configStatus(raw) {
    const b = Buffer.from(raw?.data ?? raw);
    if (b.length !== 14 || b[0] !== 1) throw new Error('Unsupported configuration status record');
    const stages = ['none','parse','lux','voltage','nv_write','nv_read','nv_compare',
        'committed','duplicate','reconcile','stale_voltage'];
    return {version:b[0], stage:stages[b[1]] ?? 'unknown', status:b[2], transaction:b[3],
        sampled_mv:b.readUInt16LE(4), persistence_uncertain:!!b[6],
        config_session_budget_active:!!(b[7] & 1), normal_poll_seconds:b[8],
        responsiveness_mode:profiles[b[9]] ?? 'unknown', battery_sample_age_seconds:
            b.readUInt16LE(10) === 65535 ? null : b.readUInt16LE(10),
        brightness_mode:modes[b[12]] ?? 'unknown', previous_target_owned:b[12] === 1, last_sdk_nv_status:b[13]};
}

function parentLink(raw, noAckOnly = false) {
    const b = Buffer.from(raw?.data ?? raw);
    const liveness = b.length === 21 && b[0] === 2;
    if (!liveness && (b.length !== 16 || b[0] !== 1)) throw new Error('Unsupported parent link record');
    const address = b.readUInt16LE(2);
    const changeAge = b.readUInt16LE(13);
    const results = ['none', 'moved', 'same_parent', 'refused_or_busy', 'recovery_underway', 'fallback_rejoin', 'disconnected'];
    return {
        version: b[0], poor_link: !!(b[1] & 2),
        preferred_previous_parent: !!(b[1] & 4), lqi_fresh: !!(b[1] & 8),
        parent_short_address: address === 0xffff ? null : address,
        parent_average_lqi: b[5] ? b[4] : null, parent_cost: b[5] || null,
        poll_failures_60m: b[6], ...(noAckOnly ? {poll_no_ack_60m: b[6]} : {}),
        lighting_first_hop_failures_24h: b[7], parent_losses_60m: b[8], parent_changes: b[9],
        ...(liveness ? {
            rejoin_in_progress: !!(b[1] & 1), battery_ok: !(b[1] & 16),
            last_recovery_trigger: ['none', 'sdk_parent_lost', 'parent_probe', 'last_resort_reset', 'coordinator_route_repair'][b[10]] ?? 'unknown',
            last_rejoin_result: ['none', 'pending', 'failed', 'joined'][b[11]] ?? 'unknown',
            last_parent_probe: ['untested', 'answered', 'unreachable'][b[15]] ?? 'unknown',
            consecutive_coordinator_failures: b[16],
            minutes_since_coordinator_contact: b.readUInt16LE(17) === 0xffff ? null : b.readUInt16LE(17),
            recovery_resets: b[19],
            boot_reason: ['power_on_or_other', 'watchdog', 'last_resort_reset'][b[20]] ?? 'unknown',
        } : {
            rescan_mode: !!(b[1] & 1), battery_blocked: !!(b[1] & 16),
            phase_two_attempts: b[10], last_phase_two_result: results[b[11]] ?? 'unknown',
        }),
        last_lqi_floor: b[12], minutes_since_parent_change: changeAge === 0xffff ? null : changeAge,
    };
}

function enqueue(device, task) {
    // Bound queue growth; all requests read fresh state after the previous
    // transaction, including errors. No Promise.race releases the radio slot.
    let queue = pendingWrites.get(device);
    if (!queue) {
        queue = {tail: Promise.resolve(), count:0};
        pendingWrites.set(device, queue);
    }
    if (queue.count >= 4) throw new Error('Configuration queue full; read back and retry later');
    queue.count++;
    const result = queue.tail.then(task);
    queue.tail = result.then(() => {queue.count--;}, () => {queue.count--;});
    return result;
}

function writeConfig(entity, device, patch) {
    const isCandidate = adaptive(device);
    const hasRules = hasLuxRules(device);
    const opts = isCandidate ? candidateOptions : options;
    const attrs = isCandidate ? ['configuration', 'configStatus'] : ['configuration'];
    const read = () => entity.read('nativeControl', attrs, opts);
    const verified = (result) => {
        if (isCandidate && configStatus(result.configStatus).persistence_uncertain)
            throw new Error('Persistence uncertain; inspect config status before any retry');
        return result;
    };
    const write = async () => {
        const readWithRetry = async () => {
            try { return await read(); }
            catch (error) {
                if (!isCandidate) throw error;
                // Only repeat a read, not a possibly executed write.
                return read();
            }
        };
        const old = verified(await readWithRetry());
        const current = {...decode(old.configuration), ...(isCandidate ? candidateFields(old.configuration, hasRules) : {})};
        if (pirOnly(device) && (patch.lux_enabled === true || (current.lux_enabled && patch.lux_enabled !== false)))
            throw new Error('ZG-204Z has no illuminance sensor; disable lux filtering');
        const candidate = encode({...current, ...patch}, current, isCandidate, hasRules, bytes(old.configuration)[0]);
        const wanted = wire(candidate);
        if (isCandidate && bytes(old.configuration).equals(wanted))
            return {state: {...configState(old.configuration, true, hasRules),
                native_config_status: JSON.stringify(configStatus(old.configStatus))}};
        if (candidate.flags & 2) {
            const threshold = await entity.read(0x0401, [0x0010]);
            const target = Object.values(threshold)[0];
            if (typeof target !== 'number' || target === 0xffff)
                throw new Error('Set/read illuminance_threshold before enabling lux filtering');
        }
        let result;
        for (let attempt = 0; attempt < (isCandidate ? 2 : 1); attempt++) {
            let commandError;
            try {
                await entity.command('nativeControl', 'setConfig', candidate, isCandidate ? candidateCommandOptions : options);
            } catch (error) {
                if (!isCandidate) throw error;
                commandError = error;
            }
            try { result = verified(await readWithRetry()); }
            catch (error) {
                if (!isCandidate || error.message.includes('Persistence uncertain')) throw error;
                throw new Error('Configuration outcome unknown: independent readback failed', {cause: error});
            }
            if (bytes(result.configuration).equals(wanted)) break;
            const details = isCandidate ? configStatus(result.configStatus) : null;
            // A second idempotent write is permitted only after an independent
            // read proves unchanged configuration AND unchanged transaction
            // counter. Never overwrite unexpected state or retry a device
            // rejection, low voltage or uncertain persistence.
            if (isCandidate && attempt === 0 && commandError && !(commandError instanceof Zcl.StatusError) &&
                bytes(result.configuration).equals(bytes(old.configuration)) &&
                details.transaction === configStatus(old.configStatus).transaction)
                continue;
            throw new Error('Configuration readback differs: ' +
                (details ? JSON.stringify(details) : 'inspect before binding or retrying'), {cause: commandError});
        }
        return {state: {...configState(result.configuration, isCandidate, hasRules),
            ...(isCandidate ? {native_config_status:JSON.stringify(configStatus(result.configStatus))} : {})}};
    };
    return enqueue(device, write);
}

const native = {
    key: [...configProperties, 'native_diagnostics', 'native_config_status', 'parent_link', 'lux_diagnostics'],
    convertSet: async (entity, key, value, meta) => {
        if (!configProperties.includes(key)) throw new Error('Native diagnostics are read-only');
        const patch = configPatch(key, value, meta.message);
        if (!hasLuxRules(meta.device) && ruleProperties.some((property) => property in patch))
            throw new Error('This firmware does not support configurable lux rules');
        if (pirOnly(meta.device) && patch.lux_enabled === true)
            throw new Error('ZG-204Z has no illuminance sensor');
        if (!adaptive(meta.device) && ('brightness_mode' in patch || 'responsiveness_mode' in patch))
            throw new Error('This firmware does not support candidate settings');
        setup(meta, entity);
        return writeConfig(entity, meta.device, patch);
    },
    convertGet: async (entity, key, meta) => {
        setup(meta, entity);
        if (['lux_diagnostics', ...ruleProperties].includes(key) && !hasLuxRules(meta.device))
            throw new Error('This firmware does not support configurable lux rules');
        if (key === 'lux_diagnostics') {
            await enqueue(meta.device, () => entity.read('nativeControl', ['luxDiagnostics'], candidateOptions));
            return;
        }
        if (key === 'parent_link') {
            if (!hasParentLink(meta.device)) throw new Error('This firmware does not support parent link diagnostics');
            await enqueue(meta.device, () => entity.read('nativeControl', ['parentLink'], candidateOptions));
            return;
        }
        const isCandidate = adaptive(meta.device);
        if (['native_config_status','brightness_mode','responsiveness_mode'].includes(key) && !isCandidate)
            throw new Error('This firmware does not support candidate settings');
        const attrs = key === 'native_diagnostics' ? ['diagnostics'] : isCandidate ? ['configuration','configStatus'] : ['configuration'];
        // Read getters serialize behind in-flight writes, too.
        await enqueue(meta.device, () => entity.read('nativeControl', attrs, isCandidate ? candidateOptions : options));
    },
};
const remote = {
    key: ['remote_on_off'],
    convertSet: async (entity, key, value, meta) => {
        if (value !== 'ON' && value !== 'OFF') throw new Error('remote_on_off must be ON or OFF');
        const isCandidate = adaptive(meta?.device);
        const opts = isCandidate ? {disableDefaultResponse: false, timeout: 8000} : {disableDefaultResponse: false};
        const task = async () => {
            let commandError;
            try {
                await entity.command('genOnOff', value.toLowerCase(), {}, isCandidate ? {...opts, ...singleCommandAttempt} : opts);
            } catch (error) {
                if (!isCandidate) throw error;
                commandError = error;
            }
            const result = await entity.read('genOnOff', ['onOff'], opts);
            if (![0, 1, false, true].includes(result.onOff) || !!result.onOff !== (value === 'ON'))
                throw new Error('Remote-control enable readback differs', {cause: commandError});
            return {state: {remote_on_off: value}};
        };
        return meta?.device ? enqueue(meta.device, task) : task();
    },
    convertGet: async (entity, key, meta) => {
        const task = () => entity.read('genOnOff', ['onOff']);
        await (meta?.device ? enqueue(meta.device, task) : task());
    },
};

function makeDefinition(pir = false) {
return {
    // These exact builds share the native-control wire format. Other builds
    // continue to use the built-in device definition.
    fingerprint: pir ? [{modelID: 'ZG-204Z-z', manufacturerName: 'HOBEIAN', softwareBuildID: '3001-0159'},
        {modelID: 'ZG-204Z-z', manufacturerName: 'HOBEIAN', softwareBuildID: '3001-0165'}] : [
        {modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0149'},
        {modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0156'},
        {modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0157'},
        {modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0158'},
        {modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0159'},
        {modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0160'},
        {modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0161'},
        {modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0162'},
        {modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0163'},
        {modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0164'},
        {modelID: 'ZG-204ZL-z', softwareBuildID: '3001-0165'},
    ],
    model: pir ? 'ZG-204Z-z' : 'ZG-204ZL-z', vendor: 'Custom devices (DiY)',
    description: pir ? 'PIR-only motion sensor with native time rules and fades' : 'Luminance motion sensor with native conditional binding and fades',
    ota: true,
    extend: [
        m.deviceAddCustomCluster('nativeControl', cluster), m.battery(), m.occupancy(), ...(pir ? [] : [illuminanceExtend()]),
        m.enumLookup({name: 'power_on_behavior', cluster: 'genOnOff', attribute: 'startUpOnOff',
            lookup: {off: 0, on: 1, toggle: 2, previous: 255}, description: 'Power-on behavior'}),
        m.numeric({name: 'pir_timeout', cluster: 'msOccupancySensing', attribute: 'pirOToUDelay',
            unit: 's', valueMin: 0, valueMax: 65535, access: 'ALL', description: 'PIR timeout in seconds'}),
        ...(pir ? [] : [m.numeric({name: 'illuminance_threshold', cluster: 0x0401, attribute: {ID: 0x5003, type: Zcl.DataType.UINT24},
            unit: 'lx', valueMin: 0, valueMax: 1000000, access: 'ALL',
            description: 'Native illuminance threshold; lux condition can be disabled independently'})]),
    ],
    exposes: (device) => [
        e.binary('remote_on_off', ea.ALL, 'ON', 'OFF').withDescription('Enable the sensor\'s bound light control'),
        e.numeric('native_brightness_percent', ea.ALL).withUnit('%').withValueMin(0.4).withValueMax(100).withValueStep(0.1)
            .withDescription('Target brightness for native motion lighting. Changes are sent separately from Apply.'),
        (pir ? e.composite('native_lighting_schedule', 'native_lighting_schedule', ea.ALL)
            .withFeature(e.binary('time_enabled', ea.SET, true, false)) :
            e.composite('native_lighting_schedule', 'native_lighting_schedule', ea.ALL)
            .withFeature(e.binary('time_enabled', ea.SET, true, false))
            .withFeature(e.binary('lux_enabled', ea.SET, true, false)))
            .withFeature(e.text('start', ea.SET).withDescription('Inclusive local start, HH:MM'))
            .withFeature(e.text('end', ea.SET).withDescription('Exclusive local end, HH:MM; may cross midnight'))
            .withFeature(e.numeric('fade_in', ea.SET).withUnit('s').withValueMin(0).withValueMax(maxFadeSeconds).withValueStep(0.1))
            .withFeature(e.numeric('fade_out', ea.SET).withUnit('s').withValueMin(0).withValueMax(maxFadeSeconds).withValueStep(0.1)),
        e.text('native_diagnostics', ea.STATE_GET).withCategory('diagnostic')
            .withDescription('Native decision/clock/transport record; APS success does not prove lamp state'),
        ...(adaptive(device) ? [
            e.enum('brightness_mode', ea.ALL, modes)
                .withDescription(hasLuxRules(device) ?
                    'fixed uses sensor brightness and fade durations. previous_target_owned sends On/Off to bound lamps and groups, using their remembered brightness and transitions.' :
                    'fixed uses target brightness and sensor fade durations (unicast and groups); previous_target_owned sends standard unicast On/Off so each lamp preserves its remembered brightness and stored transition times (excludes groups).'),
            e.enum('responsiveness_mode', ea.ALL, profiles)
                .withDescription('Legacy preserves acquisition-linked polling; battery_saver 20 s, balanced 5 s, responsive 3 s. Battery qualification pending.'),
            e.text('native_config_status', ea.STATE_GET).withCategory('diagnostic')
                .withDescription('Last configuration transaction, persistence uncertainty, voltage sample age and normal poll interval'),
        ] : []),
        ...(hasLuxRules(device) ? [
            e.enum('condition_mode', ea.ALL, conditionModes)
                .withDescription('Require all enabled conditions, or allow either. With any selected, only a qualified light reading can satisfy the darkness branch.'),
            e.binary('lux_qualified', ea.ALL, true, false).withCategory('config')
                .withDescription('Enable the darkness branch of any mode after verifying the sensor with a controlled light test. Below-range readings are excluded.'),
            e.text('lux_diagnostics', ea.STATE_GET).withCategory('diagnostic')
                .withDescription('Status, ADC readings and age of the last illuminance acquisition'),
        ] : []),
        ...(hasParentLink(device) ? [
            e.text('parent_link', ea.STATE_GET).withCategory('diagnostic')
                .withDescription('Parent signal quality and the last recovery decision'),
        ] : []),
    ],
    fromZigbee: [
        {cluster: 'nativeControl', type: ['readResponse', 'attributeReport'], convert: (model, msg) => {
            const result = msg.data.configuration === undefined ? {} :
                configState(msg.data.configuration, adaptive(msg.device), hasLuxRules(msg.device));
            if (msg.data.configStatus !== undefined) result.native_config_status = JSON.stringify(configStatus(msg.data.configStatus));
            if (msg.data.diagnostics !== undefined) result.native_diagnostics = JSON.stringify(diagnostics(msg.data.diagnostics));
            if (hasParentLink(msg.device) && msg.data.parentLink !== undefined)
                result.parent_link = JSON.stringify(parentLink(msg.data.parentLink, msg.device?.softwareBuildID === '3001-0161'));
            if (hasLuxRules(msg.device) && msg.data.luxDiagnostics !== undefined)
                result.lux_diagnostics = JSON.stringify(luxDiagnostics(msg.data.luxDiagnostics));
            return result;
        }},
        {cluster: 'genOnOff', type: ['readResponse', 'attributeReport'], convert: (model, msg) =>
            ![0, 1, false, true].includes(msg.data.onOff) ? {} : {remote_on_off: msg.data.onOff ? 'ON' : 'OFF'}},
    ],
    toZigbee: [native, remote],
};
}

// One external converter registers both exact hardware/build fingerprints.
export const pirOnlyDefinition = makeDefinition(true);
export const zg204zlDefinition = makeDefinition();
export default [zg204zlDefinition, pirOnlyDefinition];
