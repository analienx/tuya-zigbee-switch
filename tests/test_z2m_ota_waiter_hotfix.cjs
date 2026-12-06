const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {patchDevice} = require("../helper_scripts/z2m_ota_waiter_hotfix.cjs");

const original = readFileSync(process.argv[2], "utf8");
const patched = patchDevice(original);
assert.notEqual(patched, original);
assert.equal(patchDevice(patched), patched);
assert.throws(() => patchDevice(original + " "), /differs from the pinned/);

const start = patched.indexOf("    async #notifyOta(endpoint) {");
const end = patched.indexOf("\n    /**", start);
const makeDevice = new Function("Zcl", "node_assert_1", `
    return class {
        constructor(waiter) { this.waiter = waiter; }
        #waitForOtaCommand() { return this.waiter; }
        notify(endpoint) { return this.#notifyOta(endpoint); }
        ${patched.slice(start, end)}
    };
`);
const Device = makeDevice({Clusters: {genOta: {
    commands: {queryNextImageRequest: {ID: 1}},
    commandsResponse: {imageNotify: {ID: 0}},
}}}, {default: assert.ok});

async function main() {
    let cancel = 0;
    const {promise, reject} = Promise.withResolvers();
    const send = Promise.withResolvers();
    const device = new Device({promise, cancel: () => { ++cancel; }});
    const result = device.notify({ID: 1, commandResponse: () => send.promise});
    reject(new Error("OTA waiter timeout"));
    // Let the actual guarded waiter reject while the mocked send is pending.
    // The test process uses strict unhandled rejection mode.
    await new Promise(setImmediate);
    send.resolve();
    await assert.rejects(result, /Device didn't respond to OTA request/);
    assert.equal(cancel, 1);
    const success = new Device({promise: Promise.resolve({
        header: {isSpecific: true, transactionSequenceNumber: 7}, payload: {fileVersion: 42},
    }), cancel: () => assert.fail("successful wait canceled")});
    assert.deepEqual(await success.notify({ID: 1, commandResponse: async () => {}}),
        [{fileVersion: 42}, 7]);
}

main().catch((error) => { throw error; });
