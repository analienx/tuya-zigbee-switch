#include "relay_schedule.h"
#include "device_config/nvm_items.h"
#include "hal/nvm.h"
#include "consts.h"
#ifdef BSEED_INCIDENT_JOURNAL
#include "base_components/incident_journal.h"
#include "hal/timer.h"
#endif

#include <string.h>

#define ENTRY_SIZE         4u
#define MAX_ENTRIES        8u
#define HEADER_SIZE        3u
#define SECONDS_PER_DAY    86400u
#define MINUTES_PER_DAY    1440u
#define HOLDOVER_MS        (18u * 60u * 60u * 1000u)

uint8_t        relay_schedule_attribute[RELAY_SCHEDULE_CAPACITY];
static uint8_t active[RELAY_SCHEDULE_CAPACITY] = { 2, 1, 0 };
static zigbee_relay_cluster *target;

static struct {
    uint32_t utc;
    uint32_t synced_ms;
    int32_t  zone;
    uint32_t dst_start;
    uint32_t dst_end;
    int32_t  dst_shift;
    bool     valid;
} clock_sample;

static struct {
    uint32_t offset_ms;
    uint32_t wall_minute;
    uint8_t  action;
    bool     planned;
} next_event;
static uint32_t last_handled_wall_minute;
static bool     schedule_changed;
static bool     sync_requested;
uint32_t        relay_schedule_holdover;

static uint16_t read16(const uint8_t *data) {
    return (uint16_t)data[0] | ((uint16_t)data[1] << 8);
}

static uint32_t read32(const uint8_t *data) {
    return (uint32_t)read16(data) | ((uint32_t)read16(data + 2) << 16);
}

static bool validate_and_sort(uint8_t *record) {
    uint8_t count = record[2];

    if (record[1] != 1 || count > MAX_ENTRIES ||
        record[0] != 2u + ENTRY_SIZE * count)
        return false;

    for (uint8_t i = 0; i < count; i++) {
        uint8_t *entry  = record + HEADER_SIZE + i * ENTRY_SIZE;
        uint16_t minute = read16(entry + 1);
        if (!entry[0] || (entry[0] & 0x80) || minute >= MINUTES_PER_DAY ||
            entry[3] > 1)
            return false;

        for (uint8_t j = 0; j < i; j++) {
            const uint8_t *other = record + HEADER_SIZE + j * ENTRY_SIZE;
            if ((entry[0] & other[0]) && minute == read16(other + 1))
                return false;
        }

        /* Insertion sort by minute and then weekday mask. A tie is invalid. */
        while (entry != record + HEADER_SIZE) {
            uint8_t *previous        = entry - ENTRY_SIZE;
            uint16_t previous_minute = read16(previous + 1);
            if (previous_minute < minute ||
                (previous_minute == minute && previous[0] < entry[0]))
                break;
            uint8_t swap[ENTRY_SIZE];
            memcpy(swap, previous, ENTRY_SIZE);
            memcpy(previous, entry, ENTRY_SIZE);
            memcpy(entry, swap, ENTRY_SIZE);
            entry = previous;
        }
    }

    size_t used = HEADER_SIZE + ENTRY_SIZE * count;
    memset(record + used, 0, RELAY_SCHEDULE_CAPACITY - used);
    return true;
}

static int32_t offset_at(uint32_t utc) {
    int32_t offset = clock_sample.zone;

    if (utc >= clock_sample.dst_start && utc <= clock_sample.dst_end)
        offset += clock_sample.dst_shift;
    return offset;
}

/* Return the earlier UTC instant on a folded local minute or zero in a gap.
 * Test the mapping in both directions so an offset transition cannot create
 * a nonexistent or second occurrence. */
static uint32_t first_utc_for_wall(uint32_t wall) {
    uint32_t standard         = wall - (uint32_t)clock_sample.zone;
    uint32_t daylight         = standard - (uint32_t)clock_sample.dst_shift;
    bool     standard_matches = standard + (uint32_t)offset_at(standard) == wall;
    bool     daylight_matches = daylight + (uint32_t)offset_at(daylight) == wall;

    if (standard_matches && (!daylight_matches || standard <= daylight))
        return standard;

    return daylight_matches ? daylight : 0;
}

static void plan_next(uint32_t now, bool include_boundary) {
    next_event.planned = false;
    uint32_t age = now - clock_sample.synced_ms;
    if (!active[2] || !clock_sample.valid || age >= HOLDOVER_MS)
        return;

    uint32_t utc = clock_sample.utc + age / 1000u;
    uint32_t day = (utc + (uint32_t)offset_at(utc)) / SECONDS_PER_DAY;

    /* An 18-hour window can touch two local midnights on a spring-forward
     * day. Search those dates only. The Zigbee epoch was a Saturday. */
    for (uint8_t date = 0; date < 3; date++, day++) {
        uint8_t weekday = (uint8_t)(1u << ((day + 5u) % 7u));
        for (uint8_t i = 0; i < active[2]; i++) {
            const uint8_t *entry = active + HEADER_SIZE + i * ENTRY_SIZE;
            if (!(entry[0] & weekday))
                continue;
            uint32_t wall_minute = day * MINUTES_PER_DAY + read16(entry + 1);
            if (wall_minute <= last_handled_wall_minute)
                continue;
            uint32_t occurrence = first_utc_for_wall(wall_minute * 60u);
            if (occurrence < utc || (occurrence == utc && !include_boundary))
                continue;
            uint32_t delta = occurrence - clock_sample.utc;
            if (delta >= HOLDOVER_MS / 1000u)
                continue;
            uint32_t offset_ms = delta * 1000u;
            if (!next_event.planned || offset_ms < next_event.offset_ms) {
                next_event.planned     = true;
                next_event.offset_ms   = offset_ms;
                next_event.wall_minute = wall_minute;
                next_event.action      = entry[3];
            }
        }
    }
}

void relay_schedule_init(zigbee_relay_cluster *cluster) {
    uint8_t stored[RELAY_SCHEDULE_CAPACITY];

    target                   = cluster;
    clock_sample.valid       = false;
    next_event.planned       = false;
    relay_schedule_holdover  = 64801u;
    sync_requested           = false;
    last_handled_wall_minute = 0;
    schedule_changed         = false;
    memset(active, 0, sizeof(active));
    active[0] = 2;
    active[1] = 1;
    if (hal_nvm_read(NV_ITEM_RELAY_SCHEDULE, sizeof(stored), stored) ==
        HAL_NVM_SUCCESS && validate_and_sort(stored))
        memcpy(active, stored, sizeof(active));
    memcpy(relay_schedule_attribute, active, sizeof(active));
}

void relay_schedule_attribute_written(void) {
    if (validate_and_sort(relay_schedule_attribute) &&
        memcmp(active, relay_schedule_attribute, sizeof(active))) {
        uint8_t verified[RELAY_SCHEDULE_CAPACITY];
        if (hal_nvm_write(NV_ITEM_RELAY_SCHEDULE, sizeof(active),
                          relay_schedule_attribute) == HAL_NVM_SUCCESS &&
            hal_nvm_read(NV_ITEM_RELAY_SCHEDULE, sizeof(verified), verified) ==
            HAL_NVM_SUCCESS &&
            memcmp(verified, relay_schedule_attribute, sizeof(verified)) == 0) {
            memcpy(active, verified, sizeof(active));
            next_event.planned = false;
            schedule_changed   = true;
            sync_requested     = active[2] != 0;
            if (!active[2]) {
                clock_sample.valid       = false;
                last_handled_wall_minute = 0;
                relay_schedule_holdover  = 64801u;
            }
#ifdef BSEED_INCIDENT_JOURNAL
            uint8_t rs = target && target->relay
                         ? incident_pack_relay_state(
                             target->relay->on,
                             relay_cluster_is_physically_on(target),
                             target->protection_tripped, 0u,
                             target->physical_relay_mode)
                         : 0u;
            incident_journal_record(
                hal_millis(), INCIDENT_TYPE_CONFIG_CHANGED,
                INCIDENT_ORIGIN_ZIGBEE_ATTR, rs,
                (0x06u << 24) | (0x05u << 16) | (uint32_t)active[2]);
#endif
        }
    }
    memcpy(relay_schedule_attribute, active, sizeof(active));
}

bool relay_schedule_enabled(void) {
    return target && active[2] != 0;
}

bool relay_schedule_take_sync_request(void) {
    bool requested = sync_requested;

    sync_requested = false;
    return requested;
}

bool relay_schedule_preserve_clock(uint32_t now) {
    return clock_sample.valid && now - clock_sample.synced_ms < HOLDOVER_MS &&
           next_event.planned &&
           target->physical_relay_mode == ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED &&
           !target->protection_tripped;
}

bool relay_schedule_accept_time(const uint8_t *payload, uint16_t length,
                                uint32_t now) {
    static const uint8_t types[]   = { 0xe2, 0x18, 0x2b, 0x23, 0x23, 0x2b };
    uint32_t             fields[6] = { 0 };
    uint8_t seen    = 0;
    uint8_t present = 0;
    bool    enabled = relay_schedule_enabled();

#ifndef BSEED_INCIDENT_JOURNAL
    if (!enabled)
        return false;
#endif

    while (length >= 3) {
        uint16_t id = read16(payload);
        if (id >= sizeof(types) || (seen & (1u << id)))
            return false;

        seen |= (uint8_t)(1u << id);
        uint16_t size = 3;
        if (payload[2] == 0) {
            size = id == 1 ? 5u : 8u;
            if (length < size || payload[3] != types[id])
                return false;

            fields[id] = id == 1 ? payload[4] : read32(payload + 4);
            present   |= (uint8_t)(1u << id);
        } else if (id < 3 || payload[2] != 0x86) {
            return false;
        }
        payload += size;
        length  -= size;
    }
    if (length || (present != 7 && present != 0x3f) || !(fields[1] & 3u) ||
        fields[0] < 820540800u || fields[0] > UINT32_MAX - 345600u)
        return false;

    int32_t zone  = (int32_t)fields[2];
    int32_t shift = (int32_t)fields[5];
    if (zone < -50400 || zone > 50400 || shift < -7200 || shift > 7200)
        return false;

    if (fields[3] == UINT32_MAX && fields[4] == UINT32_MAX && !shift) {
        fields[3] = 0;
        fields[4] = 0;
    } else if (fields[3] == UINT32_MAX || fields[4] == UINT32_MAX ||
               (shift && fields[3] >= fields[4]) || fields[3] > fields[4]) {
        return false;
    }

#ifdef BSEED_INCIDENT_JOURNAL
    {
        int32_t eff_zone = zone;
        if (shift != 0 && fields[0] >= fields[3] && fields[0] < fields[4]) {
            eff_zone += shift;
        }
        uint8_t rs = target && target->relay
                     ? incident_pack_relay_state(
                         target->relay->on,
                         relay_cluster_is_physically_on(target),
                         target->protection_tripped, 0u,
                         target->physical_relay_mode)
                     : 0u;
        incident_journal_set_time_anchor(now, fields[0],
                                         (int16_t)(eff_zone / 60), rs);
    }
    if (!enabled)
        return true;
#endif

    /* Let an occurrence already due run from the main loop, after protection.
     * Its existing clock is still valid, and the next refresh will retry. */
    uint32_t age = now - clock_sample.synced_ms;
    if (clock_sample.valid && age < HOLDOVER_MS && next_event.planned &&
        age >= next_event.offset_ms)
        return false;

    /* Compare UTC to distinguish a clock correction from a natural DST fold.
     * Retain the high-water mark for small corrections on the same timeline. */
    if (clock_sample.valid &&
        (fields[0] + 300u < clock_sample.utc + age / 1000u ||
         zone != clock_sample.zone || shift != clock_sample.dst_shift))
        last_handled_wall_minute = 0;

    relay_schedule_holdover = HOLDOVER_MS / 1000u;
    clock_sample.utc        = fields[0];
    clock_sample.synced_ms  = now;
    clock_sample.zone       = zone;
    clock_sample.dst_start  = fields[3];
    clock_sample.dst_end    = fields[4];
    clock_sample.dst_shift  = shift;
    clock_sample.valid      = true;
    schedule_changed        = false;
    plan_next(now, false);
    return true;
}

void relay_schedule_tick(uint32_t now) {
    if (!clock_sample.valid)
        return;

    if (schedule_changed) {
        schedule_changed = false;
        plan_next(now, true);
    }
    uint32_t age = now - clock_sample.synced_ms;
    if (age >= HOLDOVER_MS) {
        clock_sample.valid       = false;
        next_event.planned       = false;
        last_handled_wall_minute = 0;
        relay_schedule_holdover  = 0;
        return;
    }
    relay_schedule_holdover = (HOLDOVER_MS - age + 999u) / 1000u;
    if (!next_event.planned)
        return;

    if (age < next_event.offset_ms)
        return;

    last_handled_wall_minute = next_event.wall_minute;
    if (target->physical_relay_mode == ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED &&
        !target->protection_tripped) {
        bool on = relay_cluster_is_physically_on(target);
        if (next_event.action && !on) {
#ifdef BSEED_INCIDENT_JOURNAL
            incident_journal_set_pending_origin(INCIDENT_ORIGIN_SCHEDULE);
#endif
            relay_cluster_on(target);
        } else if (!next_event.action && on) {
#ifdef BSEED_INCIDENT_JOURNAL
            incident_journal_set_pending_origin(INCIDENT_ORIGIN_SCHEDULE);
#endif
            relay_cluster_off(target);
        }
    }
    plan_next(now, false);
}
