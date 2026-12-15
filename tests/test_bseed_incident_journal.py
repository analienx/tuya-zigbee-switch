"""Acceptance tests for the 7-day autonomous BSEED PM incident journal.

Compiles production C firmware modules directly on GitHub-hosted CI and cross-checks
wire outputs (Basic 0xFF14 / 0xFF15) with helper_scripts/bseed_incident_collect.py.
"""
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'helper_scripts'))
import bseed_incident_collect as collector


def _compile_and_run(tmp_path, name, code, extra_flags=()):
    binary = tmp_path / name
    cmd = [
        'cc', '-std=c99', '-Wall', '-Werror', '-Wno-unused-parameter',
        '-DHAL_STUB', '-DBSEED_PM_B28WRPVX=1', '-DBSEED_INCIDENT_JOURNAL=1',
        '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
        '-I', str(ROOT / 'src'),
        *extra_flags,
        '-x', 'c', '-', '-o', str(binary),
    ]
    subprocess.run(cmd, input=code, text=True, check=True)
    proc = subprocess.run([str(binary)], check=True, capture_output=True,
                          text=True, timeout=15)
    return proc.stdout


def test_seven_day_workload_retention_storms_and_wire_codec(tmp_path):
    """7-day workload, transition storm coalescing, critical reserve, zero-write 0xFF15."""
    code = r'''
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "base_components/incident_journal.c"

typedef struct {
    uint8_t valid;
    uint16_t size;
    uint8_t bytes[260];
} nv_slot_t;

static nv_slot_t nv[128];
static unsigned nv_writes_total, nv_writes_meta, nv_writes_crit, nv_writes_trans;

hal_nvm_status_t hal_nvm_read(uint8_t item, uint16_t size, uint8_t *data) {
    if (item >= 128 || !nv[item].valid || nv[item].size != size)
        return HAL_NVM_NOT_FOUND;
    memcpy(data, nv[item].bytes, size);
    return HAL_NVM_SUCCESS;
}
hal_nvm_status_t hal_nvm_write(uint8_t item, uint16_t size, uint8_t *data) {
    assert(item < 128 && size <= sizeof(nv[item].bytes));
    nv[item].valid = 1;
    nv[item].size = size;
    memcpy(nv[item].bytes, data, size);
    nv_writes_total++;
    if (item == NV_ITEM_INCIDENT_META) nv_writes_meta++;
    else if (item >= 81 && item <= 90) nv_writes_crit++;
    else if (item >= 91 && item <= 94) nv_writes_trans++;
    return HAL_NVM_SUCCESS;
}
hal_nvm_status_t hal_nvm_delete(uint8_t item) {
    if (item < 128) nv[item].valid = 0;
    return HAL_NVM_SUCCESS;
}

static void print_hex(const char *tag, const uint8_t *buf, uint8_t len) {
    printf("%s ", tag);
    for (uint8_t i = 0; i < len; i++) printf("%02x", buf[i]);
    printf("\n");
}

static void query_page(uint8_t pool, uint32_t start_seq) {
    incident_journal_page_attr[0] = 6;
    incident_journal_page_attr[1] = 1;
    incident_journal_page_attr[2] = pool;
    incident_journal_page_attr[3] = (uint8_t)(start_seq & 0xffu);
    incident_journal_page_attr[4] = (uint8_t)((start_seq >> 8) & 0xffu);
    incident_journal_page_attr[5] = (uint8_t)((start_seq >> 16) & 0xffu);
    incident_journal_page_attr[6] = (uint8_t)((start_seq >> 24) & 0xffu);
    incident_journal_on_page_cursor_written();
}

int main(void) {
    uint32_t now = 1000u;
    uint8_t rs_on = incident_pack_relay_state(1, 1, 0, 1, 0);
    uint8_t rs_off = incident_pack_relay_state(0, 0, 0, 0, 0);
    incident_journal_init(now, 1u, 0u, 0u, 0u, 0u, rs_off);
    incident_journal_set_context(1u, 1u, 0u, 0u, 23050u, 1200u, 276);

    /* Day 0..6: 7 full days with daily UTC anchor, 12h summaries, 4 crit records/day,
     * and 24 ordinary relay transitions/day + one rapid toggle storm on day 3. */
    uint32_t utc_base = 820540800u; /* 2026-01-01T00:00:00Z in Zigbee epoch */
    for (unsigned day = 0; day < 7; day++) {
        incident_journal_set_time_anchor(now, utc_base + day * 86400u, 60, rs_on);
        for (unsigned h = 0; h < 24; h++) {
            now += 3600u * 1000u;
            incident_journal_set_context(1u, 1u, 0u, 0u,
                (uint16_t)(22800u + (h % 5u) * 100u),
                (uint16_t)(500u + (h % 4u) * 200u),
                (int16_t)(110 + (int16_t)(h % 4u) * 45));
            incident_journal_tick(now, rs_on);

            /* Ordinary relay toggle every hour (spread > 30s apart). */
            incident_journal_record(now, INCIDENT_TYPE_RELAY_TRANSITION,
                INCIDENT_ORIGIN_ZIGBEE_DIRECT, (h & 1u) ? rs_on : rs_off, 0u);
            now += 11000u;
            incident_journal_tick(now, (h & 1u) ? rs_on : rs_off);

            /* 28 critical records + 14 summaries + 7 anchors + 1 boot + 4 extra = 54. */
            if (h == 4u) {
                incident_journal_record(now, INCIDENT_TYPE_VOLTAGE_ANOMALY,
                    INCIDENT_ORIGIN_PROTECTION, rs_on,
                    (uint32_t)4u | ((uint32_t)26000u << 16));
            } else if (h == 10u) {
                incident_journal_record(now, INCIDENT_TYPE_PROTECTION_TRIP,
                    INCIDENT_ORIGIN_PROTECTION,
                    incident_pack_relay_state(0, 0, 1, 0, 0),
                    (uint32_t)3u | (1u << 8) | (2500u << 16));
            } else if (h == 11u) {
                incident_journal_record(now, INCIDENT_TYPE_PROTECTION_REARM,
                    INCIDENT_ORIGIN_PROTECTION, rs_on, 1u);
            } else if (h == 20u && day < 4u) {
                incident_journal_record(now, INCIDENT_TYPE_CONFIG_CHANGED,
                    INCIDENT_ORIGIN_ZIGBEE_ATTR, rs_on, day);
            } else if (h == 18u) {
                incident_journal_record(now, INCIDENT_TYPE_CONFIG_CHANGED,
                    INCIDENT_ORIGIN_ZIGBEE_ATTR, rs_on,
                    (0x0Bu << 24) | (0x30u << 16) | 2500u);
            }

            /* Day 3 hour 12: inject a 50-event rapid toggle storm within 5 seconds! */
            if (day == 3 && h == 12) {
                unsigned writes_before_storm = nv_writes_total;
                for (unsigned k = 0; k < 50; k++) {
                    now += 100u;
                    incident_journal_record(now, INCIDENT_TYPE_RELAY_TRANSITION,
                        INCIDENT_ORIGIN_LOCAL_BUTTON, (k & 1u) ? rs_on : rs_off, 0u);
                }
                /* Storm coalescing + 10s rate limit must keep flash writes tiny! */
                assert(nv_writes_total - writes_before_storm <= 2u);
            }
        }
    }

    /* Critical pool MUST retain 100% of 7-day critical/summary/anchor records (zero evicted). */
    assert(incident_journal_meta_attr[0] == 48u);
    uint8_t meta_flags = incident_journal_meta_attr[2];
    uint8_t crit_cnt = incident_journal_meta_attr[13];
    uint8_t trans_cnt = incident_journal_meta_attr[15];
    uint16_t crit_over = (uint16_t)incident_journal_meta_attr[17] |
                         ((uint16_t)incident_journal_meta_attr[18] << 8);
    uint16_t trans_over = (uint16_t)incident_journal_meta_attr[19] |
                          ((uint16_t)incident_journal_meta_attr[20] << 8);
    uint16_t coalesced = (uint16_t)incident_journal_meta_attr[23] |
                         ((uint16_t)incident_journal_meta_attr[24] << 8);
    assert(!(meta_flags & INCIDENT_META_FLAG_CRIT_WRAPPED));
    assert(crit_over == 0u);
    assert(crit_cnt == 54u);
    /* TRANS wrapped and coalesced during the 7-day + storm workload without harming CRIT! */
    assert(meta_flags & INCIDENT_META_FLAG_TRANS_WRAPPED);
    assert(trans_over > 0u && trans_cnt >= 18u && trans_cnt <= 24u);
    assert(coalesced >= 40u);
    assert(nv_writes_meta > 0u && nv_writes_crit > 0u && nv_writes_trans > 0u);

    /* Reading 0xFF14 and paginating all of 0xFF15 must perform ZERO flash writes! */
    unsigned writes_before_read = nv_writes_total;
    print_hex("META", incident_journal_meta_attr + 1, incident_journal_meta_attr[0]);
    uint32_t cursor = 0u;
    unsigned pages = 0u;
    for (;;) {
        query_page(INCIDENT_POOL_ALL, cursor);
        print_hex("PAGE", incident_journal_page_attr + 1, incident_journal_page_attr[0]);
        uint8_t pflags = incident_journal_page_attr[2];
        uint8_t pcnt = incident_journal_page_attr[3];
        uint32_t next_c = (uint32_t)incident_journal_page_attr[5] |
                          ((uint32_t)incident_journal_page_attr[6] << 8) |
                          ((uint32_t)incident_journal_page_attr[7] << 16) |
                          ((uint32_t)incident_journal_page_attr[8] << 24);
        pages++;
        assert(pages < 60u);
        if (!(pflags & INCIDENT_PAGE_FLAG_MORE) || pcnt == 0u) break;
        assert(next_c > cursor);
        cursor = next_c;
    }
    assert(nv_writes_total == writes_before_read);
    /* Requesting an evicted sequence number must report GAP flag cleanly. */
    query_page(INCIDENT_POOL_TRANS, 1u);
    assert(incident_journal_page_attr[2] & INCIDENT_PAGE_FLAG_GAP);
    /* Invalid cursor version must report INVALID_CURSOR and 0 records, 0 writes. */
    incident_journal_page_attr[0] = 6;
    incident_journal_page_attr[1] = 99;
    incident_journal_on_page_cursor_written();
    assert((incident_journal_page_attr[2] & INCIDENT_PAGE_FLAG_INVALID_CURSOR) != 0);
    assert(incident_journal_page_attr[3] == 0u);
    assert(nv_writes_total == writes_before_read);
    return 0;
}
'''
    stdout = _compile_and_run(tmp_path, 'journal-7day', code)
    meta_hex = None
    pages_hex = []
    for line in stdout.splitlines():
        if line.startswith('META '):
            meta_hex = line.split(' ', 1)[1].strip()
        elif line.startswith('PAGE '):
            pages_hex.append(line.split(' ', 1)[1].strip())
    assert meta_hex is not None and len(pages_hex) >= 25
    meta = collector.decode_meta_0xff14(meta_hex)
    assert meta['schema'] == 1
    assert meta['boot_epoch'] == 1
    assert meta['crit_overwritten'] == 0
    assert meta['crit_count'] == 54
    assert meta['trans_overwritten'] > 0
    assert meta['flags']['clock_valid'] is True

    records = []
    for phex in pages_hex:
        page = collector.decode_page_0xff15(phex)
        assert not page['invalid_cursor']
        records.extend(page['records'])
    # Strictly ascending unique sequences across interleaved CRIT + TRANS!
    seqs = [r['seq'] for r in records]
    assert seqs == sorted(set(seqs))
    assert len(records) == meta['crit_count'] + meta['trans_count']
    types = {r['type'] for r in records}
    assert {'boot', 'time_anchor', 'summary_12h', 'protection_trip',
            'voltage_anomaly', 'config_changed', 'relay_transition'} <= types
    assert sum(r['type'] == 'summary_12h' for r in records) == 14
    assert sum(r['type'] == 'time_anchor' for r in records) == 7
    enriched = collector.apply_time_anchors(records)
    assert all(r['utc_iso'] is not None for r in enriched)


def test_offline_seven_days_rollover_reboots_and_torn_recovery(tmp_path):
    """7-day offline unanchored uptime, uint32_t rollover, reboot attribution, torn pages."""
    code = r'''
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "base_components/incident_journal.c"

typedef struct { uint8_t valid; uint16_t size; uint8_t bytes[260]; } nv_slot_t;
static nv_slot_t nv[128];
static unsigned fail_pages, failures;

hal_nvm_status_t hal_nvm_read(uint8_t item, uint16_t size, uint8_t *data) {
    if (item >= 128 || !nv[item].valid || nv[item].size != size)
        return HAL_NVM_NOT_FOUND;
    memcpy(data, nv[item].bytes, size);
    return HAL_NVM_SUCCESS;
}
hal_nvm_status_t hal_nvm_write(uint8_t item, uint16_t size, uint8_t *data) {
    assert(item < 128 && size <= sizeof(nv[item].bytes));
    if (fail_pages && item != NV_ITEM_INCIDENT_META) {
        failures++;
        return HAL_NVM_ERROR;
    }
    nv[item].valid = 1;
    nv[item].size = size;
    memcpy(nv[item].bytes, data, size);
    return HAL_NVM_SUCCESS;
}
hal_nvm_status_t hal_nvm_delete(uint8_t item) {
    if (item < 128) nv[item].valid = 0;
    return HAL_NVM_SUCCESS;
}

int main(void) {
    /* Boot 1: starts near uint32_t hal_millis() rollover, completely offline (no UTC). */
    uint32_t now = UINT32_MAX - 3600000u; /* 1h before 49.71-day wrap */
    uint8_t rs_on = incident_pack_relay_state(1, 1, 0, 1, 0);
    incident_journal_init(now, 0u, 0u, 0u, 0xFFu, 0u, rs_on);
    assert(incident_journal_boot_epoch() == 1u);
    assert(!incident_journal_has_clock());
    assert(!(incident_journal_meta_attr[2] & INCIDENT_META_FLAG_CLOCK_VALID));

    /* Advance 7 full days offline across the uint32_t rollover boundary! */
    for (unsigned h = 0; h < 7u * 24u; h++) {
        now += 3600u * 1000u; /* wraps cleanly across 0 */
        incident_journal_set_context(0u, 1u, 0u, 0u, 22900u, 800u, 180);
        incident_journal_tick(now, rs_on);
    }
    assert(!incident_journal_has_clock());
    /* 1 boot + 14 12h summaries = 15 CRIT records, all with clock_valid == 0. */
    assert(incident_journal_meta_attr[13] == 15u);

    /* Controlled rescue reboot flushes pending TRANS + logs CONTROLLED_REBOOT. */
    incident_journal_record(now + 100u, INCIDENT_TYPE_RELAY_TRANSITION,
                            INCIDENT_ORIGIN_LOCAL_BUTTON, 0u, 0u);
    incident_journal_note_reboot_intent(INCIDENT_REBOOT_RESCUE, 4u);
    assert(incident_journal_prepare_reboot(now + 500u, 0u));
    uint32_t seq_before_reboot = incident_journal_next_seq();

    nv_slot_t stale_meta = nv[NV_ITEM_INCIDENT_META];

    /* Boot 2: controlled reboot flag MUST be set; dirty TRANS record survived! */
    incident_journal_init(500u, 0u, 0u, 4u, 0xFFu, 0u, 0u);
    assert(incident_journal_boot_epoch() == 2u);
    assert((incident_journal_meta_attr[2] & INCIDENT_META_FLAG_LAST_CONTROLLED) != 0);
    assert(incident_journal_next_seq() == seq_before_reboot + 1u);
    assert(incident_journal_meta_attr[15] == 1u); /* TRANS record survived reboot! */

    /* Now simulate UTC time anchor + >60s clock jump detection. */
    incident_journal_set_time_anchor(2000u, 820540800u, 60, 0u);
    assert(incident_journal_has_clock());
    assert(!(incident_journal_meta_attr[2] & INCIDENT_META_FLAG_TIME_JUMP));
    incident_journal_set_time_anchor(12000u, 820540800u + 500u, 60, 0u);
    assert((incident_journal_meta_attr[2] & INCIDENT_META_FLAG_TIME_JUMP) != 0);

    /* Corrupt META and 1 CRIT page (simulate torn flash writes) + unscheduled reset! */
    nv[NV_ITEM_INCIDENT_META].bytes[10] ^= 0xFFu;
    nv[NV_ITEM_INCIDENT_CRIT_PAGE(0)].bytes[20] ^= 0x55u;
    uint32_t seq_before_crash = incident_journal_next_seq();

    /* Boot 3: recovers from surviving pages, flags TORN_SEEN, clears LAST_CONTROLLED,
     * and preserves monotonic sequence numbers above surviving records! */
    incident_journal_init(100u, 0u, 0u, 0u, 0u, 0u, 0u);
    assert((incident_journal_meta_attr[2] & INCIDENT_META_FLAG_TORN_SEEN) != 0);
    assert(!(incident_journal_meta_attr[2] & INCIDENT_META_FLAG_LAST_CONTROLLED));
    uint16_t torn = (uint16_t)incident_journal_meta_attr[21] |
                    ((uint16_t)incident_journal_meta_attr[22] << 8);
    assert(torn >= 2u);
    assert(incident_journal_next_seq() >= seq_before_crash);
    assert(incident_journal_boot_epoch() == 3u);
    nv[NV_ITEM_INCIDENT_META] = stale_meta;
    incident_journal_init(100u, 0u, 0u, 0u, 0u, 0u, 0u);
    assert(incident_journal_boot_epoch() == 4u);
    assert(!(incident_journal_meta_attr[2] & INCIDENT_META_FLAG_LAST_CONTROLLED));

    /* Recovery and onset have different meanings even within one second. */
    uint32_t first = g_j.next_seq;
    incident_journal_record(200u, INCIDENT_TYPE_METER_STALL, INCIDENT_ORIGIN_METER, 0u, 0u);
    incident_journal_record(300u, INCIDENT_TYPE_METER_STALL, INCIDENT_ORIGIN_METER, 0u, 1u);
    assert(g_j.next_seq == first + 2u);

    /* Fail a full-page commit. Do not retry per tick or lose the page. */
    if (g_j.crit.active_buf[3] == INCIDENT_PAGE_RECORDS)
        incident_journal_record(400u, INCIDENT_TYPE_CONFIG_CHANGED, INCIDENT_ORIGIN_SYSTEM, 0u, 0u);
    while (g_j.crit.active_buf[3] < INCIDENT_PAGE_RECORDS - 1u)
        incident_journal_record(500u, INCIDENT_TYPE_CONFIG_CHANGED, INCIDENT_ORIGIN_SYSTEM, 0u, 0u);
    fail_pages = 1;
    incident_journal_record(600u, INCIDENT_TYPE_CONFIG_CHANGED, INCIDENT_ORIGIN_SYSTEM, 0u, 0u);
    uint8_t slot = g_j.crit.active_slot;
    incident_journal_record(700u, INCIDENT_TYPE_CONFIG_CHANGED, INCIDENT_ORIGIN_SYSTEM, 0u, 0u);
    for (unsigned t = 701; t < 2600; ++t) incident_journal_tick(t, 0u);
    assert(failures == 1u && g_j.crit.active_slot == slot && g_j.crit.dirty);
    assert(g_j.crit.active_buf[3] == INCIDENT_PAGE_RECORDS);
    assert(g_j.meta_flags & INCIDENT_META_FLAG_NV_FAULT);
    fail_pages = 0;
    incident_journal_tick(2600u, 0u);
    assert(!g_j.crit.dirty && g_j.crit.active_slot == slot);

    /* Alternating storm ends in a denied command from a different source. */
    for (unsigned k = 0; k < 6; k++)
        incident_journal_record(2700u + k, INCIDENT_TYPE_RELAY_TRANSITION,
                                INCIDENT_ORIGIN_LOCAL_BUTTON, k & 1u, 0u);
    incident_journal_record(2800u, INCIDENT_TYPE_COMMAND_DENIED,
                            INCIDENT_ORIGIN_SCHEDULE, 0u, 0u);
    incident_record_t tail;
    decode_record(g_j.trans.active_buf + INCIDENT_PAGE_HEADER_SIZE + 5 * INCIDENT_RECORD_SIZE, &tail);
    assert(tail.type == INCIDENT_TYPE_COMMAND_DENIED && tail.origin == INCIDENT_ORIGIN_SCHEDULE);
    assert(tail.flags & INCIDENT_FLAG_COALESCED);

    /* A trip just after a failed full-page commit retries now instead of being dropped. */
    while (g_j.crit.active_buf[3] != INCIDENT_PAGE_RECORDS - 1u)
        incident_journal_record(3000u, INCIDENT_TYPE_CONFIG_CHANGED, INCIDENT_ORIGIN_SYSTEM, 0u, 0u);
    fail_pages = 1;
    incident_journal_record(3010u, INCIDENT_TYPE_CONFIG_CHANGED, INCIDENT_ORIGIN_SYSTEM, 0u, 0u);
    assert(g_j.crit.dirty && g_j.crit.write_failed);
    fail_pages = 0;
    uint32_t trip_seq = g_j.next_seq;
    incident_journal_record(3100u, INCIDENT_TYPE_PROTECTION_TRIP, INCIDENT_ORIGIN_PROTECTION, 0u, 0u);
    assert(!g_j.crit.dirty && g_j.last_critical.seq == trip_seq);
    assert(g_j.last_critical.type == INCIDENT_TYPE_PROTECTION_TRIP);

    /* So does a controlled reboot inside the backoff window. */
    fail_pages = 1;
    incident_journal_record(3200u, INCIDENT_TYPE_CONFIG_CHANGED, INCIDENT_ORIGIN_SYSTEM, 0u, 0u);
    assert(g_j.crit.dirty && g_j.crit.write_failed);
    fail_pages = 0;
    assert(incident_journal_prepare_reboot(3300u, 0u));
    assert(!g_j.crit.dirty && g_j.last_critical.type == INCIDENT_TYPE_CONTROLLED_REBOOT);
    return 0;
}
'''
    _compile_and_run(tmp_path, 'journal-offline-torn', code)


def test_full_firmware_integration_hooks_and_zcl_gate(tmp_path):
    """Compile real journal + relay + schedule + HLW8012 + elec_meas + basic_cluster + gate."""
    code = r'''
#include <assert.h>
#include <string.h>
#include "base_components/incident_journal.c"
#include "base_components/relay.c"
#include "zigbee/relay_cluster.c"
#include "zigbee/relay_schedule.c"
#include "base_components/overload_protection.c"
#include "base_components/energy_measurement/hlw8012.c"
#include "zigbee/electrical_measurement_cluster.c"
#include "zigbee/zcl_write_string_gate.c"

#define RELAY_PIN 2
#define CF_PIN    1
#define CF1_PIN   3
#define SEL_PIN   4

uint8_t allow_simultaneous_latching_pulses;
static uint8_t gpio_level[16];
static uint32_t mock_now_ms = 1000u;
static uint32_t mock_cf, mock_cf1;
static hal_task_t *meter_task;
static int observing_trip;
static unsigned nv_writes;

typedef struct { uint8_t valid; uint16_t size; uint8_t bytes[260]; } nv_slot_t;
static nv_slot_t nv[128];

uint32_t hal_millis(void) { return mock_now_ms; }
hal_zigbee_network_status_t hal_zigbee_get_network_status(void) {
    return HAL_ZIGBEE_NETWORK_JOINED;
}
void hal_gpio_init(hal_gpio_pin_t pin, uint8_t is_input, hal_gpio_pull_t pull) {
    (void)pin; (void)is_input; (void)pull;
}
void hal_gpio_init_output(hal_gpio_pin_t pin, hal_gpio_pull_t pull, uint8_t v) {
    (void)pull; gpio_level[pin & 15] = v ? 1 : 0;
}
void hal_gpio_set(hal_gpio_pin_t pin) { gpio_level[pin & 15] = 1; }
void hal_gpio_clear(hal_gpio_pin_t pin) { gpio_level[pin & 15] = 0; }
hal_gpio_counter_t hal_gpio_counter_init(hal_gpio_pin_t pin,
                                         hal_gpio_counter_edge_t edge,
                                         hal_gpio_pull_t pull) {
    (void)edge; (void)pull; return (pin == CF_PIN) ? 0 : 1;
}
void hal_gpio_counter_deinit(hal_gpio_counter_t c) { (void)c; }
uint32_t hal_gpio_counter_read(hal_gpio_counter_t c) { return c == 0 ? mock_cf : mock_cf1; }
void hal_gpio_counter_reset(hal_gpio_counter_t c) { if (c == 0) mock_cf = 0; else mock_cf1 = 0; }
void hal_gpio_counter_start(hal_gpio_counter_t c) { (void)c; }
void hal_gpio_counter_stop(hal_gpio_counter_t c) { (void)c; }
void hal_tasks_init(hal_task_t *t) { (void)t; }
void hal_tasks_schedule(hal_task_t *t, uint32_t ms) { (void)ms; meter_task = t; }
void hal_tasks_unschedule(hal_task_t *t) { (void)t; }
hal_nvm_status_t hal_nvm_read(uint8_t item, uint16_t size, uint8_t *data) {
    if (item >= 128 || !nv[item].valid || nv[item].size != size) return HAL_NVM_NOT_FOUND;
    memcpy(data, nv[item].bytes, size);
    return HAL_NVM_SUCCESS;
}
hal_nvm_status_t hal_nvm_write(uint8_t item, uint16_t size, uint8_t *data) {
    /* Safety gate: protection trip MUST drive GPIO OFF before ANY NVM write (including journal!). */
    if (observing_trip) assert(gpio_level[RELAY_PIN] == 0);
    assert(item < 128 && size <= sizeof(nv[item].bytes));
    nv[item].valid = 1;
    nv[item].size = size;
    memcpy(nv[item].bytes, data, size);
    nv_writes++;
    return HAL_NVM_SUCCESS;
}
hal_nvm_status_t hal_nvm_delete(uint8_t item) {
    if (item < 128) nv[item].valid = 0;
    return HAL_NVM_SUCCESS;
}
void hal_zigbee_notify_attribute_changed(uint8_t ep, uint16_t cl, uint16_t at) {
    if (observing_trip) assert(gpio_level[RELAY_PIN] == 0);
    (void)ep; (void)cl; (void)at;
}
void led_on(led_t *led) { (void)led; }
void led_off(led_t *led) { (void)led; }

static void step_window(hlw8012_t *meter, uint32_t cf, uint32_t cf1) {
    mock_now_ms += HLW8012_SAMPLE_INTERVAL_MS;
    mock_cf = cf;
    mock_cf1 = cf1;
    meter->update_task.handler(meter->update_task.arg);
}

static bool send_time_pkt(uint32_t utc, uint32_t now_ms) {
    const uint32_t vals[] = {utc, 0x0d, 3600u, 0u, 0u, 0u};
    const uint8_t types[] = {0xe2, 0x18, 0x2b, 0x23, 0x23, 0x2b};
    uint8_t pkt[45];
    unsigned c = 0;
    for (unsigned i = 0; i < 6; i++) {
        pkt[c++] = (uint8_t)i; pkt[c++] = 0; pkt[c++] = 0; pkt[c++] = types[i];
        for (unsigned b = 0; b < (i == 1 ? 1u : 4u); b++)
            pkt[c++] = (uint8_t)(vals[i] >> (8u * b));
    }
    return relay_schedule_accept_time(pkt, (uint16_t)c, now_ms);
}

int main(void) {
    /* 1. Verify ZCL write gate allows 6-byte 0xFF15 cursor and rejects 7-byte payload. */
    hal_zigbee_attribute basic_attrs[2] = {0};
    SETUP_ATTR_FOR_TABLE(basic_attrs, 0, ZCL_ATTR_BASIC_INCIDENT_META,
                         ZCL_DATA_TYPE_OCTET_STR, ATTR_DIAGNOSTIC,
                         incident_journal_meta_attr);
    SETUP_ATTR_FOR_TABLE(basic_attrs, 1, ZCL_ATTR_BASIC_INCIDENT_PAGE,
                         ZCL_DATA_TYPE_OCTET_STR, ATTR_WRITABLE,
                         incident_journal_page_attr);
    basic_attrs[1].write_max_size = (uint16_t)(1u + INCIDENT_PAGE_CURSOR_LEN);
    hal_zigbee_cluster bcl = { .cluster_id = ZCL_CLUSTER_BASIC, .is_server = 1,
                               .attribute_count = 2, .attributes = basic_attrs };
    hal_zigbee_endpoint ep1 = { .endpoint = 1, .cluster_count = 1, .clusters = &bcl };
    uint8_t ok_write[14] = {0x00, 0x01, 0x02, 0x15, 0xff, 0x41, 6, 1, 0, 0, 0, 0, 0};
    assert(zcl_write_string_gate_allows(ok_write, 13, 1, ZCL_CLUSTER_BASIC, &ep1, 1));
    uint8_t bad_write[15] = {0x00, 0x01, 0x02, 0x15, 0xff, 0x41, 7, 1, 0, 0, 0, 0, 0, 0};
    assert(!zcl_write_string_gate_allows(bad_write, 14, 1, ZCL_CLUSTER_BASIC, &ep1, 1));

    /* 2. Init relay + schedule + meter + elec_meas + journal. */
    relay_t relay;
    zigbee_relay_cluster rcluster;
    hal_zigbee_cluster rcls[4];
    hal_zigbee_endpoint ep2;
    memset(&relay, 0, sizeof relay);
    memset(&rcluster, 0, sizeof rcluster);
    memset(&ep2, 0, sizeof ep2);
    relay.pin = RELAY_PIN; relay.on_high = 1;
    rcluster.relay = &relay;
    ep2.endpoint = RELAY_SCHEDULE_ENDPOINT;
    ep2.clusters = rcls;
    relay_cluster_add_to_endpoint(&rcluster, &ep2);

    hlw8012_t meter;
    assert(hlw8012_init(&meter, CF_PIN, CF1_PIN, SEL_PIN) == 0);
    electrical_measurement_cluster_t ecluster;
    electrical_measurement_cluster_init(&ecluster, hlw8012_as_energy_meter(&meter));
    electrical_measurement_cluster_set_protected_relay(&ecluster, &rcluster);

    incident_journal_init(mock_now_ms, 1u, 0u, 0u, rcluster.startup_mode,
                          rcluster.physical_relay_mode, 0u);

    /* 3. Empty schedule Time sync feeds incident journal WITHOUT enabling schedule holdover! */
    assert(!relay_schedule_enabled());
    assert(send_time_pkt(820540800u, mock_now_ms));
    assert(incident_journal_has_clock());
    assert(!relay_schedule_preserve_clock(mock_now_ms));

    /* 4. Direct Zigbee ON, then >30k CF saturation, then hard trip (GPIO OFF before journal NV!). */
    relay_cluster_callback(&rcluster, ZCL_CMD_ONOFF_ON, NULL, 0);
    assert(gpio_level[RELAY_PIN] == 1);
    step_window(&meter, 34567u, 9335u); /* CF rejected -> METER_SATURATED aux=34567 */
    electrical_measurement_cluster_update(&ecluster);
    assert(g_j.last_critical.type == INCIDENT_TYPE_METER_SATURATED);
    assert(g_j.last_critical.aux == 34567u);

    /* Hard power overload on the last retry -> lockout trip with GPIO OFF verified
     * inside every NVM write; the record keeps the tripped limit, not 0. */
    ecluster.overload.retry_count = OVERLOAD_MAX_RETRIES;
    uint32_t trip_seq = g_j.next_seq;
    step_window(&meter, 16000u, 34567u); /* hard CF power + rejected CF1 */
    observing_trip = 1;
    electrical_measurement_cluster_update(&ecluster);
    observing_trip = 0;
    assert(gpio_level[RELAY_PIN] == 0 && rcluster.protection_tripped == 1);
    assert(g_j.last_critical.type == INCIDENT_TYPE_METER_SATURATED);
    build_page_response(1u, INCIDENT_POOL_CRIT, trip_seq);
    incident_record_t trip;
    decode_record(incident_journal_page_attr + 9, &trip);
    assert(trip.type == INCIDENT_TYPE_PROTECTION_TRIP);
    assert((trip.aux >> 16) == OVERLOAD_HARD_POWER_W && trip.power_w >= OVERLOAD_HARD_POWER_W);
    assert((trip.aux & 0xFFu) == OVERLOAD_ALARM_LOCKED_OUT && ecluster.overload.locked_out);

    /* Local button ON denied while latched -> COMMAND_DENIED with LOCAL_BUTTON origin. */
    incident_journal_set_pending_origin(INCIDENT_ORIGIN_LOCAL_BUTTON);
    relay_cluster_on(&rcluster);
    assert(gpio_level[RELAY_PIN] == 0);

    /* 5. Advance to Current windows while OFF and inject 500 mA x 2 -> UNEXPECTED_CURRENT! */
    for (int i = 0; i < 3; i++) {
        step_window(&meter, 0u, 9335u);
        electrical_measurement_cluster_update(&ecluster);
    }
    assert(meter.data.sel_state == 0); /* Now on Current */
    step_window(&meter, 0u, 250u); /* settling skipped */
    electrical_measurement_cluster_update(&ecluster);
    step_window(&meter, 0u, 250u); /* 551 mA sample 1 */
    electrical_measurement_cluster_update(&ecluster);
    assert(g_j.last_critical.type != INCIDENT_TYPE_UNEXPECTED_CURRENT);
    step_window(&meter, 0u, 250u); /* 551 mA sample 2 -> logs UNEXPECTED_CURRENT! */
    electrical_measurement_cluster_update(&ecluster);
    assert(g_j.last_critical.type == INCIDENT_TYPE_UNEXPECTED_CURRENT);
    assert(meter_task == &meter.update_task);
    assert(nv_writes > 0u);
    return 0;
}
'''
    _compile_and_run(
        tmp_path,
        'journal-integration',
        code,
        extra_flags=(
            '-DBSEED_RELAY_SCHEDULE=1',
            '-DHLW8012_VOLTAGE_MULTIPLIER=161460',
            '-DHLW8012_CURRENT_MULTIPLIER=144679',
            '-DHLW8012_POWER_MULTIPLIER=16989',
        ),
    )
