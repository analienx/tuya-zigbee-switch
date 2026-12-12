// Optional Z2M backend for bseed_incident_collect.py. Installation is a live-service change.
class BseedIncident {
    constructor(zigbee, mqtt, state, publishEntityState, eventBus,
        enableDisableExtension, restartCallback, addExtension, settings) {
        this.zigbee = zigbee;
        this.mqtt = mqtt;
        this.eventBus = eventBus;
        this.base = settings.get().mqtt.base_topic;
        this.seen = new Set();
        this.busy = false;
    }

    async start() {
        this.eventBus.onMQTTMessage(this, data => this.onMessage(data));
    }

    async stop() {
        this.eventBus.removeListeners(this);
    }

    async onMessage(data) {
        if (data.topic !== `${this.base}/bridge/request/bseed/incident` || data.retain) return;
        let req;
        try { req = JSON.parse(data.message); } catch { return; }
        if (!req || typeof req.request_id !== 'string' || !/^[a-f0-9]{32}$/.test(req.request_id) ||
            !Number.isFinite(req.issued_at) || Math.abs(Date.now() / 1000 - req.issued_at) > 10 ||
            this.seen.has(req.request_id)) return;
        this.seen.add(req.request_id);
        if (this.seen.size > 256) this.seen.delete(this.seen.values().next().value);
        const {request_id, ieee, build, cursor} = req;
        const match = typeof build === 'string' && /^1\.2\.5-bseed(r|cli)(\d{2,3})$/.exec(build);
        if (!match || Number(match[2]) < (match[1] === 'r' ? 27 : 30) ||
            typeof ieee !== 'string' || !/^0x[0-9a-f]{16}$/.test(ieee) ||
            !(cursor === null || (typeof cursor === 'string' && /^010[012][a-f0-9]{8}$/.test(cursor)))) return;
        const reply = {request_id, ieee, build, cursor, endpoint: 1, passed: false};
        let owned = false;
        try {
            if (this.busy) throw new Error('Busy');
            this.busy = owned = true;
            const device = this.zigbee.resolveEntity(ieee)?.zh;
            if (device?.ieeeAddr !== ieee || device.modelID !== 'TS011F-BS-PM' ||
                device.manufacturerName !== 'b28wrpvx') throw new Error('Wrong device');
            const ep = device.getEndpoint(1);
            const options = {timeout: 8000, disableResponse: false, disableRecovery: true, sendPolicy: 'immediate'};
            const identity = await ep.read('genBasic', ['swBuildId'], options);
            if (identity.swBuildId !== build) throw new Error('Build changed');
            // No arbitrary attributes or values. Await the matching write response
            // before reading this device's volatile cursor, under the same lock.
            if (cursor !== null) {
                await ep.write('genBasic', {0xff15: {type: 0x41, value: Buffer.from(cursor, 'hex')}}, options);
            }
            const attr = cursor === null ? 0xff14 : 0xff15;
            const value = (await ep.read('genBasic', [attr], options))[attr];
            if (!Buffer.isBuffer(value) ||
                !(cursor === null ? value.length === 48 : [10, 34, 58].includes(value.length))) {
                throw new Error('Invalid diagnostic reply');
            }
            reply.hex = value.toString('hex');
            reply.passed = true;
        } catch {
            // Keep transport exceptions and local topology out of MQTT replies.
        } finally {
            if (owned) this.busy = false;
        }
        await this.mqtt.publish('bridge/response/bseed/incident/' + request_id, JSON.stringify(reply), {retain: false});
    }
}

module.exports = BseedIncident;
