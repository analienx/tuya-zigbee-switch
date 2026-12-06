// Scoped fix for the official zigbee-herdsman 10.10.0 build.
const {createHash} = require("node:crypto");
const {readFileSync, writeFileSync, renameSync, statSync} = require("node:fs");

const originalSha256 = "b5d45d77a012223efd12171d57594521ddb2093aa9163192456375b91daf4f7a";
const anchor = '        try {\n            await endpoint.commandResponse("genOta", "imageNotify", { payloadType: 0, queryJitter: 100 }, { sendPolicy: "immediate" });';
const guard = "        // Observe an early timeout while the notify send is still pending.\n" +
    "        void queryNextImageRequest.promise.catch(() => {});\n";

function patchDevice(source) {
    const alreadyPatched = source.includes(guard + anchor);
    const original = alreadyPatched ? source.replace(guard + anchor, anchor) : source;
    if (createHash("sha256").update(original).digest("hex") !== originalSha256 ||
            original.split(anchor).length !== 2) {
        throw new Error("Herdsman device.js differs from the pinned 10.10.0 build");
    }
    return alreadyPatched ? source : source.replace(anchor, guard + anchor);
}

if (require.main === module) {
    const [mode, file] = process.argv.slice(2);
    if (!file || !["apply", "check"].includes(mode)) throw new Error("Usage: apply|check <device.js>");
    const current = readFileSync(file, "utf8");
    const patched = patchDevice(current);
    if (mode === "check" && patched !== current) throw new Error("OTA waiter patch is missing");
    if (mode === "apply" && patched !== current) {
        const stat = statSync(file);
        const tmp = file + ".ota-waiter-" + process.pid;
        writeFileSync(tmp, patched, {mode: stat.mode & 0o777, flag: "wx"});
        renameSync(tmp, file);
    }
    console.log("Pinned Herdsman OTA waiter patch present");
}

module.exports = {patchDevice};
