"""Executable C regressions for the BSEED PM socket causality audit.

Compiles production relay, protection, schedule, recovery-policy and HLW8012
C modules directly against deterministic GPIO, timer and NVM test doubles on
GitHub-hosted CI.
"""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def _compile_and_run(tmp_path, name, code, extra_flags=()):
    binary = tmp_path / name
    cmd = [
        'cc', '-std=c99', '-Wall', '-Werror', '-Wno-unused-parameter',
        '-DHAL_STUB', '-DBSEED_PM_B28WRPVX=1',
        '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
        '-I', str(ROOT / 'src'),
        *extra_flags,
        '-x', 'c', '-', '-o', str(binary),
    ]
    subprocess.run(cmd, input=code, text=True, check=True)
    subprocess.run([str(binary)], check=True, timeout=10)


def test_boot_after_trip_and_lockout_matrix(tmp_path):
    """Prove exact post-reboot energization across all 3 physical modes x 4 startup modes."""
    code = r'''
#include <assert.h>
#include <string.h>
#include "base_components/relay.c"
#include "zigbee/relay_cluster.c"
#include "base_components/overload_protection.c"

#define RELAY_PIN 7
uint8_t allow_simultaneous_latching_pulses;

static uint8_t gpio_level[16];
static uint8_t first_enable_gpio;
static unsigned init_output_calls;

typedef struct {
    uint8_t valid;
    uint16_t size;
    uint8_t bytes[64];
} nv_slot_t;

static nv_slot_t nv_store[128];
static int fail_relay_nv_write;

void hal_gpio_init_output(hal_gpio_pin_t pin, hal_gpio_pull_t pull, uint8_t v) {
    (void)pull;
    gpio_level[pin & 15] = v ? 1 : 0;
    if (pin == RELAY_PIN && init_output_calls == 0)
        first_enable_gpio = gpio_level[pin & 15];
    init_output_calls++;
}
void hal_gpio_set(hal_gpio_pin_t pin) { gpio_level[pin & 15] = 1; }
void hal_gpio_clear(hal_gpio_pin_t pin) { gpio_level[pin & 15] = 0; }
void hal_tasks_init(hal_task_t *t) { (void)t; }
void hal_tasks_schedule(hal_task_t *t, uint32_t ms) { (void)t; (void)ms; }
void hal_tasks_unschedule(hal_task_t *t) { (void)t; }
hal_nvm_status_t hal_nvm_read(uint8_t item, uint16_t size, uint8_t *data) {
    if (item >= 128 || !nv_store[item].valid || nv_store[item].size != size)
        return HAL_NVM_NOT_FOUND;
    memcpy(data, nv_store[item].bytes, size);
    return HAL_NVM_SUCCESS;
}
hal_nvm_status_t hal_nvm_write(uint8_t item, uint16_t size, uint8_t *data) {
    if (fail_relay_nv_write && item == NV_ITEM_RELAY_CLUSTER_DATA(0))
        return HAL_NVM_ERROR;
    assert(item < 128 && size <= sizeof(nv_store[item].bytes));
    nv_store[item].valid = 1;
    nv_store[item].size = size;
    memcpy(nv_store[item].bytes, data, size);
    return HAL_NVM_SUCCESS;
}
hal_nvm_status_t hal_nvm_delete(uint8_t item) {
    if (item < 128) nv_store[item].valid = 0;
    return HAL_NVM_SUCCESS;
}
void hal_zigbee_notify_attribute_changed(uint8_t ep, uint16_t cl, uint16_t at) {
    (void)ep; (void)cl; (void)at;
}
void led_on(led_t *led) { (void)led; }
void led_off(led_t *led) { (void)led; }

static void run_case(uint8_t phys_mode, uint8_t startup_mode, int lose_trip_nv) {
    memset(nv_store, 0, sizeof nv_store);
    memset(gpio_level, 0, sizeof gpio_level);
    fail_relay_nv_write = 0;

    /* Pre-reboot state: relay ON persisted in NVM, then locked out by protection. */
    zigbee_relay_cluster_config cfg = {
        .on_off = 1,
        .startup_mode = startup_mode,
        .indicator_led_mode = ZCL_ONOFF_INDICATOR_MODE_SAME,
        .indicator_led_on = 1,
    };
    assert(hal_nvm_write(NV_ITEM_RELAY_CLUSTER_DATA(0), sizeof cfg,
                         (uint8_t *)&cfg) == HAL_NVM_SUCCESS);
    assert(hal_nvm_write(NV_ITEM_RELAY_PHYSICAL_MODE(0), sizeof phys_mode,
                         &phys_mode) == HAL_NVM_SUCCESS);

    relay_t relay;
    zigbee_relay_cluster cluster;
    hal_zigbee_cluster clusters[4];
    hal_zigbee_endpoint ep;
    memset(&relay, 0, sizeof relay);
    memset(&cluster, 0, sizeof cluster);
    memset(&ep, 0, sizeof ep);
    relay.pin = RELAY_PIN;
    relay.on_high = 1;
    cluster.relay = &relay;
    cluster.relay_idx = 0;
    ep.endpoint = 2;
    ep.clusters = clusters;
    init_output_calls = 0;
    first_enable_gpio = 0xff;
    relay_cluster_add_to_endpoint(&cluster, &ep);

    /* Ensure energized before trip when applicable, then trip with/without NV loss. */
    if (phys_mode == ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED) {
        relay_cluster_on(&cluster);
        assert(gpio_level[RELAY_PIN] == 1);
    }
    fail_relay_nv_write = lose_trip_nv;
    relay_cluster_protection_trip(&cluster);
    fail_relay_nv_write = 0;
    assert(gpio_level[RELAY_PIN] == 0);
    assert(cluster.protection_tripped == 1);

    /* Cold reboot: fresh RAM structs, same flash NV contents. */
    memset(&relay, 0, sizeof relay);
    memset(&cluster, 0, sizeof cluster);
    memset(&ep, 0, sizeof ep);
    memset(gpio_level, 0, sizeof gpio_level);
    relay.pin = RELAY_PIN;
    relay.on_high = 1;
    cluster.relay = &relay;
    cluster.relay_idx = 0;
    ep.endpoint = 2;
    ep.clusters = clusters;
    init_output_calls = 0;
    first_enable_gpio = 0xff;
    relay_cluster_add_to_endpoint(&cluster, &ep);

    /* Protection latch is RAM-only and resets to 0 on reboot. */
    assert(cluster.protection_tripped == 0);

    if (phys_mode == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON) {
        assert(first_enable_gpio == 1);
        assert(gpio_level[RELAY_PIN] == 1);
        assert(relay_cluster_is_physically_on(&cluster) == 1);
        return;
    }
    assert(first_enable_gpio == 0);
    if (phys_mode == ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF) {
        assert(gpio_level[RELAY_PIN] == 0);
        assert(relay_cluster_is_physically_on(&cluster) == 0);
        return;
    }

    /* ATTACHED mode depends on startup policy and persisted on_off. */
    uint8_t expected = 0;
    if (startup_mode == ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF) {
        expected = 0;
    } else if (startup_mode == ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON) {
        expected = 1;
    } else if (startup_mode == ZCL_START_UP_ONOFF_SET_ONOFF_TOGGLE) {
        /* Clean trip wrote on_off=0 -> TOGGLE flips 0->1 (re-energizes!).
         * Lost trip write left on_off=1 -> TOGGLE flips 1->0 (stays OFF). */
        expected = lose_trip_nv ? 0 : 1;
    } else if (startup_mode == ZCL_START_UP_ONOFF_SET_ONOFF_TO_PREVIOUS) {
        /* Clean trip wrote on_off=0 -> PREVIOUS keeps OFF.
         * Lost trip write left on_off=1 -> PREVIOUS re-energizes! */
        expected = lose_trip_nv ? 1 : 0;
    }
    assert(gpio_level[RELAY_PIN] == expected);
    assert(relay_cluster_is_physically_on(&cluster) == expected);
}

int main(void) {
    const uint8_t modes[] = {
        ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED,
        ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON,
        ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF,
    };
    const uint8_t startups[] = {
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON,
        ZCL_START_UP_ONOFF_SET_ONOFF_TOGGLE,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_PREVIOUS,
    };
    for (unsigned m = 0; m < sizeof modes; m++) {
        for (unsigned s = 0; s < sizeof startups; s++) {
            run_case(modes[m], startups[s], 0);
            run_case(modes[m], startups[s], 1);
        }
    }
    return 0;
}
'''
    _compile_and_run(tmp_path, 'boot-matrix', code)


def test_command_sources_and_schedule_interleaving(tmp_path):
    """Interleave local button, Zigbee On/Off, LevelCtrl, schedule, and protection."""
    code = r'''
#include <assert.h>
#include <string.h>
#include "base_components/relay.c"
#include "zigbee/relay_cluster.c"
#include "zigbee/relay_schedule.c"
#include "base_components/overload_protection.c"

#define RELAY_PIN 5
uint8_t allow_simultaneous_latching_pulses;
static uint8_t gpio_level[16];
static uint8_t sched_nv[RELAY_SCHEDULE_CAPACITY];
static int sched_nv_saved;

void hal_gpio_init_output(hal_gpio_pin_t pin, hal_gpio_pull_t pull, uint8_t v) {
    (void)pull; gpio_level[pin & 15] = v ? 1 : 0;
}
void hal_gpio_set(hal_gpio_pin_t pin) { gpio_level[pin & 15] = 1; }
void hal_gpio_clear(hal_gpio_pin_t pin) { gpio_level[pin & 15] = 0; }
void hal_tasks_init(hal_task_t *t) { (void)t; }
void hal_tasks_schedule(hal_task_t *t, uint32_t ms) { (void)t; (void)ms; }
void hal_tasks_unschedule(hal_task_t *t) { (void)t; }
hal_nvm_status_t hal_nvm_read(uint8_t item, uint16_t size, uint8_t *data) {
    if (item == NV_ITEM_RELAY_SCHEDULE && sched_nv_saved &&
        size == sizeof sched_nv) {
        memcpy(data, sched_nv, size);
        return HAL_NVM_SUCCESS;
    }
    return HAL_NVM_NOT_FOUND;
}
hal_nvm_status_t hal_nvm_write(uint8_t item, uint16_t size, uint8_t *data) {
    if (item == NV_ITEM_RELAY_SCHEDULE && size == sizeof sched_nv) {
        memcpy(sched_nv, data, size);
        sched_nv_saved = 1;
    }
    return HAL_NVM_SUCCESS;
}
hal_nvm_status_t hal_nvm_delete(uint8_t item) { (void)item; return HAL_NVM_SUCCESS; }
void hal_zigbee_notify_attribute_changed(uint8_t ep, uint16_t cl, uint16_t at) {
    (void)ep; (void)cl; (void)at;
}
void led_on(led_t *led) { (void)led; }
void led_off(led_t *led) { (void)led; }

static bool sync_time(uint32_t utc, uint32_t now_ms) {
    const uint32_t values[] = {utc, 0x0d, 0u, 0u, 0u, 0u};
    const uint8_t types[] = {0xe2, 0x18, 0x2b, 0x23, 0x23, 0x2b};
    uint8_t pkt[45];
    unsigned c = 0;
    for (unsigned i = 0; i < 6; i++) {
        pkt[c++] = (uint8_t)i;
        pkt[c++] = 0;
        pkt[c++] = 0;
        pkt[c++] = types[i];
        for (unsigned b = 0; b < (i == 1 ? 1u : 4u); b++)
            pkt[c++] = (uint8_t)(values[i] >> (8u * b));
    }
    return relay_schedule_accept_time(pkt, (uint16_t)c, now_ms);
}

int main(void) {
    relay_t relay;
    zigbee_relay_cluster cluster;
    hal_zigbee_cluster clusters[6];
    hal_zigbee_endpoint ep;
    memset(&relay, 0, sizeof relay);
    memset(&cluster, 0, sizeof cluster);
    memset(&ep, 0, sizeof ep);
    relay.pin = RELAY_PIN;
    relay.on_high = 1;
    cluster.relay = &relay;
    cluster.relay_idx = 0;
    ep.endpoint = RELAY_SCHEDULE_ENDPOINT;
    ep.clusters = clusters;
    relay_cluster_add_to_endpoint(&cluster, &ep);
    assert(gpio_level[RELAY_PIN] == 0);

    /* Configure weekly schedule: every day at 00:01 -> ON, 00:02 -> OFF. */
    uint8_t sched[] = {
        10, 1, 2,
        0x7f, 0x01, 0x00, 1,
        0x7f, 0x02, 0x00, 0,
    };
    memcpy(relay_schedule_attribute, sched, sizeof sched);
    relay_schedule_attribute_written();
    assert(relay_schedule_enabled());

    /* Sync UTC at 00:00:50 on 2026-01-01 (Zigbee epoch 2000), now_ms = 1000. */
    assert(sync_time(820540850u, 1000u));

    /* 1. Direct Zigbee ON command energizes GPIO. */
    assert(relay_cluster_callback_trampoline(RELAY_SCHEDULE_ENDPOINT,
        ZCL_CLUSTER_ON_OFF, ZCL_CMD_ONOFF_ON, NULL, 0) == HAL_ZIGBEE_CMD_PROCESSED);
    assert(gpio_level[RELAY_PIN] == 1 && relay.on == 1);

    /* 2. LevelCtrl moveToLevelWithOnOff(0) de-energizes GPIO. */
    uint8_t lvl0 = 0, lvl254 = 254;
    assert(relay_cluster_level_callback_trampoline(RELAY_SCHEDULE_ENDPOINT,
        ZCL_CLUSTER_LEVEL_CONTROL, ZCL_CMD_LEVEL_MOVE_TO_LEVEL_WITH_ON_OFF,
        &lvl0, 1) == HAL_ZIGBEE_CMD_PROCESSED);
    assert(gpio_level[RELAY_PIN] == 0 && relay.on == 0);

    /* 3. Local button toggle energizes GPIO. */
    relay_cluster_toggle(&cluster);
    assert(gpio_level[RELAY_PIN] == 1 && relay.on == 1);

    /* 4. Protection trips OFF and latches against ALL command sources. */
    relay_cluster_protection_trip(&cluster);
    assert(gpio_level[RELAY_PIN] == 0 && cluster.protection_tripped == 1);

    /* Local button toggle blocked. */
    relay_cluster_toggle(&cluster);
    assert(gpio_level[RELAY_PIN] == 0 && relay.on == 0);
    /* Direct/group Zigbee ON blocked. */
    relay_cluster_callback_trampoline(RELAY_SCHEDULE_ENDPOINT,
        ZCL_CLUSTER_ON_OFF, ZCL_CMD_ONOFF_ON, NULL, 0);
    assert(gpio_level[RELAY_PIN] == 0 && relay.on == 0);
    /* LevelCtrl ON blocked. */
    relay_cluster_level_callback_trampoline(RELAY_SCHEDULE_ENDPOINT,
        ZCL_CLUSTER_LEVEL_CONTROL, ZCL_CMD_LEVEL_MOVE_TO_LEVEL_WITH_ON_OFF,
        &lvl254, 1);
    assert(gpio_level[RELAY_PIN] == 0 && relay.on == 0);
    /* Weekly schedule 00:01 ON boundary (at now_ms = 11000) blocked while latched! */
    relay_schedule_tick(1000u);
    relay_schedule_tick(11000u);
    assert(gpio_level[RELAY_PIN] == 0 && cluster.protection_tripped == 1);

    /* 5. Explicit protection rearm restores control; schedule 00:02 OFF fires. */
    relay_cluster_protection_rearm(&cluster);
    assert(gpio_level[RELAY_PIN] == 1 && cluster.protection_tripped == 0);
    relay_schedule_tick(71000u);
    assert(gpio_level[RELAY_PIN] == 0 && relay.on == 0);
    return 0;
}
'''
    _compile_and_run(tmp_path, 'cmd-interleave', code,
                     extra_flags=('-DBSEED_RELAY_SCHEDULE=1',))


def test_six_hour_coordinator_absence_schedule_vs_unscheduled(tmp_path):
    """Prove 6+ hour offline behavior: IEEE-staggered rescue vs active-schedule holdover."""
    code = r'''
#include <assert.h>
#include <string.h>
#include "hal/router_recovery_policy.h"
#include "hal/bseed_recovery_core.h"
#include "zigbee/relay_schedule.c"

static uint8_t sched_nv[RELAY_SCHEDULE_CAPACITY];
static int sched_nv_saved;
static unsigned relay_on_calls, relay_off_calls;
static relay_t relay;
static zigbee_relay_cluster cluster = { .relay = &relay };

hal_nvm_status_t hal_nvm_read(uint8_t item, uint16_t size, uint8_t *data) {
    if (item == NV_ITEM_RELAY_SCHEDULE && sched_nv_saved &&
        size == sizeof sched_nv) {
        memcpy(data, sched_nv, size);
        return HAL_NVM_SUCCESS;
    }
    return HAL_NVM_NOT_FOUND;
}
hal_nvm_status_t hal_nvm_write(uint8_t item, uint16_t size, uint8_t *data) {
    if (item == NV_ITEM_RELAY_SCHEDULE && size == sizeof sched_nv) {
        memcpy(sched_nv, data, size);
        sched_nv_saved = 1;
    }
    return HAL_NVM_SUCCESS;
}
uint8_t relay_cluster_is_physically_on(const zigbee_relay_cluster *c) {
    return c->relay->on;
}
void relay_cluster_on(zigbee_relay_cluster *c) { relay_on_calls++; c->relay->on = 1; }
void relay_cluster_off(zigbee_relay_cluster *c) { relay_off_calls++; c->relay->on = 0; }

static bool sync_time(uint32_t utc, uint32_t now_ms) {
    const uint32_t values[] = {utc, 0x0d, 0u, 0u, 0u, 0u};
    const uint8_t types[] = {0xe2, 0x18, 0x2b, 0x23, 0x23, 0x2b};
    uint8_t pkt[45];
    unsigned c = 0;
    for (unsigned i = 0; i < 6; i++) {
        pkt[c++] = (uint8_t)i;
        pkt[c++] = 0;
        pkt[c++] = 0;
        pkt[c++] = types[i];
        for (unsigned b = 0; b < (i == 1 ? 1u : 4u); b++)
            pkt[c++] = (uint8_t)(values[i] >> (8u * b));
    }
    return relay_schedule_accept_time(pkt, (uint16_t)c, now_ms);
}

int main(void) {
    /* 1. Unscheduled socket: relay_schedule_preserve_clock is false, and
     * joined rescue becomes eligible after 3h+ isolated outage with IEEE stagger. */
    relay_schedule_init(&cluster);
    assert(!relay_schedule_preserve_clock(1000u));

    const uint8_t ieee_a[8] = {0xa4, 0xc1, 0x38, 0x00, 0x00, 0x00, 0x01, 0x01};
    const uint8_t ieee_b[8] = {0xa4, 0xc1, 0x38, 0x00, 0x00, 0x00, 0x01, 0x02};
    uint32_t stagger_a = bseed_recovery_action_stagger_ms(
        ieee_a, 0x52455343u, 15u * 60u * 1000u);
    uint32_t stagger_b = bseed_recovery_action_stagger_ms(
        ieee_b, 0x52455343u, 15u * 60u * 1000u);
    /* Adjacent serial IEEEs spread across the 15-minute rescue window. */
    assert(stagger_a != stagger_b);

    uint32_t six_hours_ms = 6u * 60u * 60u * 1000u;
    uint32_t rescue_after = 3u * 60u * 60u * 1000u + stagger_a;
    uint32_t inbound_grace = 60u * 60u * 1000u;
    assert(bseed_router_joined_rescue_eligible(
        false, false, 3, 2, six_hours_ms, 0u, 0u,
        rescue_after, inbound_grace, true));

    /* 2. Scheduled socket: holdover preserves clock for 18h across 6h+ outage. */
    uint8_t sched[] = { 6, 1, 1, 0x7f, 0x05, 0x00, 1 };
    memcpy(relay_schedule_attribute, sched, sizeof sched);
    relay_schedule_attribute_written();
    assert(sync_time(820540800u, 1000u));
    relay_schedule_tick(1000u);
    assert(relay_schedule_preserve_clock(1000u + six_hours_ms));

    /* 3. Client recovery backoff remains bounded and non-exhausting over 7h. */
    bseed_recovery_core_t core;
    uint32_t now = 1000u;
    bseed_recovery_init(&core, ieee_a, now, true);
    uint32_t seven_hours_end = now + 7u * 60u * 60u * 1000u;
    unsigned attempts = 0;
    while (now < seven_hours_end) {
        now += core.delay_ms;
        assert(bseed_recovery_claim(&core, now, true));
        bseed_recovery_finish(&core, core.generation, now, false);
        assert(core.delay_ms <= 300000u);
        attempts++;
    }
    assert(attempts >= 80u);
    return 0;
}
'''
    _compile_and_run(tmp_path, 'offline-6h', code,
                     extra_flags=('-DBSEED_RELAY_SCHEDULE=1',))


def test_hlw8012_overflow_stale_current_and_rollover(tmp_path):
    """Prove HLW8012 overflow saturation, stale-CF1 reconnect guard, and now_ms==0 fix."""
    code = r'''
#include <assert.h>
#include <string.h>
#include "base_components/relay.c"
#include "zigbee/relay_cluster.c"
#include "base_components/overload_protection.c"
#include "base_components/energy_measurement/hlw8012.c"
#include "zigbee/electrical_measurement_cluster.c"

#define RELAY_PIN 2
#define CF_PIN    1
#define CF1_PIN   3
#define SEL_PIN   4

uint8_t allow_simultaneous_latching_pulses;
static uint8_t gpio_level[16];
static uint32_t mock_now_ms;
static uint32_t mock_cf_pulses;
static uint32_t mock_cf1_pulses;
static hal_task_t *scheduled_task;

uint32_t hal_millis(void) { return mock_now_ms; }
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
    (void)edge; (void)pull;
    return (pin == CF_PIN) ? 0 : 1;
}
void hal_gpio_counter_deinit(hal_gpio_counter_t c) { (void)c; }
uint32_t hal_gpio_counter_read(hal_gpio_counter_t c) {
    return c == 0 ? mock_cf_pulses : mock_cf1_pulses;
}
void hal_gpio_counter_reset(hal_gpio_counter_t c) {
    if (c == 0) mock_cf_pulses = 0; else mock_cf1_pulses = 0;
}
void hal_gpio_counter_start(hal_gpio_counter_t c) { (void)c; }
void hal_gpio_counter_stop(hal_gpio_counter_t c) { (void)c; }

void hal_tasks_init(hal_task_t *t) { (void)t; }
void hal_tasks_schedule(hal_task_t *t, uint32_t ms) {
    (void)ms;
    scheduled_task = t;
}
void hal_tasks_unschedule(hal_task_t *t) { (void)t; }
hal_nvm_status_t hal_nvm_read(uint8_t item, uint16_t size, uint8_t *data) {
    (void)item; (void)size; (void)data; return HAL_NVM_NOT_FOUND;
}
hal_nvm_status_t hal_nvm_write(uint8_t item, uint16_t size, uint8_t *data) {
    (void)item; (void)size; (void)data; return HAL_NVM_SUCCESS;
}
hal_nvm_status_t hal_nvm_delete(uint8_t item) { (void)item; return HAL_NVM_SUCCESS; }
void hal_zigbee_notify_attribute_changed(uint8_t ep, uint16_t cl, uint16_t at) {
    (void)ep; (void)cl; (void)at;
}
void led_on(led_t *led) { (void)led; }
void led_off(led_t *led) { (void)led; }

static void step_window(hlw8012_t *meter, uint32_t cf, uint32_t cf1) {
    mock_now_ms += HLW8012_SAMPLE_INTERVAL_MS;
    mock_cf_pulses = cf;
    mock_cf1_pulses = cf1;
    assert(scheduled_task == &meter->update_task);
    meter->update_task.handler(meter->update_task.arg);
}

int main(void) {
    /* Part A: overload_protection_check now_ms == 0 rollover boundary. */
    overload_protection_t op;
    overload_protection_init(&op);
    assert(overload_protection_check(&op, 0u, 23000, 500, 2600, 1,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF) == OVERLOAD_ACTION_NONE);
    assert(op.alarm == OVERLOAD_ALARM_POWER && !op.tripped);
    assert(overload_protection_check(&op, 30000u, 23000, 500, 2600, 1,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF) == OVERLOAD_ACTION_NONE);
    assert(overload_protection_check(&op, 30001u, 23000, 500, 2600, 1,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF) == OVERLOAD_ACTION_TURN_OFF);

    /* Wrap across UINT32_MAX -> 0 during soft overload delay. */
    overload_protection_init(&op);
    assert(overload_protection_check(&op, UINT32_MAX - 999u, 23000, 500, 2600, 1,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF) == OVERLOAD_ACTION_NONE);
    assert(overload_protection_check(&op, 28999u, 23000, 500, 2600, 1,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF) == OVERLOAD_ACTION_NONE);
    assert(overload_protection_check(&op, 29000u, 23000, 500, 2600, 1,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF) == OVERLOAD_ACTION_TURN_OFF);

    /* retry forgiveness must not instantaneously forgive at now_ms == 0. */
    overload_protection_init(&op);
    op.retry_count = 2;
    assert(overload_protection_check(&op, 0u, 23000, 100, 100, 1,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON) == OVERLOAD_ACTION_NONE);
    assert(op.retry_count == 2);
    assert(overload_protection_check(&op, 0u, 23000, 100, 100, 1,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON) == OVERLOAD_ACTION_NONE);
    assert(op.retry_count == 2);
    assert(overload_protection_check(&op, OVERLOAD_RETRY_FORGIVE_MS + 1u,
        23000, 100, 100, 1,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON) == OVERLOAD_ACTION_NONE);
    assert(op.retry_count == 0);

    /* trip_delay_s == 0 still trips immediately even at now_ms == 0. */
    overload_protection_init(&op);
    op.cfg.trip_delay_s = 0;
    assert(overload_protection_check(&op, 0u, 23000, 500, 2600, 1,
        ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF) == OVERLOAD_ACTION_TURN_OFF);

    /* Part B: HLW8012 SEL settling, >30k rejection, uint32_t overflow saturation. */
    hlw8012_t meter;
    mock_now_ms = 1000u;
    assert(hlw8012_init(&meter, CF_PIN, CF1_PIN, SEL_PIN) == 0);
    /* BSEED PM board has SEL normal (sel_state=1 => voltage, 0 => current). */
    assert(meter.data.sel_state == 1);

    /* Cycle 0 (settling): CF1 ignored, voltage stays 0, voltage_fresh stays 0. */
    step_window(&meter, 100, 9335);
    assert(meter.data.voltage == 0 && meter.data.voltage_fresh == 0);

    /* Cycle 1: normal voltage ~23000 cV. */
    step_window(&meter, 100, 9335);
    assert(meter.data.voltage > 22900 && meter.data.voltage < 23100);
    assert(meter.data.voltage_fresh == 1);
    assert(meter.data.voltage_sample_ms == mock_now_ms);

    /* Cycle 2: voltage uint32_t overflow boundary (26601 * 161460 > 2^32).
     * Must saturate to 65535 cV, never wrap to 0 cV! */
    step_window(&meter, 100, 26601);
    assert(meter.data.voltage == UINT16_MAX);

    /* Cycle 3: >30000 pulses rejected -> 0 measured, raw preserved in *_rejected. */
    step_window(&meter, 30001, 45000);
    assert(meter.data.power == 0 && meter.data.cf_rejected == 30001u);
    assert(meter.data.voltage == 0 && meter.data.cf1_rejected == 45000u);

    /* Cycle 4: completes 5 voltage windows, toggles SEL -> 0 (current). */
    step_window(&meter, 100, 9335);
    assert(meter.data.sel_state == 0 && meter.cycle_count == 0);

    /* Cycle 0 on current (settling): ignored. */
    step_window(&meter, 100, 8000);
    assert(meter.data.current == 0 && meter.data.current_fresh == 0);

    /* Cycle 1 on current: uint32_t overflow boundary (29687 * 144679 > 2^32).
     * Must saturate to 65535 mA, never wrap to 1 mA! */
    step_window(&meter, 100, 29687);
    assert(meter.data.current == UINT16_MAX && meter.data.current_fresh == 1);

    /* 4x calibrated current multiplier (578716) at 7422 pulses also saturates. */
    hlw8012_set_calibration(&meter, 161460u, 578716u, 16989u);
    step_window(&meter, 100, 7422);
    assert(meter.data.current == UINT16_MAX);
    hlw8012_set_calibration(&meter, 161460u, 144679u, 16989u);

    /* get_instant_power overflow guard on huge partial count (1000000 * 5000 > 2^32). */
    mock_now_ms += 2000u;
    mock_cf_pulses = 1000000u;
    int32_t inst_p = energy_meter_get_instant_power(hlw8012_as_energy_meter(&meter));
    assert(inst_p >= OVERLOAD_HARD_POWER_W);
    mock_cf_pulses = 0;

    /* Part C: Stale CF1 current across short reconnect_delay_s = 5. */
    relay_t relay;
    zigbee_relay_cluster rcluster;
    electrical_measurement_cluster_t ecluster;
    memset(&relay, 0, sizeof relay);
    memset(&rcluster, 0, sizeof rcluster);
    relay.pin = RELAY_PIN;
    relay.on_high = 1;
    relay_init(&relay, 1);
    relay.on = 1;
    rcluster.relay = &relay;
    rcluster.physical_relay_mode = ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED;
    rcluster.startup_mode = ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON;
    electrical_measurement_cluster_init(&ecluster, hlw8012_as_energy_meter(&meter));
    electrical_measurement_cluster_set_protected_relay(&ecluster, &rcluster);
    ecluster.overload.cfg.reconnect_delay_s = 5;

    /* Advance to the last current window (cycle_count == 4), inject 18 A
     * (8156 pulses -> ~18003 mA) so SEL flips to Voltage right on this window. */
    mock_now_ms = meter.data.last_sample_time;
    step_window(&meter, 100, 500);   /* cycle 3 -> 4 */
    step_window(&meter, 100, 8156);  /* cycle 4 -> 5 -> toggles SEL to Voltage */
    assert(meter.data.sel_state == 1 && meter.data.current >= 18000u);

    /* Protection trips on hard current right after SEL toggled to Voltage. */
    electrical_measurement_cluster_update(&ecluster);
    assert(gpio_level[RELAY_PIN] == 0 && rcluster.protection_tripped == 1);
    assert(ecluster.current_dirty_from_trip == 1);
    /* OFF-state rms_current is NOT artificially zeroed. */
    assert(ecluster.rms_current >= 18000u);

    /* Fault clears (0 pulses). Voltage settling window runs at +5s. */
    step_window(&meter, 0, 9335);
    mock_now_ms += 100u;
    /* Reconnect delay (5s) elapsed: rearm energizes relay. */
    electrical_measurement_cluster_update(&ecluster);
    assert(gpio_level[RELAY_PIN] == 1 && rcluster.protection_tripped == 0);
    assert(ecluster.overload.retry_count == 1);

    /* Next ticks during Voltage cycle MUST NOT falsely re-trip on stale 18 A! */
    for (int w = 0; w < 4; w++) {
        mock_now_ms = meter.data.last_sample_time;
        step_window(&meter, 0, 9335);
        electrical_measurement_cluster_update(&ecluster);
        assert(gpio_level[RELAY_PIN] == 1 && rcluster.protection_tripped == 0);
        assert(ecluster.overload.retry_count == 1);
    }
    /* Now SEL toggled back to Current; settling window (cycle 0), then fresh 0 mA! */
    assert(meter.data.sel_state == 0);
    step_window(&meter, 0, 0); /* settling */
    step_window(&meter, 0, 0); /* fresh current = 0 mA */
    electrical_measurement_cluster_update(&ecluster);
    assert(ecluster.current_dirty_from_trip == 0);
    assert(gpio_level[RELAY_PIN] == 1 && ecluster.rms_current == 0);

    /* Meanwhile, a REAL persistent active overload after rearm still trips via CF
     * instant power within 1 second even while current_dirty_from_trip == 1! */
    step_window(&meter, 0, 500);
    step_window(&meter, 0, 500);
    step_window(&meter, 0, 8156); /* cycle 4 -> SEL flips to Voltage */
    assert(meter.data.sel_state == 1);
    electrical_measurement_cluster_update(&ecluster);
    assert(gpio_level[RELAY_PIN] == 0 && ecluster.current_dirty_from_trip == 1);
    step_window(&meter, 0, 9335);
    mock_now_ms += 100u;
    electrical_measurement_cluster_update(&ecluster);
    assert(gpio_level[RELAY_PIN] == 1 && ecluster.current_dirty_from_trip == 1);
    /* Inject 4000 W equivalent partial CF pulses over 1.2s (> 1000ms threshold). */
    mock_now_ms += 1200u;
    mock_cf_pulses = 4000u;
    electrical_measurement_cluster_update(&ecluster);
    assert(gpio_level[RELAY_PIN] == 0 && rcluster.protection_tripped == 1);

    /* Writing 0 to the alarm resets the trip and leaves the relay OFF. Any
     * other value is ignored and the real alarm is shown again. */
    g_elec_cluster = &ecluster;
    ecluster.overload_alarm = OVERLOAD_ALARM_VOLTAGE_LOW;
    electrical_measurement_cluster_callback_attr_write_trampoline(
        ecluster.endpoint, ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_ALARM);
    assert(rcluster.protection_tripped && ecluster.overload.tripped);
    assert(ecluster.overload_alarm == (uint8_t)ecluster.overload.alarm);
    ecluster.overload.locked_out = 1;
    ecluster.overload.retry_count = OVERLOAD_MAX_RETRIES;
    ecluster.overload_alarm = OVERLOAD_ALARM_NONE;
    electrical_measurement_cluster_callback_attr_write_trampoline(
        ecluster.endpoint, ZCL_ATTR_ELEC_MEAS_CUST_OVERLOAD_ALARM);
    assert(!rcluster.protection_tripped && !ecluster.overload.tripped);
    assert(!ecluster.overload.locked_out && !ecluster.overload.retry_count);
    assert(ecluster.overload_alarm == OVERLOAD_ALARM_NONE);
    assert(ecluster.overload.cfg.reconnect_delay_s == 5);
    assert(relay.on == 0 && gpio_level[RELAY_PIN] == 0);
    relay_cluster_on(&rcluster);
    assert(gpio_level[RELAY_PIN] == 1);
    return 0;
}
'''
    _compile_and_run(
        tmp_path,
        'hlw8012-audit',
        code,
        extra_flags=(
            '-DHLW8012_VOLTAGE_MULTIPLIER=161460',
            '-DHLW8012_CURRENT_MULTIPLIER=144679',
            '-DHLW8012_POWER_MULTIPLIER=16989',
        ),
    )
