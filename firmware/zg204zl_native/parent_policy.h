#ifndef ZG204ZL_PARENT_POLICY_H
#define ZG204ZL_PARENT_POLICY_H

#include "link_policy.h"

#define ZG_PARENT_UNKNOWN UINT16_MAX
#define ZG_PARENT_SAMPLE_MS 1800000u
#define ZG_PARENT_POLL_WINDOW_MS 3600000u
#define ZG_PARENT_LIGHT_WINDOW_MS 86400000u
#define ZG_PARENT_MIN_BATTERY_MV 2600u
#define ZG_PARENT_BATTERY_AGE_MS 120000u

typedef struct {
    uint32_t first_ms;
    uint8_t count;
    uint8_t reserved[3];
} zg_parent_window_t;

typedef struct {
    /* TC32 byte loads have a short immediate offset. Put frequently used
     * counters and flags first and leave the larger loss history at the end. */
    uint16_t address;
    uint8_t average, samples, changes, poll_since_loss, attempts;
    bool outage, manual;
    uint8_t alignment_pad[3];
    zg_parent_window_t poll, light;
    uint32_t first_sample_ms, last_sample_ms, change_ms;
    bseed_parent_policy_t losses;
} __attribute__((aligned(4))) zg_parent_policy_t;

typedef char zg_parent_time_alignment[(__builtin_offsetof(zg_parent_policy_t, losses) % 4 == 0 &&
                                      __builtin_offsetof(zg_parent_policy_t, first_sample_ms) % 4 == 0) ? 1 : -1];

static inline void zg_parent_increment(uint8_t *count) {
    if (*count != UINT8_MAX) ++*count;
}

static inline uint8_t zg_parent_count(const zg_parent_window_t *window,
                                      uint32_t now, uint32_t length) {
    return now - window->first_ms < length ? window->count : 0;
}

static __attribute__((noinline)) bool zg_parent_note(zg_parent_window_t *window, uint32_t now,
                                                    uint32_t length) {
    bool reset = now - window->first_ms >= length;
    if (reset || !window->count) {
        window->first_ms = now;
        window->count = 0;
    }
    zg_parent_increment(&window->count);
    return reset;
}

static inline void zg_parent_poll_failure(zg_parent_policy_t *p, uint32_t now) {
    if (zg_parent_note(&p->poll, now, ZG_PARENT_POLL_WINDOW_MS))
        p->poll_since_loss = 0;
    zg_parent_increment(&p->poll_since_loss);
}

static inline bool zg_parent_fresh(const zg_parent_policy_t *p, uint32_t now) {
    return p->samples && now - p->last_sample_ms < ZG_PARENT_SAMPLE_MS;
}

static inline void zg_parent_sample(zg_parent_policy_t *p, uint8_t sample, uint32_t now) {
    if (!p->samples) p->first_sample_ms = now;
    p->average = p->samples ? (3u * p->average + sample) / 4u : sample;
    p->last_sample_ms = now;
    zg_parent_increment(&p->samples);
}

static inline bool zg_parent_poor(const zg_parent_policy_t *p, uint32_t now) {
    return (p->samples >= 4 && p->average <= 60 &&
            p->last_sample_ms - p->first_sample_ms >= ZG_PARENT_SAMPLE_MS &&
            now - p->last_sample_ms <= ZG_PARENT_SAMPLE_MS) ||
           (p->poll_since_loss >= 3 && zg_parent_count(&p->poll, now, ZG_PARENT_POLL_WINDOW_MS)) ||
           zg_parent_count(&p->light, now, ZG_PARENT_LIGHT_WINDOW_MS) >= 2;
}

static inline bool zg_parent_battery_ok(uint16_t mv, uint32_t age) {
    return mv >= ZG_PARENT_MIN_BATTERY_MV && age <= ZG_PARENT_BATTERY_AGE_MS;
}

static inline bool zg_parent_prefer(zg_parent_policy_t *p, uint8_t cost, uint32_t now) {
    return bseed_parent_policy_prefer_previous(&p->losses, now) &&
           bseed_parent_previous_good(cost);
}

static inline uint8_t zg_parent_floor(bool prefer, uint8_t attempts) {
    if (prefer || attempts >= 2) return BSEED_PARENT_FLOOR_DEFAULT;
    return attempts ? BSEED_PARENT_FLOOR_MEDIUM : BSEED_PARENT_FLOOR_STRONG;
}

#endif
