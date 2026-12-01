"""Weekly relay configuration and clock handling on the GitHub-hosted runner."""
import subprocess

from test_bseed_socket_converter_exposes import ROOT, _render


def test_relay_schedule_runtime(tmp_path):
    harness = tmp_path / "relay_schedule_test.c"
    harness.write_text(r'''
#include <assert.h>
#include <string.h>
#include "device_config/nvm_items.h"
#include "hal/nvm.h"
#include "zigbee/consts.h"
#include "zigbee/relay_schedule.h"
#include "zigbee/cluster_common.h"
#include "zigbee/zcl_write_string_gate.h"

static uint8_t stored[RELAY_SCHEDULE_CAPACITY];
static unsigned writes, actions;
static bool saved, fail_write;
static relay_t relay;
static zigbee_relay_cluster cluster = {.relay = &relay};

hal_nvm_status_t hal_nvm_read(uint8_t item, uint16_t size, uint8_t *data) {
    assert(item == NV_ITEM_RELAY_SCHEDULE && size == sizeof(stored));
    if (!saved) return HAL_NVM_NOT_FOUND;
    memcpy(data, stored, size);
    return HAL_NVM_SUCCESS;
}

hal_nvm_status_t hal_nvm_write(uint8_t item, uint16_t size, uint8_t *data) {
    assert(item == NV_ITEM_RELAY_SCHEDULE && size == sizeof(stored));
    if (fail_write) return HAL_NVM_ERROR;
    memcpy(stored, data, size);
    saved = true;
    writes++;
    return HAL_NVM_SUCCESS;
}

uint8_t relay_cluster_is_physically_on(const zigbee_relay_cluster *c) {
    return c->relay->on;
}

void relay_cluster_on(zigbee_relay_cluster *c) {
    actions++;
    c->relay->on = 1;
}

void relay_cluster_off(zigbee_relay_cluster *c) {
    actions++;
    c->relay->on = 0;
}

static void config(const uint8_t *bytes, size_t size) {
    memcpy(relay_schedule_attribute, bytes, size);
    relay_schedule_attribute_written();
}

static bool sync_time(uint32_t utc, int32_t zone, uint32_t start, uint32_t end,
                      int32_t shift, uint32_t now) {
    const uint32_t values[] = {utc, 0x0d, (uint32_t)zone, start, end, (uint32_t)shift};
    const uint8_t types[] = {0xe2, 0x18, 0x2b, 0x23, 0x23, 0x2b};
    uint8_t packet[45];
    unsigned cursor = 0;
    for (unsigned i = 0; i < 6; i++) {
        packet[cursor++] = i;
        packet[cursor++] = 0;
        packet[cursor++] = 0;
        packet[cursor++] = types[i];
        for (unsigned b = 0; b < (i == 1 ? 1u : 4u); b++)
            packet[cursor++] = values[i] >> (8u * b);
    }
    assert(cursor == sizeof(packet));
    assert(!relay_schedule_accept_time(packet, cursor - 1, now));
    return relay_schedule_accept_time(packet, cursor, now);
}

int main(void) {
    relay_schedule_init(&cluster);
    assert(!relay_schedule_enabled());
    hal_zigbee_attribute attrs[1] = {0};
    SETUP_ATTR_FOR_TABLE(attrs, 0, RELAY_SCHEDULE_ATTR, ZCL_DATA_TYPE_OCTET_STR,
                         ATTR_WRITABLE, relay_schedule_attribute);
    hal_zigbee_cluster server = {.cluster_id = ZCL_CLUSTER_ON_OFF,
        .is_server = 1, .attribute_count = 1, .attributes = attrs};
    hal_zigbee_endpoint endpoint = {.endpoint = 2, .cluster_count = 1, .clusters = &server};
    uint8_t write[42] = {0, 0, 2, 5, 0xff, 0x41, 34};
    assert(zcl_write_string_gate_allows(write, 41, 2, ZCL_CLUSTER_ON_OFF, &endpoint, 1));
    write[6]++;
    assert(!zcl_write_string_gate_allows(write, sizeof(write), 2, ZCL_CLUSTER_ON_OFF, &endpoint, 1));

    // Unsorted Monday 06:01 OFF, Monday 06:00 ON. October 26, 2026 is Monday.
    const uint8_t monday[] = {10, 1, 2, 1, 105, 1, 0, 1, 104, 1, 1};
    const uint8_t collision[] = {10, 1, 2, 1, 104, 1, 1, 3, 104, 1, 0};
    const uint8_t disabled[] = {2, 1, 0};
    config(monday, sizeof(monday));
    assert(relay_schedule_enabled() && writes == 1);
    assert(relay_schedule_take_sync_request());
    assert(!relay_schedule_take_sync_request());
    assert(relay_schedule_attribute[4] == 104);
    config(monday, sizeof(monday));
    config(collision, sizeof(collision));
    assert(writes == 1 && relay_schedule_attribute[4] == 104);
    assert(!relay_schedule_take_sync_request());
    fail_write = true;
    config(disabled, sizeof(disabled));
    fail_write = false;
    assert(relay_schedule_enabled() && relay_schedule_attribute[2] == 2);

    // Monday 05:59 CET, with the MCU millisecond counter about to wrap.
    const uint32_t monday_0559 = 846305940u;
    const uint32_t anchor = UINT32_MAX - 1000u;
    assert(sync_time(monday_0559, 3600, UINT32_MAX, UINT32_MAX, 0, anchor));
    assert(relay_schedule_preserve_clock(anchor + 59999u));
    relay_schedule_tick(anchor + 59999u);
    assert(actions == 0);
    assert(!sync_time(monday_0559 + 60u, 3600, UINT32_MAX, UINT32_MAX, 0,
                      anchor + 60000u));
    relay_schedule_tick(anchor + 60000u);
    assert(actions == 1 && relay.on);
    relay_schedule_tick(anchor + 120000u);
    assert(actions == 2 && !relay.on);
    assert(sync_time(monday_0559, 3600, UINT32_MAX, UINT32_MAX, 0, 130000));
    relay_schedule_tick(251000);
    assert(actions == 2);
    relay_schedule_tick(130000 + 18u * 3600000u);
    assert(actions == 2 && relay_schedule_holdover == 0);
    assert(!relay_schedule_preserve_clock(130000 + 18u * 3600000u));

    // Sunday 02:30, during Prague's 2027 spring gap, then autumn fold.
    const uint8_t sunday[] = {6, 1, 1, 64, 150, 0, 1};
    config(sunday, sizeof(sunday));
    const uint32_t start = 859510800u;
    const uint32_t end = 878259599u;
    assert(sync_time(start - 3600u, 3600, start, end, 3600, 400000));
    relay_schedule_tick(400000 + 5u * 3600000u);
    assert(actions == 2);
    uint32_t fold = end + 1u;
    assert(sync_time(fold - 3600u, 3600, start, end, 3600, 19000000));
    relay_schedule_tick(19000000 + 30u * 60000u);
    assert(actions == 3 && relay.on);
    relay.on = 0; // Manual OFF between the two 02:30 occurrences.
    relay_schedule_tick(19000000 + 90u * 60000u);
    assert(actions == 3 && !relay.on);

    // A due action while tripped or detached is consumed, never replayed.
    cluster.protection_tripped = 1;
    assert(sync_time(fold + 7u * 86400u + 1200u, 3600, start, end, 3600, 25000000));
    relay_schedule_tick(25000000 + 600000);
    cluster.protection_tripped = 0;
    relay_schedule_tick(25000000 + 601000);
    assert(actions == 3);
    cluster.physical_relay_mode = ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF;
    assert(sync_time(fold + 14u * 86400u + 1200u, 3600, start, end, 3600, 27000000));
    relay_schedule_tick(27000000 + 600000);
    assert(actions == 3);

    config(disabled, sizeof(disabled));
    assert(!relay_schedule_enabled() && stored[2] == 0);
    assert(!sync_time(monday_0559, 3600, UINT32_MAX, UINT32_MAX, 0, 30000000));
    // A cold boot loads the schedule, but waits for a new sync.
    config(monday, sizeof(monday));
    relay_schedule_init(&cluster);
    relay_schedule_tick(1000);
    assert(actions == 3 && relay_schedule_enabled());
    cluster.physical_relay_mode = ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED;
    assert(sync_time(monday_0559 - 13u * 3600u, 3600, UINT32_MAX, UINT32_MAX, 0, 1000));
    const uint32_t overnight = 1000 + (13u * 3600u + 60u) * 1000u;
    relay_schedule_tick(overnight - 1);
    assert(actions == 3 && !relay.on);
    relay_schedule_tick(overnight);
    assert(actions == 4 && relay.on);
    relay_schedule_tick(overnight + 60000);
    assert(actions == 5 && !relay.on);

    // A changed schedule may land exactly at its due second.
    const uint8_t just_on[] = {6, 1, 1, 1, 104, 1, 1};
    assert(sync_time(monday_0559 + 3600u, 0, UINT32_MAX, UINT32_MAX, 0, overnight + 61000));
    config(just_on, sizeof(just_on));
    relay_schedule_tick(overnight + 121000);
    assert(actions == 6 && relay.on);

    // Time server with unsupported optional DST attributes.
    uint8_t optional[] = {0, 0, 0, 0xe2, 0, 0, 0, 0, 1, 0, 0, 0x18, 0x0d,
                           2, 0, 0, 0x2b, 0, 0, 0, 0,
                           3, 0, 0x86, 4, 0, 0x86, 5, 0, 0x86};
    for (unsigned i = 0; i < 4; i++) optional[4 + i] = monday_0559 >> (8u * i);
    assert(relay_schedule_accept_time(optional, sizeof(optional), overnight + 122000));
    optional[23] = 0x85;
    assert(!relay_schedule_accept_time(optional, sizeof(optional), overnight + 122000));

    stored[1] = 0xff; // Incompatible or corrupt on-flash record.
    relay_schedule_init(&cluster);
    assert(!relay_schedule_enabled());
    return 0;
}
''')
    binary = tmp_path / "relay-schedule-test"
    subprocess.run(
        ["cc", "-std=c99", "-Wall", "-Wextra", "-Werror", "-DHAL_STUB",
         "-I", ROOT / "src", harness, ROOT / "src/zigbee/relay_schedule.c",
         ROOT / "src/zigbee/zcl_write_string_gate.c", "-o", binary],
        check=True, capture_output=True, text=True,
    )
    subprocess.run([binary], check=True, timeout=10)


def test_zigbee2mqtt_weekly_schedule_roundtrip(tmp_path):
    converter = tmp_path / "switch_custom.js"
    converter.write_text(_render())
    script = r'''
const assert = require("node:assert/strict");
const {prepareDefinition} = require("zigbee-herdsman-converters");
const {BuffaloZcl} = require("zigbee-herdsman/dist/zspec/zcl/buffaloZcl");
const {DataType} = require("zigbee-herdsman").Zcl;
const definitions = require(process.argv[1]);
const property = "relay_schedule";
(async () => {
    for (const model of ["TS011F-BS", "TS011F-BS-PM"]) {
        const definition = prepareDefinition(definitions.find(d => d.zigbeeModel?.includes(model)));
        const converter = definition.toZigbee.find(c => c.key?.includes(property));
        let stored = [1, 0], writes = 0, persist = true;
        const endpoint = {
            ID: 2,
            supportsOutputCluster: cluster => cluster === "genTime",
            async read(cluster, attrs) {
                assert.equal(cluster, "genOnOff");
                assert.deepEqual(attrs, [0xff05]);
                return {[0xff05]: Buffer.from(stored)};
            },
            async write(cluster, attrs) {
                assert.equal(cluster, "genOnOff");
                assert.equal(attrs[0xff05].type, DataType.OCTET_STR);
                const frame = Buffer.alloc(35);
                new BuffaloZcl(frame).write(DataType.OCTET_STR, attrs[0xff05].value, {});
                const read = new BuffaloZcl(frame).read(DataType.OCTET_STR, {});
                if (persist) stored = [...read];
                writes++;
            },
        };
        const device = {getEndpoint: id => id === 2 ? endpoint : null};
        assert.equal(definition.exposes(device, {}).find(e => e.property === property).length_max, 8);
        assert.ok(!definition.exposes({getEndpoint: () => null}, {}).some(e => e.property === property));
        const first = {days: ["mon", "wed"], time: "06:00", action: "ON"};
        const second = {days: ["fri"], time: "22:01", action: "OFF"};
        assert.deepEqual(await converter.convertSet(null, property, [second, first], {device}),
                         {state: {[property]: [first, second]}});
        assert.deepEqual(stored, [1, 2, 5, 104, 1, 1, 16, 41, 5, 0]);
        await assert.rejects(converter.convertSet(null, property, [first, first], {device}), /overlap/);
        await assert.rejects(converter.convertSet(null, property, [null], {device}), /objects/);
        const decoder = definition.fromZigbee.find(c => c.cluster === "genOnOff" &&
            c.convert(definition, {endpoint, device, data: {0xff06: 64801}}, () => {}, {}, {})?.relay_schedule_clock);
        assert.deepEqual(decoder.convert(definition, {endpoint, device,
            data: {0xff05: [1, 1, 0, 0, 0, 1], 0xff06: 0}}), {relay_schedule_clock: "expired"});
        assert.equal(writes, 1);
        await assert.rejects(converter.convertGet(null, property, {device: {getEndpoint: () => null}}), /unavailable/);
        persist = false;
        await assert.rejects(converter.convertSet(null, property, [], {device}), /did not save/);
        persist = true;
        assert.deepEqual(await converter.convertSet(null, property, [], {device}), {state: {[property]: []}});
        await converter.convertGet(null, property, {device});
    }
})().catch(error => {console.error(error); process.exit(1);});
'''
    result = subprocess.run(["node", "-e", script, str(converter)], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
