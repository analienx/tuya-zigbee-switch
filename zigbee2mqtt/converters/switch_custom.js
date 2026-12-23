const {
    numeric,
    enumLookup,
    deviceEndpoints,
    onOff,
    electricityMeter,
    text,
    binary,
    windowCovering,
    deviceAddCustomCluster,
    commandsOnOff,
    commandsLevelCtrl,
    poll,
} = require("zigbee-herdsman-converters/lib/modernExtend");
const {assertString, determineEndpoint} = require("zigbee-herdsman-converters/lib/utils");
const reporting = require("zigbee-herdsman-converters/lib/reporting");
const constants = require("zigbee-herdsman-converters/lib/constants");
const Zcl = require('zigbee-herdsman').Zcl;

// Current ZHC text() lacks a label argument while the expose itself supports
// withLabel(). Keep the property stable and improve only presentation metadata.
const withExposeLabel = (extend, label) => {
    for (const expose of extend.exposes || []) {
        if (typeof expose.withLabel === "function") expose.withLabel(label);
    }
    return extend;
};

/********************************************************************
  This file (`switch_custom.js`) is generated. 
  
  You can edit it for testing, but for PRs please use:
  - `device_db.yaml`                - add or edit devices
  - `switch_custom.md.jinja`        - update the template
  - `make_z2m_custom_converters.py` - update generation script

  Generate with: `make tools/update_converters`
********************************************************************/

// BSEED_SOCKET_RECONNECT_READ_START
// Zigbee2MQTT availability calls convertGet with the default endpoint (1).
// BSEED socket relay state lives on input genOnOff endpoint 2. Keep writes,
// exposures and all other converter definitions unchanged.
const bseedSocketRelayOnOff = () => {
    const extension = onOff({ endpointNames: ["relay"] });
    const stateConverter = extension.toZigbee.find((converter) => converter.key.includes("state"));
    const originalGet = stateConverter.convertGet;
    stateConverter.convertGet = async (endpoint, key, meta) => {
        const relay = meta.device?.getEndpoint(2);
        if (!relay) throw new Error("BSEED socket relay endpoint 2 unavailable for state read");
        return originalGet(relay, key, meta);
    };
    // MQTT /get {state: ""} has no endpoint name. Z2M publish filters out
    // endpoint-scoped converters before convertGet, unlike availability.
    // Supply a read-only fallback; explicit state_relay writes keep their
    // existing converter and generic state writes gain no new behavior.
    extension.toZigbee.push({key: ["state"], convertGet: stateConverter.convertGet});
    return extension;
};
// BSEED_SOCKET_RECONNECT_READ_END


const bseedRelaySchedule = () => {
    const {presets: e, access: ea} = require("zigbee-herdsman-converters/lib/exposes");
    const property = "relay_schedule";
    const attribute = 0xff05;
    const holdover = 0xff06;
    const clockProperty = "relay_schedule_clock";
    const days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
    const limit = 8;
    const supports = device => device?.getEndpoint?.(2)?.supportsOutputCluster?.("genTime") === true;
    const relay = device => {
        if (!supports(device)) throw new Error("Relay schedule is unavailable on this firmware");
        return device.getEndpoint(2);
    };

    const encode = entries => {
        if (!Array.isArray(entries) || entries.length > limit)
            throw new Error("Relay schedule must contain zero to eight entries");
        const slots = entries.map(entry => {
            if (!entry || typeof entry !== "object" || Array.isArray(entry))
                throw new Error("Relay schedule entries must be objects");
            const {days: selected, time, action} = entry;
            if (!Array.isArray(selected) || selected.length === 0 || !selected.every(day => days.includes(day)) ||
                new Set(selected).size !== selected.length)
                throw new Error("Select at least one weekday without duplicates");
            if (typeof time !== "string" || !/^([01]\d|2[0-3]):[0-5]\d$/.test(time))
                throw new Error("Relay schedule time must be HH:MM");
            if (action !== "ON" && action !== "OFF") throw new Error("Relay schedule action must be ON or OFF");
            const [hour, minute] = time.split(":").map(Number);
            return {
                mask: selected.reduce((mask, day) => mask | 1 << days.indexOf(day), 0),
                minute: hour * 60 + minute,
                action: action === "ON" ? 1 : 0,
            };
        });
        slots.sort((a, b) => a.minute - b.minute || a.mask - b.mask);
        let minute = -1;
        let usedDays = 0;
        for (const slot of slots) {
            if (slot.minute !== minute) {
                minute = slot.minute;
                usedDays = 0;
            }
            if (usedDays & slot.mask) throw new Error("Relay schedule entries overlap");
            usedDays |= slot.mask;
        }
        return [1, slots.length, ...slots.flatMap(slot => [slot.mask, slot.minute & 0xff, slot.minute >> 8, slot.action])];
    };

    const decode = raw => {
        if ((!Buffer.isBuffer(raw) && !Array.isArray(raw)) || raw.length < 2 || raw[0] !== 1 ||
            raw[1] > limit || raw.length !== 2 + raw[1] * 4)
            throw new Error("Relay schedule read-back is missing or invalid");
        const entries = [];
        const pad = number => String(number).padStart(2, "0");
        for (let i = 2; i < raw.length; i += 4) {
            const minute = raw[i + 1] + raw[i + 2] * 256;
            if (raw[i] < 1 || raw[i] > 127 || minute >= 1440 || raw[i + 3] > 1)
                throw new Error("Invalid relay schedule entry read back from socket");
            entries.push({
                days: days.filter((_, bit) => raw[i] & 1 << bit),
                time: pad(Math.floor(minute / 60)) + ":" + pad(minute % 60),
                action: raw[i + 3] === 1 ? "ON" : "OFF",
            });
        }
        return entries;
    };

    const entry = e.composite("entry", "entry", ea.ALL)
        .withFeature(e.list("days", ea.ALL, e.enum("day", ea.ALL, days)).withLengthMin(1).withLengthMax(7))
        .withFeature(e.text("time", ea.ALL).withDescription("Local time in HH:MM"))
        .withFeature(e.enum("action", ea.ALL, ["ON", "OFF"]));
    const expose = e.list(property, ea.ALL, entry).withLengthMax(limit)
        .withLabel("Relay schedule")
        .withDescription("Weekly relay actions in local time. An empty list disables scheduling.")
        .withCategory("config");

    const clock = e.text(clockProperty, ea.STATE_GET).withLabel("Relay schedule clock")
        .withDescription("Time until clock holdover expires, or waiting for sync.")
        .withCategory("diagnostic");
    return {
        isModernExtend: true,
        exposes: [device => !device || supports(device) ? [expose, clock] : []],
        fromZigbee: [{
            cluster: "genOnOff",
            type: ["readResponse", "attributeReport"],
            convert: (model, msg) => {
                if (msg.endpoint.ID !== 2 || !supports(msg.device)) return;
                const state = {};
                if (attribute in msg.data) {
                    try {
                        const entries = decode(msg.data[attribute]);
                        encode(entries); // Reject overlaps in received records too.
                        state[property] = entries;
                    } catch {
                        // Ignore a malformed report. Explicit set still verifies read-back.
                    }
                }
                const remaining = msg.data[holdover];
                if (Number.isInteger(remaining) && remaining >= 0 && remaining <= 64801)
                    state[clockProperty] = remaining === 64801 ? "waiting_for_sync" :
                        (remaining === 0 ? "expired" : String(remaining) + " s remaining");
                return state;
            },
        }],
        toZigbee: [{
            key: [property],
            convertGet: async (entity, key, meta) => {
                await relay(meta.device).read("genOnOff", [attribute]);
            },
            convertSet: async (entity, key, value, meta) => {
                const endpoint = relay(meta.device);
                const expected = encode(value);
                await endpoint.write("genOnOff", {[attribute]: {value: expected, type: 0x41}});
                const response = await endpoint.read("genOnOff", [attribute]);
                const actual = decode(response[attribute]);
                if (!Buffer.from(encode(actual)).equals(Buffer.from(expected)))
                    throw new Error("Socket did not save the requested relay schedule");
                return {state: {[property]: actual}};
            },
        }, {
            key: [clockProperty],
            convertGet: async (entity, key, meta) => {
                await relay(meta.device).read("genOnOff", [holdover]);
            },
        }],
    };
};
// AVATTO_RECONNECT_READ_START
// Availability passes the default controller endpoint without an endpoint name.
// Read each physical relay; named MQTT reads retain their exact relay target.
const avattoRelayOnOff = (relayEndpoints) => {
    const extension = onOff({ endpointNames: Object.keys(relayEndpoints) });
    const stateConverter = extension.toZigbee.find((converter) => converter.key.includes("state"));
    const originalGet = stateConverter.convertGet;
    stateConverter.convertGet = async (endpoint, key, meta) => {
        const name = meta.endpoint_name;
        const ids = Object.values(relayEndpoints);
        let targets;
        if (name !== undefined && name !== null) {
            if (!Object.prototype.hasOwnProperty.call(relayEndpoints, name)) throw new Error("Unknown AVATTO relay endpoint: " + name);
            targets = [relayEndpoints[name]];
        } else {
            // A named endpoint may be passed directly by callers; default EP1
            // has no relay state and is the reconnect/all-relay case.
            targets = ids.includes(endpoint?.ID) ? [endpoint.ID] : ids;
        }
        const relays = targets.map((id) => {
            const relay = meta.device?.getEndpoint(id);
            if (!relay) throw new Error("AVATTO relay endpoint " + id + " unavailable for state read");
            return relay;
        });
        for (const relay of relays) await originalGet(relay, key, meta);
    };
    extension.toZigbee.push({key: ["state"], convertGet: stateConverter.convertGet});
    return extension;
};
// AVATTO_RECONNECT_READ_END

// BSEED_PM_METER_START
// Legacy v8u4 Routers use different scales. Fixed scales are safe only for
// explicit build contracts; unknown builds must use actual scale reads.
const bseedPmElectricityMeter = () => {
    const exposes = require('zigbee-herdsman-converters/lib/exposes');
    const legacy = electricityMeter({
        power: {max: 60}, current: {max: 300},
        voltage: {max: 300}, energy: {max: 600, change: 1},
    });
    const fixed = electricityMeter({
        // Explicit change overrides are RAW ZCL units in modernExtend.
        // Match the provisioner so normal configure needs no repair pass.
        power: {min: 10, max: 60, change: 5, multiplier: 1, divisor: 1},
        current: {min: 5, max: 300, change: 50, multiplier: 1, divisor: 1000},
        voltage: {min: 5, max: 300, change: 5, multiplier: 1, divisor: 100},
        energy: {min: 10, max: 600, change: 1, multiplier: 1, divisor: 1000},
    });
    // Every BSEED PM build from cli6/r7 on uses the scale contract set in
    // src/zigbee/electrical_measurement_cluster.c and metering_cluster.c, so the
    // converter recognises the build family instead of a per-release list. A
    // firmware that changes the scales must leave the 1.2.5-bseed family
    // (tests/test_bseed_converter_family.py pins the firmware constants).
    const fixedScaleFamily = /^1\.2\.5-bseed(r|cli)(\d+)$/;
    const fixedScaleFirst = {r: 7, cli: 6};
    const fixedScaleExcluded = new Set(["1.2.5-bseedr10", "1.2.5-bseedcli7"]);
    const isFixedScaleBuild = build => {
        const match = fixedScaleFamily.exec(build || "");
        return Boolean(match) && Number(match[2]) >= fixedScaleFirst[match[1]] &&
            !fixedScaleExcluded.has(build);
    };
    const hasFixedScaleContract = device => device?.modelID === "TS011F-BS-PM" &&
        device.manufacturerName === "b28wrpvx" && isFixedScaleBuild(device.softwareBuildID);
    const scales = {
        haElectricalMeasurement: {acVoltageMultiplier: 1, acVoltageDivisor: 100,
            acCurrentMultiplier: 1, acCurrentDivisor: 1000, acPowerMultiplier: 1, acPowerDivisor: 1},
        seMetering: {multiplier: 1, divisor: 1000},
    };
    // Reports can precede configure after interview/restart. Establish the
    // known firmware contract before decoding, not after publishing raw units.
    // Clone converters: mutating a shared ZHC converter would affect the fleet.
    legacy.fromZigbee = legacy.fromZigbee.map(converter => ({...converter,
        convert: (model, msg, publish, options, meta) => {
            const values = scales[msg.cluster];
            // This persistent per-device option is set and acknowledged BEFORE
            // OTA submission. Do not decode new payload units using stale Basic
            // metadata. Only the verified-identity recovery step clears it.
            if (values && options?.bseed_pm_telemetry_quarantine === true) return {};
            if (values && hasFixedScaleContract(msg.device) &&
                Object.entries(values).some(([key, value]) => msg.endpoint.getClusterAttributeValue(msg.cluster, key) !== value)) {
                msg.endpoint.saveClusterAttributeKeyValue(msg.cluster, values);
                msg.endpoint.save();
            }
            // ZCL UINT48 all-ones means unknown (e.g. an unreadable NVM
            // baseline). ZHC otherwise scales it into an enormous energy total.
            // Preserve other attributes and the shared incoming message.
            if (msg.cluster === 'seMetering' && msg.data.currentSummDelivered === 0xffffffffffff) {
                const data = {...msg.data};
                delete data.currentSummDelivered;
                msg = {...msg, data};
            }
            const decoded = converter.convert(model, msg, publish, options, meta);
            // Stamp ONLY a real incoming ZCL activePower reading. Zigbee2MQTT
            // cache_state may repeat old "power" in unrelated relay responses.
            // BSEED's pinned PM firmware contract uses power multiplier/divisor 1/1.
            if (msg.cluster === 'haElectricalMeasurement' &&
                hasFixedScaleContract(msg.device) &&
                Number.isFinite(msg.data?.activePower) &&
                decoded && typeof decoded === 'object') {
                return {...decoded, bseed_pm_sample_time_ms: Date.now(),
                    bseed_pm_sample_power_w: msg.data.activePower};
            }
            return decoded;
        },
    }));
    const legacyConfigure = legacy.configure || [];
    legacy.options = [...(legacy.options || []),
        new exposes.Binary('bseed_pm_telemetry_quarantine', exposes.access.SET, true, false)
            .withDescription('Pause metering publication during a firmware update until its identity is verified.')];
    legacy.configure = [async (device, coordinatorEndpoint, definition) => {
        const verified = hasFixedScaleContract(device);
        const configure = verified ? fixed.configure : legacyConfigure;
        for (const step of configure || []) await step(device, coordinatorEndpoint, definition);
    }];
    return legacy;
};
// BSEED_PM_METER_END

const romasku = {
    switchAction: (name, endpointName) =>
        enumLookup({
            name,
            endpointName,
            lookup: { on_off: 0, off_on: 1, toggle_simple: 2, toggle_smart_sync: 3, toggle_smart_opposite: 4 },
            cluster: "genOnOffSwitchCfg",
            attribute: {ID: 0x0010, type: 0x30, required: true, write: true, min: 0, max: 4}, // Enum8
            label: "Button command behavior",
            description: `Controls which On/Off command the wall control produces:
            - on_off: When switch physically moved to position 1 it always generates ON command, and when moved to position 2 it generates OFF command
            - off_on: Same as on_off, but positions are swapped
            - toggle_simple: Any press of physical switch will TOGGLE the relay and send TOGGLE command to binds
            - toggle_smart_sync: Any press of physical switch will TOGGLE the relay and send corresponding ON/OFF command to keep binds in sync with relay
            - toggle_smart_opposite: Any press of physical switch: TOGGLE the relay and send corresponding ON/OFF command to keep binds in the state opposite to the relay`,
            entityCategory: "config",
        }),
    switchMode: (name, endpointName) =>
        enumLookup({
            name,
            endpointName,
            lookup: { toggle: 0, momentary: 1, momentary_nc: 2 },
            cluster: "genOnOffSwitchCfg",
            attribute: { ID: 0xff00, type: 0x30 }, // Enum8
            label: "Button type",
            description: "Electrical type of the wall control: toggle/rocker, momentary push button, or normally-closed momentary input.",
            entityCategory: "config",
        }),
    relayMode: (name, endpointName) =>
        enumLookup({
            name,
            endpointName,
            lookup: { detached: 0, press_start: 1, short_press: 3, long_press: 2},
            cluster: "genOnOffSwitchCfg",
            attribute: { ID: 0xff01, type: 0x30 }, // Enum8
            label: "Local relay trigger",
            description: "Controls when this physical button changes its assigned local Zigbee relay state. This is independent of Physical relay behavior: the Zigbee relay state can change even when the electrical output is forced Always on or Always off.",
            entityCategory: "config",
        }),
    relayIndex: (name, endpointName, relay_cnt) =>
        enumLookup({
            name,
            endpointName,
            lookup: Object.fromEntries(
                Array.from({ length: relay_cnt || 2 }, (_, i) => [`relay_${i + 1}`, i + 1])
            ),
            cluster: "genOnOffSwitchCfg",
            attribute: { ID: 0xff02, type: 0x20 }, // uint8
            label: "Assigned local relay",
            description: "Selects which local relay endpoint this wall control changes.",
            entityCategory: "config",
        }),
    bindedMode: (name, endpointName) =>
        enumLookup({
            name,
            endpointName,
            lookup: { disabled: 0, press_start: 1, short_press: 3, long_press: 2},
            cluster: "genOnOffSwitchCfg",
            attribute: { ID: 0xff05, type: 0x30 }, // Enum8
            label: "Bound-device trigger",
            description: "Controls when this button sends commands directly to Zigbee-bound devices or groups.",
            entityCategory: "config",
        }),
    longPressDuration: (name, endpointName) =>
        numeric({
            name,
            endpointNames: [endpointName],
            cluster: "genOnOffSwitchCfg",
            attribute: { ID: 0xff03, type: 0x21 }, // uint16
            label: "Long-press threshold",
            description: "How long the button must be held before it is treated as a long press.",
            unit: "ms",
            valueMin: 0,
            valueMax: 5000,
            entityCategory: "config",
        }),
    levelMoveRate: (name, endpointName) =>
        numeric({
            name,
            endpointNames: [endpointName],
            cluster: "genOnOffSwitchCfg",
            attribute: { ID: 0xff04, type: 0x20 }, // uint8
            label: "Hold dimming speed",
            description: "Brightness-change rate sent in Zigbee Level Control Move commands while the button is held.",
            unit: "level/s",
            valueMin: 1,
            valueMax: 255,
            entityCategory: "config",
        }),
    pressAction: (name, endpointName) =>
        enumLookup({
            name,
            endpointName,
            access: "STATE_GET",
            lookup: { released: 0, press: 1, long_press: 2, position_on: 3, position_off: 4 },
            cluster: "genMultistateInput",
            attribute: "presentValue",
            label: "Last button action",
            description: "Most recently reported physical button action.",
            entityCategory: "diagnostic",
        }),
    relayIndicatorMode: (name, endpointName) =>
        enumLookup({
            name,
            endpointName,
            lookup: { same: 0, opposite: 1, manual: 2 },
            cluster: "genOnOff",
            attribute: { ID: 0xff01, type: 0x30 }, // Enum8
            label: "Indicator LED behavior",
            description: "same: LED follows the relay's virtual On/Off state; opposite: LED shows the inverse state; manual: LED state is controlled separately with Indicator LED state.",
            entityCategory: "config",
        }),
    bseedTs0726IndicatorMode: (name, endpointName) => {
        const result = enumLookup({
            name,
            endpointName,
            lookup: {"Logical state": 0, "Inverse logical state": 1, "Manual": 2, "Physical output": 3, "Binding status": 4},
            cluster: "genOnOff",
            attribute: {ID: 0xff01, type: 0x30},
            label: "Indicator LED behavior",
            description: "Logical state follows Zigbee On/Off; Inverse logical state shows its opposite; Manual controls LED state separately; Physical output follows relay output; Binding status follows local bound-light command intent, not confirmation of the light's state. LED behavior does not change electrical output.",
            entityCategory: "config",
        });
        for (const expose of result.exposes || []) {
            if (typeof expose.withProperty === "function") expose.withProperty(name);
        }
        return result;
    },
    relayIndicator: (name, endpointName) =>
        binary({
            name,
            endpointName,
            valueOn: ["ON", 1],
            valueOff: ["OFF", 0],
            cluster: "genOnOff",
            attribute: {ID: 0xff02, type: 0x10},  // Boolean
            label: "Indicator LED state",
            description: "Manual state of the panel indicator LED. Used when Indicator LED behavior is set to manual.",
            access: "ALL",
            entityCategory: "config",
        }),
    relayPhysicalMode: (name, endpointName) => {
        const result = enumLookup({
            name,
            endpointName,
            // UI/MQTT vocabulary only. Firmware/NVM ABI remains 0/1/2 =
            // ATTACHED / DETACHED_ON / DETACHED_OFF.
            lookup: { follow_state: 0, always_on: 1, always_off: 2 },
            cluster: "genOnOff",
            attribute: {ID: 0xff03, type: 0x30}, // Enum8
            label: "Physical relay behavior",
            description: `Controls the electrical relay independently of the Zigbee On/Off state.
Follow state: the physical relay follows the Zigbee On/Off state; selecting it immediately synchronizes the electrical output to the current Zigbee state.
Always on: keeps the physical output energized. Recommended for smart bulbs or other loads that must remain powered; Zigbee state, button actions and bindings can continue independently.
Always off: keeps the physical output de-energized while the Zigbee state can continue to change independently.
Changing this setting can immediately switch mains power. The setting is stored and restored after restart.`,
            entityCategory: "config",
        });

        // The generator already includes the logical relay name in `name`
        // (e.g. relay_left_physical_mode). Current ZHC withEndpoint() appends
        // the endpoint again to expose.property, which would otherwise create
        // relay_left_physical_mode_relay_left. This feature is new and not yet
        // deployed, so normalize only this new property before its MQTT ABI is
        // frozen. Endpoint metadata remains intact for UI grouping/routing.
        for (const expose of result.exposes || []) {
            if (typeof expose.withProperty === "function") expose.withProperty(name);
        }
        return result;
    },
    batteryPercentage: () => {
        const result = numeric({
            name: "battery",
            cluster: "genPowerCfg",
            attribute: "batteryPercentageRemaining",
            description: "Remaining battery in %",
            valueMin: 0,
            valueMax: 100,
            unit: "%",
            access: "STATE_GET",
            entityCategory: "diagnostic",
        });
        // Patch fromZigbee to convert ZCL 0-200 to 0-100%
        const origConvert = result.fromZigbee[0].convert;
        result.fromZigbee[0].convert = (model, msg, publish, options, meta) => {
            const r = origConvert(model, msg, publish, options, meta);
            if (r && r.battery !== undefined) {
                r.battery = Math.round(r.battery / 2);
            }
            return r;
        };
        return result;
    },
    networkIndicator: (name, endpointName) =>
        binary({
            name,
            endpointName,
            valueOn: ["ON", 1],
            valueOff: ["OFF", 0],
            cluster: "genBasic",
            attribute: {ID: 0xff01, type: 0x10},  // Boolean
            label: "Network indicator",
            description: "Controls the dedicated network-status indicator LED.",
            access: "ALL",
            entityCategory: "config",
        }),
    multiPressResetCount: (name, endpointName) =>
        numeric({
            name,
            endpointNames: [endpointName],
            cluster: "genBasic",
            attribute: { ID: 0xff02, type: 0x20 }, // uint8
            label: "Factory-reset press count",
            description: "Number of consecutive button presses required to trigger factory reset. Set to 0 to disable multi-press reset.",
            valueMin: 0,
            valueMax: 255,
            entityCategory: "config",
        }),
    ledBrightness: (name, endpointName) => {
        // Basic 0xFF03 exists from PM r24/cli27 and non-PM r21/c19 on; older
        // builds of the same models would answer UNSUPPORTED_ATTRIBUTE, so
        // the setting is exposed per device, from its reported build.
        const first = {"1.2.5": {r: 24, cli: 27}, "1.1.3": {r: 21, c: 19}};
        const supported = device => {
            if (!device) return true;  // definition listing without a device
            const match = /^(1\.2\.5|1\.1\.3)-bseed(r|cli|c)(\d+)$/.exec(device.softwareBuildID || "");
            const minimum = match && first[match[1]][match[2]];
            return Boolean(minimum) && Number(match[3]) >= minimum;
        };
        const base = numeric({
            name,
            endpointNames: [endpointName],
            cluster: "genBasic",
            attribute: { ID: 0xff03, type: 0x20 }, // uint8
            label: "LED brightness",
            description: "Brightness of the indicator LEDs while lit, in percent.",
            unit: "%",
            valueMin: 1,
            valueMax: 100,
            valueStep: 1,
            entityCategory: "config",
        });
        // A successful ZCL write does not prove the NV commit succeeded.
        // Read the value actually in effect instead of publishing the numeric
        // extension's optimistic value (also handles firmware clamping).
        const toZigbee = base.toZigbee.map(converter => ({...converter,
            convertSet: async (entity, key, value, meta) => {
                await converter.convertSet(entity, key, value, meta);
                const response = await determineEndpoint(entity, meta, "genBasic").read("genBasic", [0xff03]);
                const actual = response[0xff03];
                if (!Number.isInteger(actual) || actual < 1 || actual > 100)
                    throw new Error("LED brightness readback is missing or invalid");
                return {state: {[key]: actual}};
            },
        }));
        return {...base, toZigbee, exposes: [(device, options) => supported(device) ?
            base.exposes.flatMap(e => typeof e === "function" ? e(device, options) : [e]) : []]};
    },
    linkDiagnostics: () => {
        // Basic 0xFF13 link snapshot (layout: src/telink/hal/zigbee_network.c,
        // schema 1), present from PM r19/cli22 and non-PM r18/c16 on. Read-only
        // diagnostics: what the socket itself sees of its uplink, i.e. a
        // Client's parent or a Router's next hop towards the coordinator.
        const exposes = require("zigbee-herdsman-converters/lib/exposes");
        const ea = exposes.access;
        const ATTR = 0xff13;
        const first = {"1.2.5": {r: 19, cli: 22}, "1.1.3": {r: 18, c: 16}};
        const supported = device => {
            if (!device) return true;  // definition listing without a device
            const match = /^(1\.2\.5|1\.1\.3)-bseed(r|cli|c)(\d+)$/.exec(device.softwareBuildID || "");
            const minimum = match && first[match[1]][match[2]];
            return Boolean(minimum) && Number(match[3]) >= minimum;
        };
        // Friendly names live in Zigbee2MQTT's settings, which converters
        // cannot reach. Read them (names only) from its data directory at most
        // once a minute; any failure falls back to the IEEE address.
        const names = {at: -Infinity, map: new Map()};
        const friendlyName = ieee => {
            if (Date.now() - names.at > 60_000) {
                names.at = Date.now();
                try {
                    const fs = require("fs");
                    const path = require("path");
                    const yaml = require("js-yaml");
                    const dir = process.env.ZIGBEE2MQTT_DATA || path.join(process.cwd(), "data");
                    const load = file => yaml.load(fs.readFileSync(path.join(dir, file), "utf8")) || {};
                    const settings = load("configuration.yaml");
                    const files = [].concat(settings.devices || []);
                    const devices = typeof settings.devices === "object" && !Array.isArray(settings.devices) ?
                        [settings.devices] : files.filter(f => typeof f === "string").map(load);
                    const map = new Map();
                    for (const group of devices)
                        for (const [key, value] of Object.entries(group || {}))
                            if (value && typeof value.friendly_name === "string") map.set(key.toLowerCase(), value.friendly_name);
                    names.map = map;
                } catch (error) {
                    names.map = new Map();
                }
            }
            return names.map.get(ieee.toLowerCase());
        };
        const uplinkName = (device, nwk) => {
            if (nwk === 0x0000) return "Coordinator";
            let ieee;
            try {
                ieee = device?.constructor?.byNetworkAddress?.(nwk)?.ieeeAddr;
            } catch (error) {
                ieee = undefined;
            }
            const hex = `0x${nwk.toString(16).padStart(4, "0")}`;
            if (!ieee) return hex;
            return friendlyName(ieee) || ieee;
        };
        const decode = (value, device) => {
            const bytes = Buffer.isBuffer(value) ? value : Array.isArray(value) ? Buffer.from(value) : null;
            if (!bytes || bytes.length < 16 || bytes[0] !== 1) return {};
            const known = (bytes[1] & 0x04) !== 0;
            const nwk = bytes.readUInt16LE(2);
            return {
                zigbee_uplink: nwk === 0xffff ? "none" : uplinkName(device, nwk),
                zigbee_uplink_lqi: known ? bytes[4] : null,
                zigbee_uplink_cost: known ? bytes[5] : null,
                zigbee_link_failures_1h: bytes[6],
            };
        };
        const fromZigbee = [{
            cluster: "genBasic",
            type: ["attributeReport", "readResponse"],
            convert: (model, msg, publish, options, meta) => {
                if (!(ATTR in (msg.data || {})) || !supported(msg.device)) return;
                return decode(msg.data[ATTR], msg.device);
            },
        }];
        const list = [
            new exposes.Text("zigbee_uplink", ea.STATE).withLabel("Zigbee parent / next hop")
                .withDescription("Client: the Router it is joined through. Router: the next hop towards the coordinator. Refreshed every few minutes.")
                .withCategory("diagnostic"),
            new exposes.Numeric("zigbee_uplink_lqi", ea.STATE).withLabel("Uplink LQI").withValueMin(0).withValueMax(255)
                .withDescription("Link quality this socket measures on frames from its parent / next hop (0-255).")
                .withCategory("diagnostic"),
            new exposes.Numeric("zigbee_uplink_cost", ea.STATE).withLabel("Uplink cost").withValueMin(0).withValueMax(7)
                .withDescription("Zigbee link cost to the parent / next hop (1 best, 7 worst).")
                .withCategory("diagnostic"),
            new exposes.Numeric("zigbee_link_failures_1h", ea.STATE).withLabel("Link failures (last hour)").withValueMin(0)
                .withDescription("Client: parent losses in the last hour. Router: failed coordinator probes.")
                .withCategory("diagnostic"),
        ];
        const result = {fromZigbee, isModernExtend: true,
            exposes: [(device, options) => supported(device) ? list : []]};
        // poll() is missing from old Zigbee2MQTT 1.x converter libraries.
        if (typeof poll === "function") {
            result.onEvent = poll({
                key: "bseed_link_diagnostics",
                defaultIntervalSeconds: 300,
                poll: async device => {
                    if (supported(device)) await device.getEndpoint(1)?.read("genBasic", [ATTR]);
                },
            }).onEvent;
        }
        return result;
    },
    incidentDiagnostics: () => {
        // Basic 0xFF14 incident journal summary (layout: src/base_components/incident_journal.h,
        // schema 1), present on BSEED PM builds from r27/cli30 on. Read-only diagnostics;
        // full record pagination uses Basic 0xFF15 via helper_scripts/bseed_incident_collect.py.
        const exposes = require("zigbee-herdsman-converters/lib/exposes");
        const ea = exposes.access;
        const ATTR = 0xff14;
        const first = {r: 27, cli: 30};
        const supported = device => {
            if (!device) return true;
            const match = /^1\.2\.5-bseed(r|cli)(\d+)$/.exec(device.softwareBuildID || "");
            return Boolean(match) && Number(match[2]) >= first[match[1]];
        };
        const typeNames = {
            1: "boot", 2: "controlled_reboot", 3: "time_anchor", 4: "protection_alarm",
            5: "protection_trip", 6: "protection_rearm", 7: "protection_lockout",
            8: "voltage_anomaly", 9: "meter_stall", 10: "meter_saturated",
            11: "unexpected_current", 12: "config_changed", 13: "summary_12h",
            14: "storage_fault", 32: "relay_transition", 33: "command_denied",
        };
        const originNames = {
            0: "unknown", 1: "local_button", 2: "zigbee_direct", 3: "zigbee_level",
            4: "schedule", 5: "protection", 6: "boot_restore", 7: "zigbee_attr",
            8: "meter", 9: "system",
        };
        const decode = value => {
            const bytes = Buffer.isBuffer(value) ? value : Array.isArray(value) ? Buffer.from(value) : null;
            if (!bytes || bytes.length !== 48 || bytes[0] !== 1) return {};
            const flags = bytes[1];
            const bootEpoch = bytes.readUInt16LE(2);
            const critCount = bytes[12];
            const transCount = bytes[14];
            const critOver = bytes.readUInt16LE(16);
            const transOver = bytes.readUInt16LE(18);
            const tornCount = bytes.readUInt16LE(20);
            const coalesced = bytes.readUInt16LE(22);
            const status = [];
            if ((flags & 0x01) === 0) status.push("clock_unsynced");
            if (flags & 0x02) status.push(`crit_wrapped(${critOver})`);
            if (flags & 0x04) status.push(`trans_wrapped(${transOver})`);
            if (flags & 0x08) status.push(`torn(${tornCount})`);
            if (flags & 0x10) status.push("time_jump");
            if (flags & 0x20) status.push("nv_fault");
            if (flags & 0x40) status.push("last_boot_controlled");
            if (coalesced > 0) status.push(`coalesced(${coalesced})`);
            let lastCritical = "none";
            if ((flags & 0x80) !== 0) {
                const seq = bytes.readUInt32LE(24);
                const uptimeDs = bytes.readUInt32LE(28);
                const recBoot = bytes.readUInt16LE(32);
                const rType = bytes[34];
                const rFlags = bytes[35];
                const rOrigin = bytes[36];
                const vCv = bytes.readUInt16LE(38);
                const iMa = bytes.readUInt16LE(40);
                const pW = bytes.readInt16LE(42);
                const tName = typeNames[rType] || `type_${rType}`;
                const oName = rType === 10 ? "meter" : originNames[rOrigin] || `origin_${rOrigin}`;
                const clk = (rFlags & 0x01) ? "clock_ok" : "no_clock";
                lastCritical = `#${seq} boot=${recBoot} ${tName}(${oName}) ${(vCv / 100).toFixed(1)}V ${(iMa / 1000).toFixed(2)}A ${pW}W @+${(uptimeDs / 10).toFixed(1)}s [${clk}]`;
            }
            return {
                incident_boot_epoch: bootEpoch,
                incident_crit_count: critCount,
                incident_trans_count: transCount,
                incident_last_critical: lastCritical,
                incident_status: status.length ? status.join(",") : "ok",
            };
        };
        const keys = [
            "incident_boot_epoch", "incident_crit_count", "incident_trans_count",
            "incident_last_critical", "incident_status",
        ];
        const fromZigbee = [{
            cluster: "genBasic",
            type: ["attributeReport", "readResponse"],
            convert: (model, msg) => {
                if (!(ATTR in (msg.data || {})) || !supported(msg.device)) return;
                return decode(msg.data[ATTR]);
            },
        }];
        const toZigbee = [{
            key: keys,
            convertGet: async (entity, key, meta) => {
                if (supported(meta.device)) await meta.device.getEndpoint(1)?.read("genBasic", [ATTR]);
            },
        }];
        const list = [
            new exposes.Numeric("incident_boot_epoch", ea.STATE_GET).withLabel("Incident boot epoch")
                .withDescription("Monotonic persisted boot counter from the onboard 7-day incident journal.")
                .withCategory("diagnostic"),
            new exposes.Numeric("incident_crit_count", ea.STATE_GET).withLabel("Incident critical events")
                .withDescription("Number of stored critical/electrical events in the reserved critical journal pool (max 60).")
                .withCategory("diagnostic"),
            new exposes.Numeric("incident_trans_count", ea.STATE_GET).withLabel("Incident transition events")
                .withDescription("Number of stored relay transition events in the transition journal pool (max 24).")
                .withCategory("diagnostic"),
            new exposes.Text("incident_last_critical", ea.STATE_GET).withLabel("Last critical incident")
                .withDescription("Most recent critical/electrical event recorded autonomously on the socket (read-only summary).")
                .withCategory("diagnostic"),
            new exposes.Text("incident_status", ea.STATE_GET).withLabel("Incident journal status")
                .withDescription("Journal clock, rollover, coalescing, and storage integrity flags.")
                .withCategory("diagnostic"),
        ];
        const result = {fromZigbee, toZigbee, isModernExtend: true,
            exposes: [(device, options) => supported(device) ? list : []]};
        if (typeof poll === "function") {
            result.onEvent = poll({
                key: "bseed_incident_diagnostics",
                defaultIntervalSeconds: 300,
                poll: async device => {
                    if (supported(device)) await device.getEndpoint(1)?.read("genBasic", [ATTR]);
                },
            }).onEvent;
        }
        return result;
    },
    protectionReset: () => {
        // Electrical Measurement 0xFF36 is the overload alarm; writing 0 clears a
        // trip or lockout. Older PM builds keep the attribute read-only.
        const exposes = require("zigbee-herdsman-converters/lib/exposes");
        const first = {r: 30, cli: 33};
        const supported = device => {
            const match = /^1\.2\.5-bseed(r|cli)(\d+)$/.exec(device?.softwareBuildID || "");
            return Boolean(match) && Number(match[2]) >= first[match[1]];
        };
        const list = [new exposes.Enum("protection_reset", exposes.access.SET, ["reset"])
            .withLabel("Reset overload protection")
            .withDescription("Clears an overload trip or lockout without a power cycle. The relay state stays OFF until you switch it on. In Always on mode the output is powered again immediately.")
            .withCategory("config")];
        return {
            isModernExtend: true,
            toZigbee: [{
                key: ["protection_reset"],
                convertSet: async (entity, key, value, meta) => {
                    if (value !== "reset") throw new Error("protection_reset accepts only: reset");
                    if (!supported(meta.device)) throw new Error("Protection reset is unavailable on this firmware");
                    await meta.device.getEndpoint(1).write("haElectricalMeasurement", {0xff36: {value: 0, type: 0x30}});
                },
            }],
            exposes: [(device, options) => !device || supported(device) ? list : []],
        };
    },
    deviceConfig: (name, endpointName) =>
        withExposeLabel(text({
            name,
            endpointName,
            access: "ALL",
            cluster: "genBasic",
            attribute:  { ID: 0xff00, type: 0x44 }, // long str
            description: "Advanced Romasku hardware pin mapping. This describes which MCU pins are connected to buttons, relays, indicators and other peripherals; it is NOT a normal behavior setting. An incorrect value can make buttons, relays or indicators stop working and may require recovery firmware. Do not edit unless you are porting or repairing a device.",
            zigbeeCommandOptions: {timeout: 30_000},
            validate: (value) => {
                assertString(value);
                
                const validatePin = (pin) => {
                    const validPins = [
                        "A0", "A1", "A2", "A3", "A4", "A5", "A6","A7",
                        "B0", "B1", "B2", "B3", "B4", "B5", "B6","B7",
                        "C0", "C1", "C2", "C3", "C4", "C5", "C6","C7",
                        "D0", "D1", "D2", "D3", "D4", "D5", "D6","D7",
                    ];
                    if (!validPins.includes(pin)) throw new Error(`Pin ${pin} is invalid`);
                }

                if (value.length > 256) throw new Error('Length of config is greater than 256');
                if (!value.endsWith(';')) throw new Error('Should end with ;');
                const parts = value.slice(0, -1).split(';');  // Drop last ;
                if (parts.length < 2) throw new Error("Model and/or manufacturer missing");
                for (const part of parts.slice(2)) {
                    if (part == 'SLP') {
                        continue;   
                    } else if (part[0] == 'D') {
                        if (!/^D\d+$/.test(part)) {
                            throw new Error(`Debounce option ${part} is invalid. Use D<N>, e.g. D100 or D0`);
                        }
                    } else if (part.startsWith('BT')) {
                        validatePin(part.slice(2,4));
                    } else if (part[0] == 'B' || part[0] == 'S') {
                        validatePin(part.slice(1,3));
                        if (!["u", "U", "d", "f"].includes(part[3])) {
                            throw new Error(`Pull up down ${part[3]} is invalid. Valid options are u, U, d, f`);
                        } 
                    } else if (part[0] == 'X') {
                        validatePin(part.slice(1,3));
                        validatePin(part.slice(3,5));
                        if (!["u", "U", "d", "f"].includes(part[5])) {
                            throw new Error(`Pull up down ${part[5]} is invalid. Valid options are u, U, d, f`);
                        }
                    } else if (part[0] == 'C') {
                        validatePin(part.slice(1,3));
                        validatePin(part.slice(3,5));
                    } else if (part[0] == 'L' || part[0] == 'R' || part[0] == 'I') {
                        validatePin(part.slice(1,3));
                    } else if(part[0] == 'M') {
                        ;
                    } else if(part[0] == 'i') {
                        ; // TODO: write validation
                    } else {
                        throw new Error(`Invalid entry ${part}. Should start with one of B, BT, C, D, I, L, M, R, S, SLP, X, i`);
                    }
                }
            },
            entityCategory: "config",
        }), "Advanced hardware configuration"),
    coverSwitchPressAction: (name, endpointName) =>
        enumLookup({
            name,
            endpointName,
            access: "STATE_GET",
            lookup: { 
                released: 0, 
                open: 1, 
                close: 2,
                stop: 3,
                long_open: 4,
                long_close: 5
            },
            cluster: "genMultistateInput",
            attribute: "presentValue",
            description: "Cover switch button press action",
            entityCategory: "diagnostic"
        }),
    coverSwitchType: (name, endpointName) =>
        enumLookup({
            name,
            endpointName,
            lookup: { toggle: 0, momentary: 1 },
            cluster: "manuSpecificTuyaCoverSwitchConfig",
            attribute: "switchType",
            description: "Type of cover switch: toggle (rocker) or momentary (push button)",
            entityCategory: "config",
        }),
    coverSwitchCoverIndex: (name, endpointName, output_cnt) =>
        enumLookup({
            name,
            endpointName,
            lookup: Object.fromEntries([
                ['detached', 0],
                ...Array.from({ length: output_cnt || 2 }, (_, i) => [`cover_${i + 1}`, i + 1])
            ]),
            cluster: "manuSpecificTuyaCoverSwitchConfig",
            attribute: "coverIndex",
            description: "Which cover to control locally (detached = no local control)",
            entityCategory: "config",
        }),
    coverSwitchInvert: (name, endpointName) =>
        binary({
            name,
            endpointName,
            valueOn: ["ON", 1],
            valueOff: ["OFF", 0],
            cluster: "manuSpecificTuyaCoverSwitchConfig",
            attribute: "reversal",
            description: "Inverts UP/DOWN direction for inputs",
            access: "ALL",
            entityCategory: "config",
        }),
    coverSwitchLocalMode: (name, endpointName) =>
        enumLookup({
            name,
            endpointName,
            lookup: { immediate: 0, short_press: 1, long_press: 2, hybrid: 3 },
            cluster: "manuSpecificTuyaCoverSwitchConfig",
            attribute: "localMode",
            description: "When to trigger local cover: immediate (start/stop on press), short_press (trigger on release), long_press (trigger after long press duration), hybrid (trigger on release or continuous movement while held). Only affects momentary switches",
            entityCategory: "config",
        }),
    coverSwitchBindedMode: (name, endpointName) =>
        enumLookup({
            name,
            endpointName,
            lookup: { immediate: 0, short_press: 1, long_press: 2, hybrid: 3 },
            cluster: "manuSpecificTuyaCoverSwitchConfig",
            attribute: "bindedMode",
            description: "When to send commands to bound devices: immediate (start/stop on press), short_press (trigger on release), long_press (trigger after long press duration), hybrid (trigger on release or continuous movement while held). Only affects momentary switches",
            entityCategory: "config",
        }),
    coverSwitchLongPressDuration: (name, endpointName) =>
        numeric({
            name,
            endpointNames: [endpointName],
            cluster: "manuSpecificTuyaCoverSwitchConfig",
            attribute: "longPressDuration",
            description: "Threshold in milliseconds to distinguish short press from long press",
            valueMin: 0,
            valueMax: 5000,
            entityCategory: "config",
        }),
    coverMoving: (name, endpointName) =>
        enumLookup({
            name,
            endpointName,
            access: "STATE_GET",
            lookup: {
                stopped: 0,
                opening: 1,
                closing: 2
            },
            cluster: "closuresWindowCovering",
            attribute: "moving",
            description: "Cover movement status",
            entityCategory: "diagnostic",
        }),
    coverMotorReversal: (name, endpointName) =>
        binary({
            name,
            endpointName,
            valueOn: [true, 1],
            valueOff: [false, 0],
            cluster: "closuresWindowCovering",
            attribute: "motorReversal",
            description: "Reverse motor direction (swap OPEN/CLOSE relays)",
            entityCategory: "config",
        }),
};

const definitions = [
    {
        zigbeeModel: [
            "TS0004-MC",
        ],
        model: "TYWB 4ch-RF",
        vendor: "Tuya-custom",
        description: "MHCOZY TYWB 4ch-RF ZG-005(-RF) \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-MC1",
        ],
        model: "TYWB 4ch-RF",
        vendor: "Tuya-custom",
        description: "MHCOZY TYWB 4ch-RF ZG-005(-RF) \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-MC2",
        ],
        model: "TYWB 4ch-RF",
        vendor: "Tuya-custom",
        description: "MHCOZY TYWB 4ch-RF ZG-005(-RF) \ud83c\udd72 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-MC3",
        ],
        model: "TYWB 4ch-RF",
        vendor: "Tuya-custom",
        description: "MHCOZY TYWB 4ch-RF ZG-005(-RF) \ud83c\udd73 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "Tuya-ZG-001",
        ],
        model: "ZG-001",
        vendor: "Tuya-custom",
        description: "Scimagic ZG-001 1ch-RF \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        fingerprint: [
            { manufacturerName: "nuenzetq", modelID: "TS0002-SC" },
        ],
        model: "ZG-2002-RF",
        vendor: "Tuya-custom",
        description: "Scimagic ZG-2002-RF \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        fingerprint: [
            { manufacturerName: "nuenzetq1", modelID: "TS0002-SC" },
        ],
        model: "ZG-2002-RF",
        vendor: "Tuya-custom",
        description: "Scimagic ZG-2002-RF \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "DEV-ZTU2",
        ],
        model: "Zigbee_SoC_Board_V2_(ZTU)",
        vendor: "Tuya-custom",
        description: "ZTU dev board 2 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-TD",
        ],
        model: "TS011F_din_smart_relay",
        vendor: "Tuya-custom",
        description: "Tuya DIN circuit breaker PM \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "WHD02-Aubess",
            "WHD02-Aubess-ED",
        ],
        model: "WHD02",
        vendor: "Tuya-custom",
        description: "Aubess WHD02 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-AUB",
        ],
        model: "TMZ02",
        vendor: "Tuya-custom",
        description: "Aubess TMZ02 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-AUB",
        ],
        model: "TS0003_switch_module_2",
        vendor: "Tuya-custom",
        description: "Aubess 3-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-custom",
        ],
        model: "TS0004_switch_module",
        vendor: "Tuya-custom",
        description: "Aubess 4-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-AVB",
            "TS0001-Avatto-custom",
            "TS0001-AV-CUS",
        ],
        model: "ZWSM16-1-Zigbee",
        vendor: "Tuya-custom",
        description: "AVATTO ZWSM16-1 \ud83c\udd70\ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            avattoRelayOnOff({"relay": 2}),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-AVB",
            "TS0002-Avatto-custom",
            "TS0002-AV-CUS",
        ],
        model: "ZWSM16-2-Zigbee",
        vendor: "Tuya-custom",
        description: "AVATTO ZWSM16-2 \ud83c\udd70\ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            avattoRelayOnOff({"relay_left": 3, "relay_right": 4}),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-AVB",
            "TS0003-Avatto-custom",
            "TS0003-AV-CUS",
        ],
        model: "ZWSM16-3-Zigbee",
        vendor: "Tuya-custom",
        description: "AVATTO ZWSM16-3 \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-AVB",
            "TS0004-Avatto-custom",
            "TS0004-AV-CUS",
        ],
        model: "ZWSM16-4-Zigbee",
        vendor: "Tuya-custom",
        description: "AVATTO ZWSM16-4 \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-AVB2",
        ],
        model: "ZWSM16-3-Zigbee",
        vendor: "Tuya-custom",
        description: "AVATTO ZWSM16-3 \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-AVB2",
        ],
        model: "ZWSM16-4-Zigbee",
        vendor: "Tuya-custom",
        description: "AVATTO ZWSM16-4 \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-AV-DRY",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "AVATTO 1-gang dry-contact \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0011-avatto",
            "TS0011-avatto-ED",
        ],
        model: "LZWSM16-1",
        vendor: "Tuya-custom",
        description: "AVATTO LZWSM16-1 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0012-avatto",
            "TS0012-avatto-ED",
        ],
        model: "LZWSM16-2",
        vendor: "Tuya-custom",
        description: "AVATTO LZWSM16-2 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0012-AVB1",
        ],
        model: "LZWSM16-2",
        vendor: "Tuya-custom",
        description: "AVATTO LZWSM16-2 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0013-AVB",
        ],
        model: "LZWSM16-3",
        vendor: "Tuya-custom",
        description: "AVATTO LZWSM16-3 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "EKAC-T3092Z-CUSTOM",
        ],
        model: "EKAC-T3092Z",
        vendor: "Tuya-custom",
        description: "EKAZA EKAC-T3092Z \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0012-EKF",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "EKF ssh-2g-zb-nn \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-GS",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "GoSmart IP-2101SZ EMOS H5101 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-GS",
        ],
        model: "TS0002",
        vendor: "Tuya-custom",
        description: "GoSmart IP-2102SZ EMOS H5102 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-NS",
        ],
        model: "L13Z",
        vendor: "Tuya-custom",
        description: "Farylink FS-02HZ (Nous L13Z clone) \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-FL",
            "TS0002-FL",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "Farylink FS-02Z-L \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-GRA",
            "TS0003-GR",
        ],
        model: "TS0003_switch_module_2",
        vendor: "Tuya-custom",
        description: "Girier \ud83c\udd70 3-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-GRA",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "Girier \ud83c\udd71 1-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0012-C",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "Girier \ud83c\udd71 2-gang L-only \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-GD",
        ],
        model: "TS0001_switch_module",
        vendor: "Tuya-custom",
        description: "Girier 1-gang dry-contact \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-GIR",
        ],
        model: "JR-ZDS01",
        vendor: "Tuya-custom",
        description: "Girier JR-ZDS01 \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        fingerprint: [
            { manufacturerName: "zmy4lslw", modelID: "TS0002-custom" },
        ],
        zigbeeModel: [
            "TS0002-GIR",
        ],
        model: "TS0002_basic",
        vendor: "Tuya-custom",
        description: "Girier 2-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS130F-GIR",
        ],
        model: "TS130F_GIRIER",
        vendor: "Tuya-custom",
        description: "Girier 1-gang curtains \u2014 Romasku custom firmware",
        extend: [
            deviceAddCustomCluster("manuSpecificTuyaCoverSwitchConfig", {
                ID: 0xFC01,
                manufacturerCode: 0x125D,
                attributes: {
                    switchType: {ID: 0x0000, type: Zcl.DataType.ENUM8, write: true},
                    coverIndex: {ID: 0x0001, type: Zcl.DataType.UINT8, write: true},
                    reversal: {ID: 0x0002, type: Zcl.DataType.BOOLEAN, write: true},
                    localMode: {ID: 0x0003, type: Zcl.DataType.ENUM8, write: true},
                    bindedMode: {ID: 0x0004, type: Zcl.DataType.ENUM8, write: true},
                    longPressDuration: {ID: 0x0005, type: Zcl.DataType.UINT16, write: true},
                },
                commands: {},
                commandsResponse: {},
            }),
            deviceAddCustomCluster("closuresWindowCovering", {
                ID: 0x0102,
                attributes: {
                    moving: {ID: 0xff00, type: Zcl.DataType.ENUM8},
                    motorReversal: {ID: 0xff01, type: Zcl.DataType.BOOLEAN, write: true},
                },
            }),
            deviceEndpoints({ endpoints: {"cover_switch": 1, "cover": 2, } }),
            romasku.deviceConfig("device_config", "cover_switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "cover_switch"),
            romasku.networkIndicator("network_led", "cover_switch"),
            windowCovering({ 
                controls: ["lift"],
                coverInverted: true,
                configureReporting: false,
                endpointNames: ["cover"]
            }),
            romasku.coverMoving("cover_moving", "cover"),
            romasku.coverMotorReversal("cover_motor_reversal", "cover"),
            romasku.coverSwitchPressAction("cover_switch_press_action", "cover_switch"),
            romasku.coverSwitchType("cover_switch_type", "cover_switch"),
            romasku.coverSwitchInvert("cover_switch_invert", "cover_switch"),
            romasku.coverSwitchCoverIndex("cover_switch_cover_index", "cover_switch", 1),
            romasku.coverSwitchLocalMode("cover_switch_local_mode", "cover_switch"),
            romasku.coverSwitchBindedMode("cover_switch_binded_mode", "cover_switch"),
            romasku.coverSwitchLongPressDuration("cover_switch_long_press_duration", "cover_switch"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {


            const coverSwitch1 = device.getEndpoint(1);
            await reporting.bind(coverSwitch1, coordinatorEndpoint, ["genMultistateInput"]);
            await coverSwitch1.configureReporting("genMultistateInput", [
                {
                    attribute: "presentValue",
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);

            const cover1 = device.getEndpoint(2);
            await reporting.bind(cover1, coordinatorEndpoint, ["closuresWindowCovering"]);
            await cover1.configureReporting("closuresWindowCovering", [
                {
                    attribute: "moving",
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS130F-GIR-DUAL",
        ],
        model: "TS130F_GIRIER_DUAL",
        vendor: "Tuya-custom",
        description: "Girier 2-gang curtains \u2014 Romasku custom firmware",
        extend: [
            deviceAddCustomCluster("manuSpecificTuyaCoverSwitchConfig", {
                ID: 0xFC01,
                manufacturerCode: 0x125D,
                attributes: {
                    switchType: {ID: 0x0000, type: Zcl.DataType.ENUM8, write: true},
                    coverIndex: {ID: 0x0001, type: Zcl.DataType.UINT8, write: true},
                    reversal: {ID: 0x0002, type: Zcl.DataType.BOOLEAN, write: true},
                    localMode: {ID: 0x0003, type: Zcl.DataType.ENUM8, write: true},
                    bindedMode: {ID: 0x0004, type: Zcl.DataType.ENUM8, write: true},
                    longPressDuration: {ID: 0x0005, type: Zcl.DataType.UINT16, write: true},
                },
                commands: {},
                commandsResponse: {},
            }),
            deviceAddCustomCluster("closuresWindowCovering", {
                ID: 0x0102,
                attributes: {
                    moving: {ID: 0xff00, type: Zcl.DataType.ENUM8},
                    motorReversal: {ID: 0xff01, type: Zcl.DataType.BOOLEAN, write: true},
                },
            }),
            deviceEndpoints({ endpoints: {"cover_switch_left": 1, "cover_switch_right": 2, "cover_left": 3, "cover_right": 4, } }),
            romasku.deviceConfig("device_config", "cover_switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "cover_switch_left"),
            romasku.networkIndicator("network_led", "cover_switch_left"),
            windowCovering({ 
                controls: ["lift"],
                coverInverted: true,
                configureReporting: false,
                endpointNames: ["cover_left"]
            }),
            romasku.coverMoving("cover_left_moving", "cover_left"),
            romasku.coverMotorReversal("cover_left_motor_reversal", "cover_left"),
            windowCovering({ 
                controls: ["lift"],
                coverInverted: true,
                configureReporting: false,
                endpointNames: ["cover_right"]
            }),
            romasku.coverMoving("cover_right_moving", "cover_right"),
            romasku.coverMotorReversal("cover_right_motor_reversal", "cover_right"),
            romasku.coverSwitchPressAction("cover_switch_left_press_action", "cover_switch_left"),
            romasku.coverSwitchType("cover_switch_left_type", "cover_switch_left"),
            romasku.coverSwitchInvert("cover_switch_left_invert", "cover_switch_left"),
            romasku.coverSwitchCoverIndex("cover_switch_left_cover_index", "cover_switch_left", 2),
            romasku.coverSwitchLocalMode("cover_switch_left_local_mode", "cover_switch_left"),
            romasku.coverSwitchBindedMode("cover_switch_left_binded_mode", "cover_switch_left"),
            romasku.coverSwitchLongPressDuration("cover_switch_left_long_press_duration", "cover_switch_left"),
            romasku.coverSwitchPressAction("cover_switch_right_press_action", "cover_switch_right"),
            romasku.coverSwitchType("cover_switch_right_type", "cover_switch_right"),
            romasku.coverSwitchInvert("cover_switch_right_invert", "cover_switch_right"),
            romasku.coverSwitchCoverIndex("cover_switch_right_cover_index", "cover_switch_right", 2),
            romasku.coverSwitchLocalMode("cover_switch_right_local_mode", "cover_switch_right"),
            romasku.coverSwitchBindedMode("cover_switch_right_binded_mode", "cover_switch_right"),
            romasku.coverSwitchLongPressDuration("cover_switch_right_long_press_duration", "cover_switch_right"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {


            const coverSwitch1 = device.getEndpoint(1);
            await reporting.bind(coverSwitch1, coordinatorEndpoint, ["genMultistateInput"]);
            await coverSwitch1.configureReporting("genMultistateInput", [
                {
                    attribute: "presentValue",
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const coverSwitch2 = device.getEndpoint(2);
            await reporting.bind(coverSwitch2, coordinatorEndpoint, ["genMultistateInput"]);
            await coverSwitch2.configureReporting("genMultistateInput", [
                {
                    attribute: "presentValue",
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);

            const cover1 = device.getEndpoint(3);
            await reporting.bind(cover1, coordinatorEndpoint, ["closuresWindowCovering"]);
            await cover1.configureReporting("closuresWindowCovering", [
                {
                    attribute: "moving",
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const cover2 = device.getEndpoint(4);
            await reporting.bind(cover2, coordinatorEndpoint, ["closuresWindowCovering"]);
            await cover2.configureReporting("closuresWindowCovering", [
                {
                    attribute: "moving",
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-GIR-1",
        ],
        model: "JR-ZDS01",
        vendor: "Tuya-custom",
        description: "Girier JR-ZDS01 \ud83c\udd72 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-HOBM",
        ],
        model: "ZG-301Z",
        vendor: "Tuya-custom",
        description: "HOBEIAN ZG-301Z mini \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-HOB1",
        ],
        model: "WHD02",
        vendor: "Tuya-custom",
        description: "HOBEIAN ZG-301Z V1.3 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-HOB",
        ],
        model: "ZG-301Z",
        vendor: "Tuya-custom",
        description: "HOBEIAN ZG-301Z V2.0 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0011-HOMMYN",
        ],
        model: "TS0011",
        vendor: "Tuya-custom",
        description: "HOMMYN RLZBNN01 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "Hommyn-RLZBN02",
        ],
        model: "TS0002_limited",
        vendor: "Tuya-custom",
        description: "Hommyn RLZBN02 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "Hommyn-2",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "Hommyn 2-gang L-only relay module \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-IHS",
        ],
        model: "_TZ3000_pgq7ormg",
        vendor: "Tuya-custom",
        description: "iHseno 1-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-IHS",
            "TS0003-3CH-cus",
        ],
        model: "_TZ3000_mhhxxjrs",
        vendor: "Tuya-custom",
        description: "iHseno 3-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-IHS",
        ],
        model: "_TZ3000_knoj8lpk",
        vendor: "Tuya-custom",
        description: "iHseno 4-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-IHA",
        ],
        model: "WHD02",
        vendor: "Tuya-custom",
        description: "iHseno 1-gang \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "iHSW02-MiniSmartSw",
        ],
        model: "WHD02",
        vendor: "Tuya-custom",
        description: "iHseno 1-gang \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-PWR",
        ],
        model: "TS0001_power",
        vendor: "Tuya-custom",
        description: "LVGESS 1-gang PM \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-MSB",
        ],
        model: "ZM-104B-M",
        vendor: "Tuya-custom",
        description: "Moes ZM-104B-M \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-custom",
        ],
        model: "MS-104CZ",
        vendor: "Tuya-custom",
        description: "Moes MS-104CZ \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0011-MS",
        ],
        model: "TS0011",
        vendor: "Tuya-custom",
        description: "Moes ZM-104-L-MS Moes MS-104ZL \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-MS",
        ],
        model: "ZM4LT2",
        vendor: "Tuya-custom",
        description: "Moes ZM4LT2 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-MS",
        ],
        model: "ZM4LT3",
        vendor: "Tuya-custom",
        description: "Moes ZM4LT3 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-MS",
        ],
        model: "ZM4LT4",
        vendor: "Tuya-custom",
        description: "Moes ZM4LT4 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-nous",
        ],
        model: "B1Z",
        vendor: "Tuya-custom",
        description: "Nous B1Z \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "MS105-ZB-CUSTOM",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "NovaDigital MS105-ZB \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "ZBMINIL2-custom",
        ],
        model: "ZBMINIL2",
        vendor: "Tuya-custom",
        description: "SONOFF ZBMINIL2 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-TLED",
        ],
        model: "WHD02",
        vendor: "Tuya-custom",
        description: "T-LED 1-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-N1J44RTH",
        ],
        model: "TS0002",
        vendor: "Tuya-custom",
        description: "Tuya 2-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-UWHJGNGJ",
        ],
        model: "TS0003",
        vendor: "Tuya-custom",
        description: "Tuya 3-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-C",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "Tuya common 1-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-SB",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "Tuya common 1-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-C",
            "TS0002-SB",
        ],
        model: "TS0002_basic_2",
        vendor: "Tuya-custom",
        description: "Tuya common 2-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-SB",
        ],
        model: "SB04-Zigbee",
        vendor: "Tuya-custom",
        description: "Tuya common 4-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-SB",
        ],
        model: "SB03-Zigbee",
        vendor: "Tuya-custom",
        description: "Tuya common 3-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "WHD02-custom",
        ],
        model: "WHD02",
        vendor: "Tuya-custom",
        description: "Tuya default 1-gang \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-CC",
        ],
        model: "WHD02",
        vendor: "Tuya-custom",
        description: "Tuya default 1-gang \ud83c\udd72 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0011-custom",
        ],
        model: "TS0011_switch_module",
        vendor: "Tuya-custom",
        description: "Tuya/Girier 1-gang L-only \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0011-CUS-2",
        ],
        model: "TS0011_switch_module",
        vendor: "Tuya-custom",
        description: "Tuya/Girier 1-gang L-only \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0012-custom",
            "TS0042-CUSTOM",
            "TS0012-custom-end-device",
        ],
        model: "TS0012_switch_module",
        vendor: "Tuya-custom",
        description: "Tuya/Girier 2-gang L-only \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "ZB08-custom",
            "ZB08-custom-ED",
        ],
        model: "ZB08",
        vendor: "Tuya-custom",
        description: "Tuya/Girier 3-gang L-only \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-QS-custom",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "Tuya QS-Zigbee-S05-LN \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0011-S05",
        ],
        model: "TS0011_switch_module",
        vendor: "Tuya-custom",
        description: "Tuya QS-Zigbee-S05-L Leomoca 1-gang L-only \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-QS",
        ],
        model: "TS0002_limited",
        vendor: "Tuya-custom",
        description: "Tuya QS-Zigbee-S04-2C \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-Avv",
        ],
        model: "TS0003",
        vendor: "Tuya-custom",
        description: "QS-Zigbee-S10-3C \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "NovatoZRM01",
        ],
        model: "QS-Zigbee-SEC01-U",
        vendor: "Tuya-custom",
        description: "NOVATO ZRM01 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "NovatoZRM02",
        ],
        model: "QS-Zigbee-SEC02-U",
        vendor: "Tuya-custom",
        description: "NOVATO ZRM02 Tuya QS-Zigbee-S10-2C \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "NovatoZNR01",
        ],
        model: "TS0011",
        vendor: "Tuya-custom",
        description: "NOVATO ZNR01 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0012-QS",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "Tuya QS-Zigbee-S04-2C-ML-C \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS130F-NOV",
        ],
        model: "TS130F",
        vendor: "Tuya-custom",
        description: "Tuya QS-Zigbee-S10-C04 curtains \u2014 Romasku custom firmware",
        extend: [
            deviceAddCustomCluster("manuSpecificTuyaCoverSwitchConfig", {
                ID: 0xFC01,
                manufacturerCode: 0x125D,
                attributes: {
                    switchType: {ID: 0x0000, type: Zcl.DataType.ENUM8, write: true},
                    coverIndex: {ID: 0x0001, type: Zcl.DataType.UINT8, write: true},
                    reversal: {ID: 0x0002, type: Zcl.DataType.BOOLEAN, write: true},
                    localMode: {ID: 0x0003, type: Zcl.DataType.ENUM8, write: true},
                    bindedMode: {ID: 0x0004, type: Zcl.DataType.ENUM8, write: true},
                    longPressDuration: {ID: 0x0005, type: Zcl.DataType.UINT16, write: true},
                },
                commands: {},
                commandsResponse: {},
            }),
            deviceAddCustomCluster("closuresWindowCovering", {
                ID: 0x0102,
                attributes: {
                    moving: {ID: 0xff00, type: Zcl.DataType.ENUM8},
                    motorReversal: {ID: 0xff01, type: Zcl.DataType.BOOLEAN, write: true},
                },
            }),
            deviceEndpoints({ endpoints: {"cover_switch": 1, "cover": 2, } }),
            romasku.deviceConfig("device_config", "cover_switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "cover_switch"),
            romasku.networkIndicator("network_led", "cover_switch"),
            windowCovering({ 
                controls: ["lift"],
                coverInverted: true,
                configureReporting: false,
                endpointNames: ["cover"]
            }),
            romasku.coverMoving("cover_moving", "cover"),
            romasku.coverMotorReversal("cover_motor_reversal", "cover"),
            romasku.coverSwitchPressAction("cover_switch_press_action", "cover_switch"),
            romasku.coverSwitchType("cover_switch_type", "cover_switch"),
            romasku.coverSwitchInvert("cover_switch_invert", "cover_switch"),
            romasku.coverSwitchCoverIndex("cover_switch_cover_index", "cover_switch", 1),
            romasku.coverSwitchLocalMode("cover_switch_local_mode", "cover_switch"),
            romasku.coverSwitchBindedMode("cover_switch_binded_mode", "cover_switch"),
            romasku.coverSwitchLongPressDuration("cover_switch_long_press_duration", "cover_switch"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {


            const coverSwitch1 = device.getEndpoint(1);
            await reporting.bind(coverSwitch1, coordinatorEndpoint, ["genMultistateInput"]);
            await coverSwitch1.configureReporting("genMultistateInput", [
                {
                    attribute: "presentValue",
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);

            const cover1 = device.getEndpoint(2);
            await reporting.bind(cover1, coordinatorEndpoint, ["closuresWindowCovering"]);
            await cover1.configureReporting("closuresWindowCovering", [
                {
                    attribute: "moving",
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-C",
        ],
        model: "TS0003",
        vendor: "Tuya-custom",
        description: "Tuya/OXT 3-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-custom",
        ],
        model: "TS0001_switch_module",
        vendor: "Tuya-custom",
        description: "Tuya/OXT 1-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-OXT-CUS",
        ],
        model: "TS0002_basic",
        vendor: "Tuya-custom",
        description: "Tuya/OXT 2-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        fingerprint: [
            { manufacturerName: "01gpyda5", modelID: "TS0002-custom" },
        ],
        model: "TS0002_basic",
        vendor: "Tuya-custom",
        description: "Tuya 2-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-TUYA",
        ],
        model: "WHD02",
        vendor: "Tuya-custom",
        description: "Tuya 1-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-TS",
        ],
        model: "WHD02",
        vendor: "Tuya-custom",
        description: "Tuya ZS2S 1-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-ZTU",
        ],
        model: "TS0001_switch_module",
        vendor: "Tuya-custom",
        description: "Tuya ZTU 1-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-Avv",
        ],
        model: "TS0004_switch_module",
        vendor: "Tuya-custom",
        description: "Tuya 4-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-NS1",
        ],
        model: "L13Z",
        vendor: "Tuya-custom",
        description: "UNSH FS-02HW (Nous L13Z clone) \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-ZB",
        ],
        model: "TS0002",
        vendor: "Tuya-custom",
        description: "Zbeacon 2-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-BD-PM",
            "TS011F-BORUIDAPLS-PM",
        ],
        model: "TS011F_plug_1_2",
        vendor: "Tuya-custom",
        description: "BSEED/Boruidapls PM Outlet \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-BS-PM",
        ],
        model: "TS011F_plug_1_2",
        vendor: "Tuya-custom",
        description: "BSEED PM outlet \ud83c\udd70 \u2014 Analienx BSEED firmware (based on Romasku)",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, }, multiEndpointSkip: ["power", "current", "voltage", "energy"] }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.ledBrightness("led_brightness", "switch"),
            romasku.linkDiagnostics(),
            romasku.incidentDiagnostics(),
            romasku.protectionReset(),
            romasku.networkIndicator("network_led", "switch"),
            bseedSocketRelayOnOff(),
            bseedRelaySchedule(),
            // BSEED PM fallback: bounded freshness, not a substitute for change reports.
            bseedPmElectricityMeter(),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-BS-PM-1",
        ],
        model: "TS011F_plug_1_2",
        vendor: "Tuya-custom",
        description: "BSEED PM outlet \ud83c\udd71 \u2014 Analienx BSEED firmware (based on Romasku)",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-BS-PM-2",
        ],
        model: "TS011F_plug_1_2",
        vendor: "Tuya-custom",
        description: "BSEED PM outlet \ud83c\udd72 \u2014 Analienx BSEED firmware (based on Romasku)",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-BS",
        ],
        model: "_TZ3000_o1jzcxou",
        vendor: "Tuya-custom",
        description: "BSEED outlet \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.ledBrightness("led_brightness", "switch"),
            romasku.linkDiagnostics(),
            romasku.networkIndicator("network_led", "switch"),
            bseedSocketRelayOnOff(),
            bseedRelaySchedule(),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-MG",
        ],
        model: "MG-GPO01",
        vendor: "Tuya-custom",
        description: "MakeGood MG-GPO01 double socket \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-MOES",
        ],
        model: "ZK-EU",
        vendor: "Tuya-custom",
        description: "Moes PM wall socket \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-TPM",
        ],
        model: "TS011F_plug_1",
        vendor: "Tuya-custom",
        description: "Tuya PM wall socket \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-AB-PM",
        ],
        model: "TS011F_plug_1",
        vendor: "Tuya-custom",
        description: "Aubess PM plug \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-LK",
        ],
        model: "TS011F_plug_1",
        vendor: "Tuya-custom",
        description: "Lellki plug \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS011F-LIDL-PM",
        ],
        model: "HG08673",
        vendor: "Tuya-custom",
        description: "LIDL PM plug HG08673 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0044-HOB",
        ],
        model: "ZG-101ZS",
        vendor: "Tuya-custom",
        description: "HOBEIAN ZG-101ZS \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-HB",
        ],
        model: "ZG-101ZL",
        vendor: "Tuya-custom",
        description: "HOBEIAN ZG-101ZL button \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch": 1, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0041-IH",
        ],
        model: "IH-K663",
        vendor: "Tuya-custom",
        description: "iHseno IH-K663 button \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch": 1, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0044-CUS",
        ],
        model: "_TZ3000_mh9px7cq",
        vendor: "Tuya-custom",
        description: "iHseno 4-button remote \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0046-IH",
        ],
        model: "TS0046",
        vendor: "Tuya-custom",
        description: "iHseno 6-button remote \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS004F-LIDL",
        ],
        model: "HG08164",
        vendor: "Tuya-custom",
        description: "LIDL button \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch": 1, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0041-MA",
        ],
        model: "ZT-B-EU1",
        vendor: "Tuya-custom",
        description: "Moes 1-gang scene switch (multiple variants) \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch": 1, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0042-MA",
        ],
        model: "ZT-B-EU2",
        vendor: "Tuya-custom",
        description: "Moes 2-gang scene switch (multiple variants) \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0043-MA",
        ],
        model: "ZT-B-EU3",
        vendor: "Tuya-custom",
        description: "Moes 3-gang scene switch (multiple variants) \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0044-MA",
        ],
        model: "ZT-SR-EU4",
        vendor: "Tuya-custom",
        description: "Moes 4-gang scene switch (multiple variants) \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0044-MOES",
        ],
        model: "TS0044",
        vendor: "Tuya-custom",
        description: "Moes 4-gang scene switch \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0041-TB",
        ],
        model: "SH-SC07",
        vendor: "Tuya-custom",
        description: "Tuya button \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch": 1, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0041-TB2",
        ],
        model: "TS0041",
        vendor: "Tuya-custom",
        description: "Tuya button \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch": 1, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0041-MOES",
        ],
        model: "TS0041",
        vendor: "Tuya-custom",
        description: "Tuya/Moes 1-gang scene switch \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch": 1, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0042-MOES",
        ],
        model: "TS0042",
        vendor: "Tuya-custom",
        description: "Tuya/Moes 2-gang scene switch \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0043-MOES",
        ],
        model: "TS0043",
        vendor: "Tuya-custom",
        description: "Tuya/Moes 3-gang scene switch \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0043-MB",
        ],
        model: "TS0043",
        vendor: "Tuya-custom",
        description: "Tuya/Moes 3-gang scene switch \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0044-TUYA",
        ],
        model: "TS0044",
        vendor: "Tuya-custom",
        description: "Tuya/Moes 4-button wireless switch \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TLSR82xx-2G",
        ],
        model: "TLSR82xx_2btn_remote",
        vendor: "Tuya-custom",
        description: "Tuya 2-button remote \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS004F-Loginovo",
        ],
        model: "ZG-101ZL",
        vendor: "Tuya-custom",
        description: "Tuya button wireless switch \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch": 1, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS004F-TUYA",
        ],
        model: "TS004F",
        vendor: "Tuya-custom",
        description: "Tuya 4-button wireless switch \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            romasku.batteryPercentage(),
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            // Battery reporting
            const batteryEndpoint = device.getEndpoint(1);
            await reporting.bind(batteryEndpoint, coordinatorEndpoint, ["genPowerCfg"]);
            await batteryEndpoint.configureReporting("genPowerCfg", [
                {
                    attribute: {ID: 0x0021, type: 0x20}, // BatteryPercentageRemaining
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.HOUR,
                    reportableChange: 2, // 1% (2 in ZCL 0-200 format)
                },
            ]);
            await batteryEndpoint.read("genPowerCfg", [0x0021, 0x0020]);



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-AVT",
        ],
        model: "RoomsAI_37022454",
        vendor: "Tuya-custom",
        description: "AVATTO ZTS02RD-US-W1 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-AVT",
        ],
        model: "37022463-2",
        vendor: "Tuya-custom",
        description: "AVATTO ZTS02RD-US-W2 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-AVT",
            "Avatto-3-touch",
        ],
        model: "370224742",
        vendor: "Tuya-custom",
        description: "AVATTO ZTS02RD-US-W3 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-AVT",
        ],
        model: "TS0004",
        vendor: "Tuya-custom",
        description: "AVATTO ZTS02RD-US-W4 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-BSDB",
            "TS0001-BS-T",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "BSEED dim-backlight 1-gang touch switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-BSDB",
            "TS0002-BS-1",
        ],
        model: "TS0002",
        vendor: "Tuya-custom",
        description: "BSEED dim-backlight 2-gang touch switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-BSDB",
            "TS0003-BSEED",
        ],
        model: "TS0003",
        vendor: "Tuya-custom",
        description: "BSEED dim-backlight 3-gang touch switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "BSLR1",
        ],
        model: "TS0011",
        vendor: "Tuya-custom",
        description: "BSEED latching-relays 1-gang touch switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "BSLR2",
            "Bseed-2-gang-2",
            "Bseed-2-gang-2-ED",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "BSEED latching-relays 2-gang touch switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "BSLR3",
            "TS0013-2-BS",
        ],
        model: "TS0013",
        vendor: "Tuya-custom",
        description: "BSEED latching-relays 3-gang touch switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-BSMN",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "BSEED Melody 1-gang touch switch L+N \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-BSMN",
        ],
        model: "TS0002",
        vendor: "Tuya-custom",
        description: "BSEED Melody 2-gang touch switch L+N \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-BSMN",
            "TS0003-BS",
        ],
        model: "TS0003",
        vendor: "Tuya-custom",
        description: "BSEED Melody 3-gang touch switch L+N \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-BSMN",
            "TS0004-BS",
        ],
        model: "TS0004",
        vendor: "Tuya-custom",
        description: "BSEED Melody 4-gang touch switch L+N \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-CUS-T",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "BSEED 1-gang touch switch \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-BS12",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "BSEED 1-gang touch switch \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-CUS-T",
        ],
        model: "TS0002",
        vendor: "Tuya-custom",
        description: "BSEED 2-gang touch switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-BS22",
        ],
        model: "TS0002",
        vendor: "Tuya-custom",
        description: "BSEED 2-gang touch switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0011-BS-T",
        ],
        model: "TS0011",
        vendor: "Tuya-custom",
        description: "BSEED 1-gang touch switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "Bseed-2-gang",
            "Bseed-2-gang-ED",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "BSEED 2-gang touch switch \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "Bseed-2-gang-3",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "BSEED 2-gang touch switch \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0013-BS",
        ],
        model: "TS0013",
        vendor: "Tuya-custom",
        description: "BSEED 3-gang touch switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0726-1-BS",
        ],
        model: "EC-GL86ZPCS11",
        vendor: "Tuya-custom",
        description: "BSEED Echo Click / Scale 1-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0726-2-BS",
        ],
        model: "EC-GL86ZPCS21",
        vendor: "Tuya-custom",
        description: "BSEED Echo Click / Scale 2-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        fingerprint: [
            { manufacturerName: "iedhxgyi", modelID: "TS0726-3-BS" },
        ],
        model: "EC-GL86ZPCS31",
        vendor: "Tuya-custom",
        description: "BSEED Echo Click / Scale 3-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"], configureReporting: false }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.bseedTs0726IndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.bseedTs0726IndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.bseedTs0726IndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
        },
        ota: true,
    },
    {
        zigbeeModel: [
            "BS4",
            "TS0726-4-BS",
        ],
        model: "EC-GL86ZPCS41",
        vendor: "Tuya-custom",
        description: "BSEED Echo Click / Scale 4-gang \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayIndicatorMode("relay_0_indicator_mode", "relay_0"),
            romasku.relayIndicator("relay_0_indicator", "relay_0"),
            romasku.relayIndicatorMode("relay_1_indicator_mode", "relay_1"),
            romasku.relayIndicator("relay_1_indicator", "relay_1"),
            romasku.relayIndicatorMode("relay_2_indicator_mode", "relay_2"),
            romasku.relayIndicator("relay_2_indicator", "relay_2"),
            romasku.relayIndicatorMode("relay_3_indicator_mode", "relay_3"),
            romasku.relayIndicator("relay_3_indicator", "relay_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint7.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint8.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0726-1-BSL",
        ],
        model: "EC-SL-FK86ZPCS11",
        vendor: "Tuya-custom",
        description: "BSEED Echo Click 1-gang L-only \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0726-2-BSL",
        ],
        model: "EC-SL-FK86ZPCS21",
        vendor: "Tuya-custom",
        description: "BSEED Echo Click 2-gang L-only \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        fingerprint: [
            { manufacturerName: "r2fgo9ks", modelID: "TS0726-3-BS" },
        ],
        model: "EC-SL-FK86ZPCS31",
        vendor: "Tuya-custom",
        description: "BSEED Echo Click 3-gang L-only \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "Girier-4-gang",
        ],
        model: "TS0014",
        vendor: "Tuya-custom",
        description: "Girier 4-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayIndicatorMode("relay_0_indicator_mode", "relay_0"),
            romasku.relayIndicator("relay_0_indicator", "relay_0"),
            romasku.relayIndicatorMode("relay_1_indicator_mode", "relay_1"),
            romasku.relayIndicator("relay_1_indicator", "relay_1"),
            romasku.relayIndicatorMode("relay_2_indicator_mode", "relay_2"),
            romasku.relayIndicator("relay_2_indicator", "relay_2"),
            romasku.relayIndicatorMode("relay_3_indicator_mode", "relay_3"),
            romasku.relayIndicator("relay_3_indicator", "relay_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint7.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint8.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-HBS",
        ],
        model: "TS0601_switch_1_gang",
        vendor: "Tuya-custom",
        description: "HOBEIAN ZG-302Z1 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-HMT",
        ],
        model: "Homeetec_37022454",
        vendor: "Tuya-custom",
        description: "homeetec 1-gang touch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-HMT",
        ],
        model: "37022463-1",
        vendor: "Tuya-custom",
        description: "homeetec 2-gang touch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-HMT",
        ],
        model: "37022474_1",
        vendor: "Tuya-custom",
        description: "homeetec 3-gang touch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-IHS-T",
        ],
        model: "_TZ3000_qq9ahj6z",
        vendor: "Tuya-custom",
        description: "iHseno 1-gang switches (button/touch) UNSH 1-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-IHS-T",
        ],
        model: "_TZ3000_zxrfobzw",
        vendor: "Tuya-custom",
        description: "iHseno 2-gang switches (buttons/touch) UNSH 2-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-IHS-T",
        ],
        model: "TW-03",
        vendor: "Tuya-custom",
        description: "iHseno 3-gang switches (buttons/touch) UNSH 3-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "LerLink-2-gang",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "LerLink 2-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "LerLink-3-gang",
        ],
        model: "TS0013",
        vendor: "Tuya-custom",
        description: "LerLink 3-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "LerLink-4-gang",
        ],
        model: "TS0014",
        vendor: "Tuya-custom",
        description: "LerLink 4-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayIndicatorMode("relay_0_indicator_mode", "relay_0"),
            romasku.relayIndicator("relay_0_indicator", "relay_0"),
            romasku.relayIndicatorMode("relay_1_indicator_mode", "relay_1"),
            romasku.relayIndicator("relay_1_indicator", "relay_1"),
            romasku.relayIndicatorMode("relay_2_indicator_mode", "relay_2"),
            romasku.relayIndicator("relay_2_indicator", "relay_2"),
            romasku.relayIndicatorMode("relay_3_indicator_mode", "relay_3"),
            romasku.relayIndicator("relay_3_indicator", "relay_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint7.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint8.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS130F-LT",
        ],
        model: "TS130F",
        vendor: "Tuya-custom",
        description: "LoraTap 1-gang curtains switch \u2014 Romasku custom firmware",
        extend: [
            deviceAddCustomCluster("manuSpecificTuyaCoverSwitchConfig", {
                ID: 0xFC01,
                manufacturerCode: 0x125D,
                attributes: {
                    switchType: {ID: 0x0000, type: Zcl.DataType.ENUM8, write: true},
                    coverIndex: {ID: 0x0001, type: Zcl.DataType.UINT8, write: true},
                    reversal: {ID: 0x0002, type: Zcl.DataType.BOOLEAN, write: true},
                    localMode: {ID: 0x0003, type: Zcl.DataType.ENUM8, write: true},
                    bindedMode: {ID: 0x0004, type: Zcl.DataType.ENUM8, write: true},
                    longPressDuration: {ID: 0x0005, type: Zcl.DataType.UINT16, write: true},
                },
                commands: {},
                commandsResponse: {},
            }),
            deviceAddCustomCluster("closuresWindowCovering", {
                ID: 0x0102,
                attributes: {
                    moving: {ID: 0xff00, type: Zcl.DataType.ENUM8},
                    motorReversal: {ID: 0xff01, type: Zcl.DataType.BOOLEAN, write: true},
                },
            }),
            deviceEndpoints({ endpoints: {"cover_switch": 1, "cover": 2, } }),
            romasku.deviceConfig("device_config", "cover_switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "cover_switch"),
            romasku.networkIndicator("network_led", "cover_switch"),
            windowCovering({ 
                controls: ["lift"],
                coverInverted: true,
                configureReporting: false,
                endpointNames: ["cover"]
            }),
            romasku.coverMoving("cover_moving", "cover"),
            romasku.coverMotorReversal("cover_motor_reversal", "cover"),
            romasku.coverSwitchPressAction("cover_switch_press_action", "cover_switch"),
            romasku.coverSwitchType("cover_switch_type", "cover_switch"),
            romasku.coverSwitchInvert("cover_switch_invert", "cover_switch"),
            romasku.coverSwitchCoverIndex("cover_switch_cover_index", "cover_switch", 1),
            romasku.coverSwitchLocalMode("cover_switch_local_mode", "cover_switch"),
            romasku.coverSwitchBindedMode("cover_switch_binded_mode", "cover_switch"),
            romasku.coverSwitchLongPressDuration("cover_switch_long_press_duration", "cover_switch"),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {


            const coverSwitch1 = device.getEndpoint(1);
            await reporting.bind(coverSwitch1, coordinatorEndpoint, ["genMultistateInput"]);
            await coverSwitch1.configureReporting("genMultistateInput", [
                {
                    attribute: "presentValue",
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);

            const cover1 = device.getEndpoint(2);
            await reporting.bind(cover1, coordinatorEndpoint, ["closuresWindowCovering"]);
            await cover1.configureReporting("closuresWindowCovering", [
                {
                    attribute: "moving",
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0011-MH",
        ],
        model: "TS0011",
        vendor: "Tuya-custom",
        description: "Manhot \ud83c\udd70 1-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0012-MH",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "Manhot \ud83c\udd70 2-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0013-MH",
        ],
        model: "TS0013",
        vendor: "Tuya-custom",
        description: "Manhot \ud83c\udd70 3-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0011-MHB",
        ],
        model: "TS0011",
        vendor: "Tuya-custom",
        description: "Manhot \ud83c\udd71 1-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0012-MHB",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "Manhot \ud83c\udd71 2-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0013-MHB",
        ],
        model: "TS0013",
        vendor: "Tuya-custom",
        description: "Manhot \ud83c\udd71 3-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-MIL",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "Milfra 1-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-YBJ",
        ],
        model: "TS0002",
        vendor: "Tuya-custom",
        description: "Milfra 2-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-YBJ",
        ],
        model: "TS0003",
        vendor: "Tuya-custom",
        description: "Milfra 3-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-MIL",
        ],
        model: "TS0004",
        vendor: "Tuya-custom",
        description: "Milfra 4-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayIndicatorMode("relay_0_indicator_mode", "relay_0"),
            romasku.relayIndicator("relay_0_indicator", "relay_0"),
            romasku.relayIndicatorMode("relay_1_indicator_mode", "relay_1"),
            romasku.relayIndicator("relay_1_indicator", "relay_1"),
            romasku.relayIndicatorMode("relay_2_indicator_mode", "relay_2"),
            romasku.relayIndicator("relay_2_indicator", "relay_2"),
            romasku.relayIndicatorMode("relay_3_indicator_mode", "relay_3"),
            romasku.relayIndicator("relay_3_indicator", "relay_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint7.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint8.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "Moes-1-gang",
            "Moes-1-gang-ED",
        ],
        model: "ZS-EUB_1gang",
        vendor: "Tuya-custom",
        description: "Moes 1-gang switches (all variants) \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "Moes-2-gang",
            "Moes-2-gang-ED",
        ],
        model: "ZS-EUB_2gang",
        vendor: "Tuya-custom",
        description: "Moes 2-gang switches (all variants) \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "Moes-3-gang",
            "Moes-3-gang-ED",
        ],
        model: "TS0013",
        vendor: "Tuya-custom",
        description: "Moes 3-gang switches (all variants) \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "MS4",
        ],
        model: "TS0014",
        vendor: "Tuya-custom",
        description: "Moes 4-gang switches (all variants) \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayIndicatorMode("relay_0_indicator_mode", "relay_0"),
            romasku.relayIndicator("relay_0_indicator", "relay_0"),
            romasku.relayIndicatorMode("relay_1_indicator_mode", "relay_1"),
            romasku.relayIndicator("relay_1_indicator", "relay_1"),
            romasku.relayIndicatorMode("relay_2_indicator_mode", "relay_2"),
            romasku.relayIndicator("relay_2_indicator", "relay_2"),
            romasku.relayIndicatorMode("relay_3_indicator_mode", "relay_3"),
            romasku.relayIndicator("relay_3_indicator", "relay_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint7.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint8.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "MS33",
        ],
        model: "SR-ZS",
        vendor: "Tuya-custom",
        description: "Moes SR-ZS \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayIndicatorMode("relay_0_indicator_mode", "relay_0"),
            romasku.relayIndicator("relay_0_indicator", "relay_0"),
            romasku.relayIndicatorMode("relay_1_indicator_mode", "relay_1"),
            romasku.relayIndicator("relay_1_indicator", "relay_1"),
            romasku.relayIndicatorMode("relay_2_indicator_mode", "relay_2"),
            romasku.relayIndicator("relay_2_indicator", "relay_2"),
            romasku.relayIndicatorMode("relay_3_indicator_mode", "relay_3"),
            romasku.relayIndicator("relay_3_indicator", "relay_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint7.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint8.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "ZTS-3W-CUSTOM",
        ],
        model: "WS-US-ZB",
        vendor: "Tuya-custom",
        description: "NovaDigital ZTS-3W \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-PST",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "PSMART T441/T451 TL \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-PST",
        ],
        model: "TS0002",
        vendor: "Tuya-custom",
        description: "PSMART T442/T452 TL \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-PS",
            "T441",
        ],
        model: "T441",
        vendor: "Tuya-custom",
        description: "PSMART T441/T451 SL \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-PS",
            "T442",
        ],
        model: "T442",
        vendor: "Tuya-custom",
        description: "PSMART T442/T452 SL \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-PS",
        ],
        model: "ZM-L03E-Z",
        vendor: "Tuya-custom",
        description: "PSMART T443/T453 SL \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            romasku.networkIndicator("network_led", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-TA",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "Tuya 1-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-TA1",
        ],
        model: "X701A",
        vendor: "Tuya-custom",
        description: "Tuya 1-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0002-TA",
        ],
        model: "X702A",
        vendor: "Tuya-custom",
        description: "Tuya 2-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-TA",
        ],
        model: "X703A",
        vendor: "Tuya-custom",
        description: "Tuya 3-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0003-TA1",
        ],
        model: "TS0003",
        vendor: "Tuya-custom",
        description: "Tuya 3-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_middle": 2, "switch_right": 3, "relay_left": 4, "relay_middle": 5, "relay_right": 6, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_middle", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 3),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_middle_press_action", "switch_middle"),
            romasku.switchMode("switch_middle_mode", "switch_middle"),
            romasku.switchAction("switch_middle_action_mode", "switch_middle"),
            romasku.relayMode("switch_middle_relay_mode", "switch_middle"),
            romasku.relayIndex("switch_middle_relay_index", "switch_middle", 3),
            romasku.bindedMode("switch_middle_binded_mode", "switch_middle"),
            romasku.longPressDuration("switch_middle_long_press_duration", "switch_middle"),
            romasku.levelMoveRate("switch_middle_level_move_rate", "switch_middle"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 3),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_middle_indicator_mode", "relay_middle"),
            romasku.relayIndicator("relay_middle_indicator", "relay_middle"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_middle_physical_mode", "relay_middle"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_middle", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-TA",
        ],
        model: "TS0004",
        vendor: "Tuya-custom",
        description: "Tuya 4-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayIndicatorMode("relay_0_indicator_mode", "relay_0"),
            romasku.relayIndicator("relay_0_indicator", "relay_0"),
            romasku.relayIndicatorMode("relay_1_indicator_mode", "relay_1"),
            romasku.relayIndicator("relay_1_indicator", "relay_1"),
            romasku.relayIndicatorMode("relay_2_indicator_mode", "relay_2"),
            romasku.relayIndicator("relay_2_indicator", "relay_2"),
            romasku.relayIndicatorMode("relay_3_indicator_mode", "relay_3"),
            romasku.relayIndicator("relay_3_indicator", "relay_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint5.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint6.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint7.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint8.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-CUS",
        ],
        model: "TS0001",
        vendor: "Tuya-custom",
        description: "Tuya 1-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            romasku.networkIndicator("network_led", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0004-CUS",
        ],
        model: "TS0004",
        vendor: "Tuya-custom",
        description: "Tuya 4-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_0": 1, "switch_1": 2, "switch_2": 3, "switch_3": 4, "relay_0": 5, "relay_1": 6, "relay_2": 7, "relay_3": 8, } }),
            romasku.deviceConfig("device_config", "switch_0"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_0"),
            romasku.networkIndicator("network_led", "switch_0"),
            onOff({ endpointNames: ["relay_0", "relay_1", "relay_2", "relay_3"] }),
            romasku.pressAction("switch_0_press_action", "switch_0"),
            romasku.switchMode("switch_0_mode", "switch_0"),
            romasku.switchAction("switch_0_action_mode", "switch_0"),
            romasku.relayMode("switch_0_relay_mode", "switch_0"),
            romasku.relayIndex("switch_0_relay_index", "switch_0", 4),
            romasku.bindedMode("switch_0_binded_mode", "switch_0"),
            romasku.longPressDuration("switch_0_long_press_duration", "switch_0"),
            romasku.levelMoveRate("switch_0_level_move_rate", "switch_0"),
            romasku.pressAction("switch_1_press_action", "switch_1"),
            romasku.switchMode("switch_1_mode", "switch_1"),
            romasku.switchAction("switch_1_action_mode", "switch_1"),
            romasku.relayMode("switch_1_relay_mode", "switch_1"),
            romasku.relayIndex("switch_1_relay_index", "switch_1", 4),
            romasku.bindedMode("switch_1_binded_mode", "switch_1"),
            romasku.longPressDuration("switch_1_long_press_duration", "switch_1"),
            romasku.levelMoveRate("switch_1_level_move_rate", "switch_1"),
            romasku.pressAction("switch_2_press_action", "switch_2"),
            romasku.switchMode("switch_2_mode", "switch_2"),
            romasku.switchAction("switch_2_action_mode", "switch_2"),
            romasku.relayMode("switch_2_relay_mode", "switch_2"),
            romasku.relayIndex("switch_2_relay_index", "switch_2", 4),
            romasku.bindedMode("switch_2_binded_mode", "switch_2"),
            romasku.longPressDuration("switch_2_long_press_duration", "switch_2"),
            romasku.levelMoveRate("switch_2_level_move_rate", "switch_2"),
            romasku.pressAction("switch_3_press_action", "switch_3"),
            romasku.switchMode("switch_3_mode", "switch_3"),
            romasku.switchAction("switch_3_action_mode", "switch_3"),
            romasku.relayMode("switch_3_relay_mode", "switch_3"),
            romasku.relayIndex("switch_3_relay_index", "switch_3", 4),
            romasku.bindedMode("switch_3_binded_mode", "switch_3"),
            romasku.longPressDuration("switch_3_long_press_duration", "switch_3"),
            romasku.levelMoveRate("switch_3_level_move_rate", "switch_3"),
            romasku.relayPhysicalMode("relay_0_physical_mode", "relay_0"),
            romasku.relayPhysicalMode("relay_1_physical_mode", "relay_1"),
            romasku.relayPhysicalMode("relay_2_physical_mode", "relay_2"),
            romasku.relayPhysicalMode("relay_3_physical_mode", "relay_3"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_0", "switch_1", "switch_2", "switch_3"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.bind(endpoint3, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint3.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint4 = device.getEndpoint(4);
            await reporting.bind(endpoint4, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint4.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint5 = device.getEndpoint(5);
            await reporting.onOff(endpoint5, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint6 = device.getEndpoint(6);
            await reporting.onOff(endpoint6, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint7 = device.getEndpoint(7);
            await reporting.onOff(endpoint7, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint8 = device.getEndpoint(8);
            await reporting.onOff(endpoint8, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });



        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0001-LS",
        ],
        model: "X701A",
        vendor: "Tuya-custom",
        description: "Tuya/Lonsonho 1-gang switch \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "Zemi-2-gang",
            "Zemi-2-gang-ED",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "Zemismart 2-gang switch \ud83c\udd70 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0011-ZS",
        ],
        model: "TS0011",
        vendor: "Tuya-custom",
        description: "Zemismart 1-gang switch \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch": 1, "relay": 2, } }),
            romasku.deviceConfig("device_config", "switch"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch"),
            onOff({ endpointNames: ["relay"] }),
            romasku.pressAction("switch_press_action", "switch"),
            romasku.switchMode("switch_mode", "switch"),
            romasku.switchAction("switch_action_mode", "switch"),
            romasku.relayMode("switch_relay_mode", "switch"),
            romasku.relayIndex("switch_relay_index", "switch", 1),
            romasku.bindedMode("switch_binded_mode", "switch"),
            romasku.longPressDuration("switch_long_press_duration", "switch"),
            romasku.levelMoveRate("switch_level_move_rate", "switch"),
            romasku.relayIndicatorMode("relay_indicator_mode", "relay"),
            romasku.relayIndicator("relay_indicator", "relay"),
            romasku.relayPhysicalMode("relay_physical_mode", "relay"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.onOff(endpoint2, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint2.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
    {
        zigbeeModel: [
            "TS0012-ZS",
        ],
        model: "TS0012",
        vendor: "Tuya-custom",
        description: "Zemismart 2-gang switch \ud83c\udd71 \u2014 Romasku custom firmware",
        extend: [
            deviceEndpoints({ endpoints: {"switch_left": 1, "switch_right": 2, "relay_left": 3, "relay_right": 4, } }),
            romasku.deviceConfig("device_config", "switch_left"),
            romasku.multiPressResetCount("multi_press_reset_count", "switch_left"),
            onOff({ endpointNames: ["relay_left", "relay_right"] }),
            romasku.pressAction("switch_left_press_action", "switch_left"),
            romasku.switchMode("switch_left_mode", "switch_left"),
            romasku.switchAction("switch_left_action_mode", "switch_left"),
            romasku.relayMode("switch_left_relay_mode", "switch_left"),
            romasku.relayIndex("switch_left_relay_index", "switch_left", 2),
            romasku.bindedMode("switch_left_binded_mode", "switch_left"),
            romasku.longPressDuration("switch_left_long_press_duration", "switch_left"),
            romasku.levelMoveRate("switch_left_level_move_rate", "switch_left"),
            romasku.pressAction("switch_right_press_action", "switch_right"),
            romasku.switchMode("switch_right_mode", "switch_right"),
            romasku.switchAction("switch_right_action_mode", "switch_right"),
            romasku.relayMode("switch_right_relay_mode", "switch_right"),
            romasku.relayIndex("switch_right_relay_index", "switch_right", 2),
            romasku.bindedMode("switch_right_binded_mode", "switch_right"),
            romasku.longPressDuration("switch_right_long_press_duration", "switch_right"),
            romasku.levelMoveRate("switch_right_level_move_rate", "switch_right"),
            romasku.relayIndicatorMode("relay_left_indicator_mode", "relay_left"),
            romasku.relayIndicator("relay_left_indicator", "relay_left"),
            romasku.relayIndicatorMode("relay_right_indicator_mode", "relay_right"),
            romasku.relayIndicator("relay_right_indicator", "relay_right"),
            romasku.relayPhysicalMode("relay_left_physical_mode", "relay_left"),
            romasku.relayPhysicalMode("relay_right_physical_mode", "relay_right"),
            // Command-action compatibility: emits action payloads from received
            // genOnOff / genLevelCtrl commands (from coordinator binds). bind:false
            // ensures zero configure/bind callbacks.
            commandsOnOff({
                name: "action",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
            commandsLevelCtrl({
                name: "action_level",
                endpointNames: ["switch_left", "switch_right"],
                bind: false,
            }),
        ],
        meta: { multiEndpoint: true },
        configure: async (device, coordinatorEndpoint, logger) => {
            const endpoint1 = device.getEndpoint(1);
            await reporting.bind(endpoint1, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint1.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint2 = device.getEndpoint(2);
            await reporting.bind(endpoint2, coordinatorEndpoint, ["genMultistateInput"]);
            // switch action:
            await endpoint2.configureReporting("genMultistateInput", [
                {
                    attribute: {ID: 0x0055 /* presentValue */, type: 0x21}, // uint16
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            const endpoint3 = device.getEndpoint(3);
            await reporting.onOff(endpoint3, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });
            const endpoint4 = device.getEndpoint(4);
            await reporting.onOff(endpoint4, {
                min: 0,
                max: constants.repInterval.MAX,
                change: 1,
            });

            await endpoint3.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);
            await endpoint4.configureReporting("genOnOff", [
                {
                    attribute: {ID: 0xff02, type: 0x10}, // Boolean
                    minimumReportInterval: 0,
                    maximumReportInterval: constants.repInterval.MAX,
                    reportableChange: 1,
                },
            ]);


        },
        ota: true,
    },
];

module.exports = definitions;
