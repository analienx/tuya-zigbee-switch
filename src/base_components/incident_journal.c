#include "incident_journal.h"
#include "device_config/nvm_items.h"
#include "hal/nvm.h"
#include <string.h>

#define TRANS_COALESCE_WINDOW_MS       30000u
#define TRANS_FLUSH_INTERVAL_MS        10000u
#define CRIT_STORM_COALESCE_MS         10000u
#define SUMMARY_INTERVAL_DS            432000u /* 12 hours in 0.1 s ticks */
#define TIME_ANCHOR_LOG_INTERVAL_DS    864000u /* 24 hours in 0.1 s ticks */
#define TIME_JUMP_THRESHOLD_S          60u

typedef struct {
    uint8_t  valid;
    uint8_t  count;
    uint16_t page_gen;
    uint32_t min_seq;
    uint32_t max_seq;
} page_slot_dir_t;

typedef struct {
    uint8_t  pool_id;
    uint8_t  nv_base;
    uint8_t  slot_count;
    uint8_t  active_slot;
    uint16_t active_gen;
    uint8_t  dirty;
    uint8_t  write_failed;
    uint8_t  active_buf[INCIDENT_PAGE_SIZE];
    uint32_t last_flush_ms;
    uint32_t last_event_ms;
    uint8_t  last_type;
    uint8_t  last_origin;
    uint8_t  last_relay;
} pool_state_t;

typedef struct {
    uint8_t           initialized;
    uint8_t           is_router;
    uint8_t           joined;
    uint8_t           meter_valid;
    uint8_t           v_stale;
    uint8_t           i_stale;
    uint16_t          voltage_cv;
    uint16_t          current_ma;
    int16_t           power_w;
    uint8_t           pending_origin;
    uint8_t           reboot_intent;
    uint8_t           reboot_sub_reason;
    uint8_t           reboot_logged;
    uint32_t          last_millis;
    uint32_t          uptime_ds;
    uint16_t          uptime_ms_rem;
    uint16_t          meta_flags;
    uint16_t          boot_epoch;
    uint16_t          torn_count;
    uint32_t          next_seq;
    uint16_t          crit_overwritten;
    uint16_t          trans_overwritten;
    uint16_t          coalesced_total;
    uint16_t          last_reboot_code;
    uint32_t          anchor_utc;
    uint32_t          anchor_uptime_ds;
    uint16_t          anchor_boot_id;
    int16_t           tz_offset_min;
    uint32_t          last_time_log_ds;
    uint8_t           time_logged_this_boot;
    uint8_t           has_last_crit;
    incident_record_t last_critical;
    uint32_t          last_summary_ds;
    uint16_t          win_min_v_cv;
    uint16_t          win_max_v_cv;
    uint16_t          win_max_i_ma;
    int16_t           win_max_p_w;
    uint8_t           win_crit_count;
    uint8_t           win_trans_count;
    uint8_t           win_samples;
    pool_state_t      crit;
    pool_state_t      trans;
    page_slot_dir_t   crit_dir[INCIDENT_CRIT_PAGE_COUNT];
    page_slot_dir_t   trans_dir[INCIDENT_TRANS_PAGE_COUNT];
} journal_state_t;

static journal_state_t g_j;

uint8_t incident_journal_meta_attr[1 + INCIDENT_META_ATTR_PAYLOAD_LEN];
uint8_t incident_journal_page_attr[1 + INCIDENT_PAGE_ATTR_MAX_LEN];

static uint16_t crc16_ccitt(const uint8_t *data, uint16_t len, uint16_t init) {
    uint16_t crc = init;

    for (uint16_t i = 0; i < len; i++) {
        crc ^= (uint16_t)data[i] << 8;
        for (uint8_t bit = 0; bit < 8; bit++) {
            crc = (crc & 0x8000u) ? (uint16_t)((crc << 1) ^ 0x1021u)
                                  : (uint16_t)(crc << 1);
        }
    }
    return crc;
}

static void put16(uint8_t *dst, uint16_t v) {
    dst[0] = (uint8_t)(v & 0xFFu);
    dst[1] = (uint8_t)(v >> 8);
}

static void put32(uint8_t *dst, uint32_t v) {
    dst[0] = (uint8_t)(v & 0xFFu);
    dst[1] = (uint8_t)((v >> 8) & 0xFFu);
    dst[2] = (uint8_t)((v >> 16) & 0xFFu);
    dst[3] = (uint8_t)(v >> 24);
}

static uint16_t get16(const uint8_t *src) {
    return (uint16_t)src[0] | ((uint16_t)src[1] << 8);
}

static uint32_t get32(const uint8_t *src) {
    return (uint32_t)src[0] | ((uint32_t)src[1] << 8) |
           ((uint32_t)src[2] << 16) | ((uint32_t)src[3] << 24);
}

static void encode_record(uint8_t *dst, const incident_record_t *r) {
    put32(dst + 0, r->seq);
    put32(dst + 4, r->uptime_ds);
    put16(dst + 8, r->boot_id);
    dst[10] = r->type;
    dst[11] = r->flags;
    dst[12] = r->origin;
    dst[13] = r->relay_state;
    put16(dst + 14, r->voltage_cv);
    put16(dst + 16, r->current_ma);
    put16(dst + 18, (uint16_t)r->power_w);
    put32(dst + 20, r->aux);
}

static void decode_record(const uint8_t *src, incident_record_t *r) {
    r->seq         = get32(src + 0);
    r->uptime_ds   = get32(src + 4);
    r->boot_id     = get16(src + 8);
    r->type        = src[10];
    r->flags       = src[11];
    r->origin      = src[12];
    r->relay_state = src[13];
    r->voltage_cv  = get16(src + 14);
    r->current_ma  = get16(src + 16);
    r->power_w     = (int16_t)get16(src + 18);
    r->aux         = get32(src + 20);
}

static uint16_t page_crc16(const uint8_t *buf) {
    uint16_t crc = crc16_ccitt(buf, 6u, 0xFFFFu);

    return crc16_ccitt(buf + INCIDENT_PAGE_HEADER_SIZE,
                       INCIDENT_PAGE_SIZE - INCIDENT_PAGE_HEADER_SIZE, crc);
}

static bool page_is_valid(const uint8_t *buf, uint8_t expected_pool) {
    if (buf[0] != INCIDENT_JOURNAL_MAGIC ||
        buf[1] != INCIDENT_JOURNAL_SCHEMA ||
        buf[2] != expected_pool ||
        buf[3] == 0u || buf[3] > INCIDENT_PAGE_RECORDS) {
        return false;
    }
    if (get16(buf + 4) == 0u) {
        return false;
    }
    return get16(buf + 6) == page_crc16(buf);
}

static page_slot_dir_t *pool_dir(uint8_t pool_id) {
    return pool_id == INCIDENT_POOL_CRIT ? g_j.crit_dir : g_j.trans_dir;
}

static uint16_t next_gen(uint16_t cur) {
    uint16_t g = (uint16_t)(cur + 1u);

    return g == 0u ? 1u : g;
}

static void advance_uptime(uint32_t now_ms) {
    uint32_t delta    = now_ms - g_j.last_millis;
    uint32_t total_ms = (uint32_t)g_j.uptime_ms_rem + delta;

    g_j.last_millis   = now_ms;
    g_j.uptime_ds    += total_ms / 100u;
    g_j.uptime_ms_rem = (uint16_t)(total_ms % 100u);
}

static uint16_t sat_inc16(uint16_t v) {
    return v == 0xFFFFu ? 0xFFFFu : (uint16_t)(v + 1u);
}

static uint16_t sat_add16(uint16_t v, uint16_t d) {
    return (uint16_t)((uint32_t)v + d > 0xFFFFu ? 0xFFFFu : v + d);
}

static void update_dir_from_page(page_slot_dir_t *entry, const uint8_t *buf) {
    uint8_t count = buf[3];

    if (count == 0u || count > INCIDENT_PAGE_RECORDS) {
        memset(entry, 0, sizeof(*entry));
        return;
    }
    entry->valid    = 1u;
    entry->count    = count;
    entry->page_gen = get16(buf + 4);
    entry->min_seq  = get32(buf + INCIDENT_PAGE_HEADER_SIZE);
    entry->max_seq  = get32(buf + INCIDENT_PAGE_HEADER_SIZE +
                            (uint16_t)(count - 1u) * INCIDENT_RECORD_SIZE);
}

static uint8_t count_pool_records(const page_slot_dir_t *dir, uint8_t slots) {
    uint8_t total = 0;

    for (uint8_t i = 0; i < slots; i++) {
        if (dir[i].valid) {
            total = (uint8_t)(total + dir[i].count);
        }
    }
    return total;
}

static uint32_t oldest_seq_in_pool(uint8_t pool_filter) {
    uint32_t oldest = 0;

    for (uint8_t pass = 0; pass < 2u; pass++) {
        uint8_t pid = pass == 0u ? INCIDENT_POOL_CRIT : INCIDENT_POOL_TRANS;
        if (pool_filter != INCIDENT_POOL_ALL && pool_filter != pid) {
            continue;
        }
        const page_slot_dir_t *dir = pool_dir(pid);
        uint8_t slots = pid == INCIDENT_POOL_CRIT
                                       ? INCIDENT_CRIT_PAGE_COUNT
                                       : INCIDENT_TRANS_PAGE_COUNT;
        for (uint8_t i = 0; i < slots; i++) {
            if (dir[i].valid && dir[i].min_seq != 0u) {
                if (oldest == 0u || dir[i].min_seq < oldest) {
                    oldest = dir[i].min_seq;
                }
            }
        }
    }
    return oldest;
}

static void refresh_meta_attr(void) {
    uint8_t *p     = incident_journal_meta_attr + 1;
    uint8_t  flags = (uint8_t)(g_j.meta_flags & 0x7Fu);

    if (g_j.has_last_crit) {
        flags |= INCIDENT_META_FLAG_HAS_LAST_CRIT;
    }
    incident_journal_meta_attr[0] = INCIDENT_META_ATTR_PAYLOAD_LEN;
    memset(p, 0, INCIDENT_META_ATTR_PAYLOAD_LEN);
    p[0] = INCIDENT_JOURNAL_SCHEMA;
    p[1] = flags;
    put16(p + 2, g_j.boot_epoch);
    put32(p + 4, g_j.next_seq);
    put32(p + 8, oldest_seq_in_pool(INCIDENT_POOL_ALL));
    p[12] = count_pool_records(g_j.crit_dir, INCIDENT_CRIT_PAGE_COUNT);
    p[13] = INCIDENT_CRIT_CAPACITY;
    p[14] = count_pool_records(g_j.trans_dir, INCIDENT_TRANS_PAGE_COUNT);
    p[15] = INCIDENT_TRANS_CAPACITY;
    put16(p + 16, g_j.crit_overwritten);
    put16(p + 18, g_j.trans_overwritten);
    put16(p + 20, g_j.torn_count);
    put16(p + 22, g_j.coalesced_total);
    if (g_j.has_last_crit) {
        encode_record(p + 24, &g_j.last_critical);
    }
}

static bool save_meta_nv(void) {
    uint8_t buf[INCIDENT_META_NV_SIZE];

    memset(buf, 0, sizeof(buf));
    buf[0] = INCIDENT_JOURNAL_MAGIC;
    buf[1] = INCIDENT_JOURNAL_SCHEMA;
    uint16_t flags = (uint16_t)(g_j.meta_flags & 0xFF7Fu);
    if (g_j.has_last_crit) {
        flags |= INCIDENT_META_FLAG_HAS_LAST_CRIT;
    }
    put16(buf + 2, flags);
    put16(buf + 4, g_j.boot_epoch);
    put16(buf + 6, g_j.torn_count);
    put32(buf + 8, g_j.next_seq);
    put16(buf + 12, g_j.crit_overwritten);
    put16(buf + 14, g_j.trans_overwritten);
    put16(buf + 16, g_j.coalesced_total);
    put16(buf + 18, g_j.last_reboot_code);
    put32(buf + 20, g_j.anchor_utc);
    put32(buf + 24, g_j.anchor_uptime_ds);
    put16(buf + 28, g_j.anchor_boot_id);
    put16(buf + 30, (uint16_t)g_j.tz_offset_min);
    if (g_j.has_last_crit) {
        encode_record(buf + 32, &g_j.last_critical);
    }
    put16(buf + 62, crc16_ccitt(buf, 62u, 0xFFFFu));

    if (hal_nvm_write(NV_ITEM_INCIDENT_META, sizeof(buf), buf) !=
        HAL_NVM_SUCCESS) {
        g_j.meta_flags |= INCIDENT_META_FLAG_NV_FAULT;
        refresh_meta_attr();
        return false;
    }
    refresh_meta_attr();
    return true;
}

static void prepare_empty_active_page(pool_state_t *pool, uint8_t slot,
                                      uint16_t gen) {
    pool->active_slot = slot;
    pool->active_gen  = gen;
    pool->dirty       = 0u;
    memset(pool->active_buf, 0, sizeof(pool->active_buf));
    pool->active_buf[0] = INCIDENT_JOURNAL_MAGIC;
    pool->active_buf[1] = INCIDENT_JOURNAL_SCHEMA;
    pool->active_buf[2] = pool->pool_id;
    pool->active_buf[3] = 0u;
    put16(pool->active_buf + 4, gen);
}

static bool flush_pool(pool_state_t *pool, uint32_t now_ms, bool force) {
    if (!pool->dirty || pool->active_buf[3] == 0u) {
        return true;
    }
    if (!force && pool->write_failed &&
        (uint32_t)(now_ms - pool->last_flush_ms) < 2000u) {
        refresh_meta_attr();
        return false;
    }
    pool->last_flush_ms = now_ms;
    put16(pool->active_buf + 6, page_crc16(pool->active_buf));
    uint8_t item_id = (uint8_t)(pool->nv_base + pool->active_slot);
    if (hal_nvm_write(item_id, INCIDENT_PAGE_SIZE, pool->active_buf) !=
        HAL_NVM_SUCCESS) {
        pool->write_failed = 1u;
        g_j.meta_flags    |= INCIDENT_META_FLAG_NV_FAULT;
        refresh_meta_attr();
        return false;
    }
    pool->write_failed = 0u;
    pool->dirty        = 0u;
    update_dir_from_page(&pool_dir(pool->pool_id)[pool->active_slot],
                         pool->active_buf);
    refresh_meta_attr();
    return true;
}

static void advance_pool_slot(pool_state_t *pool) {
    page_slot_dir_t *dir       = pool_dir(pool->pool_id);
    uint8_t          next_slot =
        (uint8_t)((pool->active_slot + 1u) % pool->slot_count);

    if (dir[next_slot].valid) {
        uint8_t evicted = dir[next_slot].count;
        if (pool->pool_id == INCIDENT_POOL_CRIT) {
            g_j.crit_overwritten = sat_add16(g_j.crit_overwritten, evicted);
            g_j.meta_flags      |= INCIDENT_META_FLAG_CRIT_WRAPPED;
        } else {
            g_j.trans_overwritten = sat_add16(g_j.trans_overwritten, evicted);
            g_j.meta_flags       |= INCIDENT_META_FLAG_TRANS_WRAPPED;
        }
        memset(&dir[next_slot], 0, sizeof(dir[next_slot]));
    }
    prepare_empty_active_page(pool, next_slot, next_gen(pool->active_gen));
}

static void scan_pool_on_boot(pool_state_t *pool, uint32_t *max_seq_out) {
    page_slot_dir_t *dir = pool_dir(pool->pool_id);
    uint8_t          buf[INCIDENT_PAGE_SIZE];
    int8_t           newest_slot = -1;
    uint16_t         newest_gen  = 0u;

    memset(dir, 0, sizeof(*dir) * pool->slot_count);
    for (uint8_t i = 0; i < pool->slot_count; i++) {
        hal_nvm_status_t st = hal_nvm_read((uint8_t)(pool->nv_base + i),
                                           sizeof(buf), buf);
        if (st == HAL_NVM_NOT_FOUND) {
            continue;
        }
        if (st != HAL_NVM_SUCCESS || !page_is_valid(buf, pool->pool_id)) {
            g_j.torn_count  = sat_inc16(g_j.torn_count);
            g_j.meta_flags |= INCIDENT_META_FLAG_TORN_SEEN;
            continue;
        }
        update_dir_from_page(&dir[i], buf);
        if (dir[i].max_seq > *max_seq_out) {
            *max_seq_out = dir[i].max_seq;

            /* The page can commit before META, including the first boot
            * after a controlled reboot. Do not replay an old intent. */
            if (*max_seq_out >= g_j.next_seq) {
                incident_record_t latest;
                decode_record(buf + INCIDENT_PAGE_HEADER_SIZE +
                              (uint16_t)(dir[i].count - 1u) * INCIDENT_RECORD_SIZE,
                              &latest);
                g_j.boot_epoch       = latest.boot_id;
                g_j.last_reboot_code = latest.type == INCIDENT_TYPE_CONTROLLED_REBOOT
                                       ? (uint16_t)((latest.aux << 8) |
                                                    ((latest.aux >> 8) & 0xFFu))
                                       : 0u;
            }
        }
        if (pool->pool_id == INCIDENT_POOL_CRIT) {
            incident_record_t tail;
            decode_record(buf + INCIDENT_PAGE_HEADER_SIZE +
                          (uint16_t)(dir[i].count - 1u) * INCIDENT_RECORD_SIZE,
                          &tail);
            if (!g_j.has_last_crit || tail.seq > g_j.last_critical.seq) {
                g_j.last_critical = tail;
                g_j.has_last_crit = 1u;
            }
        }
        if (newest_slot < 0 ||
            (int16_t)(dir[i].page_gen - newest_gen) > 0) {
            newest_slot = (int8_t)i;
            newest_gen  = dir[i].page_gen;
        }
    }

    if (newest_slot < 0) {
        prepare_empty_active_page(pool, 0u, 1u);
        return;
    }

    if (dir[newest_slot].count < INCIDENT_PAGE_RECORDS &&
        hal_nvm_read((uint8_t)(pool->nv_base + (uint8_t)newest_slot),
                     sizeof(pool->active_buf), pool->active_buf) ==
        HAL_NVM_SUCCESS &&
        page_is_valid(pool->active_buf, pool->pool_id)) {
        pool->active_slot = (uint8_t)newest_slot;
        pool->active_gen  = newest_gen;
        pool->dirty       = 0u;
    } else {
        uint8_t slot =
            (uint8_t)(((uint8_t)newest_slot + 1u) % pool->slot_count);
        /* Do not evict yet; leave dir[slot] intact until first append. */
        prepare_empty_active_page(pool, slot, next_gen(newest_gen));
    }
}

static void load_meta_on_boot(void) {
    uint8_t          buf[INCIDENT_META_NV_SIZE];
    hal_nvm_status_t st =
        hal_nvm_read(NV_ITEM_INCIDENT_META, sizeof(buf), buf);

    if (st == HAL_NVM_NOT_FOUND) {
        return;
    }
    if (st != HAL_NVM_SUCCESS || buf[0] != INCIDENT_JOURNAL_MAGIC ||
        buf[1] != INCIDENT_JOURNAL_SCHEMA ||
        get16(buf + 62) != crc16_ccitt(buf, 62u, 0xFFFFu)) {
        g_j.torn_count  = sat_inc16(g_j.torn_count);
        g_j.meta_flags |= INCIDENT_META_FLAG_TORN_SEEN;
        return;
    }
    uint16_t stored_flags = get16(buf + 2);
    g_j.meta_flags = (uint16_t)(stored_flags &
                                (INCIDENT_META_FLAG_CRIT_WRAPPED |
                                 INCIDENT_META_FLAG_TRANS_WRAPPED |
                                 INCIDENT_META_FLAG_TORN_SEEN |
                                 INCIDENT_META_FLAG_NV_FAULT));
    g_j.boot_epoch        = get16(buf + 4);
    g_j.torn_count        = get16(buf + 6);
    g_j.next_seq          = get32(buf + 8);
    g_j.crit_overwritten  = get16(buf + 12);
    g_j.trans_overwritten = get16(buf + 14);
    g_j.coalesced_total   = get16(buf + 16);
    g_j.last_reboot_code  = get16(buf + 18);
    g_j.anchor_utc        = get32(buf + 20);
    g_j.anchor_uptime_ds  = get32(buf + 24);
    g_j.anchor_boot_id    = get16(buf + 28);
    g_j.tz_offset_min     = (int16_t)get16(buf + 30);
    if (stored_flags & INCIDENT_META_FLAG_HAS_LAST_CRIT) {
        decode_record(buf + 32, &g_j.last_critical);
        if (g_j.last_critical.seq != 0u) {
            g_j.has_last_crit = 1u;
        }
    }
}

static bool is_crit_type(incident_type_t type) {
    return (uint8_t)type < 32u;
}

static bool should_flush_crit_immediately(incident_type_t type) {
    return type == INCIDENT_TYPE_BOOT ||
           type == INCIDENT_TYPE_CONTROLLED_REBOOT ||
           type == INCIDENT_TYPE_TIME_ANCHOR ||
           type == INCIDENT_TYPE_PROTECTION_TRIP ||
           type == INCIDENT_TYPE_PROTECTION_LOCKOUT ||
           type == INCIDENT_TYPE_PROTECTION_REARM ||
           type == INCIDENT_TYPE_CONFIG_CHANGED ||
           type == INCIDENT_TYPE_SUMMARY_12H;
}

/* Records that must not wait out the 2 s retry backoff after a failed write. */
static bool must_persist_now(incident_type_t type) {
    return type == INCIDENT_TYPE_CONTROLLED_REBOOT ||
           type == INCIDENT_TYPE_PROTECTION_TRIP ||
           type == INCIDENT_TYPE_PROTECTION_LOCKOUT;
}

static bool can_coalesce_crit(incident_type_t type) {
    return type == INCIDENT_TYPE_PROTECTION_ALARM ||
           type == INCIDENT_TYPE_VOLTAGE_ANOMALY ||
           type == INCIDENT_TYPE_METER_STALL ||
           type == INCIDENT_TYPE_METER_SATURATED ||
           type == INCIDENT_TYPE_UNEXPECTED_CURRENT ||
           type == INCIDENT_TYPE_STORAGE_FAULT;
}

static void reset_summary_window(void) {
    g_j.last_summary_ds = g_j.uptime_ds;
    g_j.win_min_v_cv    = 0xFFFFu;
    g_j.win_max_v_cv    = 0u;
    g_j.win_max_i_ma    = 0u;
    g_j.win_max_p_w     = 0;
    g_j.win_crit_count  = 0u;
    g_j.win_trans_count = 0u;
    g_j.win_samples     = 0u;
}

static void build_page_response(uint8_t ver, uint8_t pool_filter,
                                uint32_t start_seq) {
    uint8_t *p = incident_journal_page_attr + 1;

    if (ver != INCIDENT_JOURNAL_SCHEMA || pool_filter > INCIDENT_POOL_TRANS) {
        p[0] = INCIDENT_JOURNAL_SCHEMA;
        p[1] = INCIDENT_PAGE_FLAG_INVALID_CURSOR;
        if (g_j.meta_flags & INCIDENT_META_FLAG_CLOCK_VALID) {
            p[1] |= INCIDENT_PAGE_FLAG_CLOCK_VALID;
        }
        p[2] = 0u;
        p[3] = pool_filter;
        put32(p + 4, 0u);
        put16(p + 8, crc16_ccitt(p, 8u, 0xFFFFu));
        incident_journal_page_attr[0] = 10u;
        return;
    }

    incident_record_t best[INCIDENT_PAGE_MAX_RECORDS];
    uint8_t           found = 0u;
    bool    read_error      = false;
    bool    have_third      = false;
    uint8_t page_buf[INCIDENT_PAGE_SIZE];

    for (uint8_t pass = 0; pass < 2u; pass++) {
        uint8_t pid = pass == 0u ? INCIDENT_POOL_CRIT : INCIDENT_POOL_TRANS;
        if (pool_filter != INCIDENT_POOL_ALL && pool_filter != pid) {
            continue;
        }
        pool_state_t *   pool = pid == INCIDENT_POOL_CRIT ? &g_j.crit : &g_j.trans;
        page_slot_dir_t *dir  = pool_dir(pid);
        for (uint8_t s = 0; s < pool->slot_count; s++) {
            const uint8_t *src = NULL;
            if (s == pool->active_slot && pool->active_buf[3] > 0u) {
                src = pool->active_buf;
            } else {
                if (!dir[s].valid || dir[s].max_seq < start_seq) {
                    continue;
                }
                if (hal_nvm_read((uint8_t)(pool->nv_base + s), sizeof(page_buf),
                                 page_buf) != HAL_NVM_SUCCESS ||
                    !page_is_valid(page_buf, pid)) {
                    read_error = true;
                    continue;
                }
                src = page_buf;
            }
            uint8_t count = src[3];
            for (uint8_t r = 0; r < count; r++) {
                incident_record_t rec;
                decode_record(src + INCIDENT_PAGE_HEADER_SIZE +
                              (uint16_t)r * INCIDENT_RECORD_SIZE, &rec);
                if (rec.seq == 0u || rec.seq < start_seq) {
                    continue;
                }
                if (found > 0u && rec.seq == best[0].seq) {
                    continue;
                }
                if (found > 1u && rec.seq == best[1].seq) {
                    continue;
                }
                if (found == 0u) {
                    best[0] = rec;
                    found   = 1u;
                } else if (rec.seq < best[0].seq) {
                    if (found == 2u) {
                        have_third = true;
                    }
                    best[1] = best[0];
                    best[0] = rec;
                    found   = 2u;
                } else if (found == 1u) {
                    best[1] = rec;
                    found   = 2u;
                } else if (rec.seq < best[1].seq) {
                    have_third = true;
                    best[1]    = rec;
                } else {
                    have_third = true;
                }
            }
        }
    }

    uint8_t flags = read_error ? INCIDENT_PAGE_FLAG_GAP : 0u;
    if (have_third) {
        flags |= INCIDENT_PAGE_FLAG_MORE;
    }
    if (g_j.meta_flags & INCIDENT_META_FLAG_CLOCK_VALID) {
        flags |= INCIDENT_PAGE_FLAG_CLOCK_VALID;
    }
    if (start_seq != 0u) {
        uint32_t oldest_match = oldest_seq_in_pool(pool_filter);
        if (pool_filter == INCIDENT_POOL_ALL) {
            if (start_seq < g_j.next_seq &&
                (found == 0u || best[0].seq > start_seq)) {
                flags |= INCIDENT_PAGE_FLAG_GAP;
            }
        } else if (oldest_match != 0u && start_seq < oldest_match) {
            flags |= INCIDENT_PAGE_FLAG_GAP;
        }
    }

    uint32_t next_cursor = 0u;
    if (have_third && found == INCIDENT_PAGE_MAX_RECORDS) {
        next_cursor = best[found - 1u].seq + 1u;
    }

    p[0] = INCIDENT_JOURNAL_SCHEMA;
    p[1] = flags;
    p[2] = found;
    p[3] = pool_filter;
    put32(p + 4, next_cursor);
    for (uint8_t i = 0; i < found; i++) {
        encode_record(p + 8u + (uint16_t)i * INCIDENT_RECORD_SIZE, &best[i]);
    }
    uint16_t payload_no_crc = (uint16_t)(8u + (uint16_t)found * INCIDENT_RECORD_SIZE);
    put16(p + payload_no_crc, crc16_ccitt(p, payload_no_crc, 0xFFFFu));
    incident_journal_page_attr[0] = (uint8_t)(payload_no_crc + 2u);
}

uint8_t incident_pack_relay_state(uint8_t logical, uint8_t physical,
                                  uint8_t latched, uint8_t requested,
                                  uint8_t phys_mode) {
    return (uint8_t)((logical ? 1u : 0u) |
                     (physical ? 2u : 0u) |
                     (latched ? 4u : 0u) |
                     (requested ? 8u : 0u) |
                     ((phys_mode & 3u) << 4));
}

void incident_journal_init(uint32_t now_ms, uint8_t is_router,
                           uint8_t reset_reason, uint8_t rescue_reason,
                           uint8_t startup_mode, uint8_t phys_mode,
                           uint8_t relay_state_byte) {
    memset(&g_j, 0, sizeof(g_j));
    g_j.is_router        = is_router ? 1u : 0u;
    g_j.last_millis      = now_ms;
    g_j.crit.pool_id     = INCIDENT_POOL_CRIT;
    g_j.crit.nv_base     = NV_ITEM_INCIDENT_CRIT_PAGE(0);
    g_j.crit.slot_count  = INCIDENT_CRIT_PAGE_COUNT;
    g_j.trans.pool_id    = INCIDENT_POOL_TRANS;
    g_j.trans.nv_base    = NV_ITEM_INCIDENT_TRANS_PAGE(0);
    g_j.trans.slot_count = INCIDENT_TRANS_PAGE_COUNT;

    load_meta_on_boot();

    uint32_t max_seen_seq = 0u;
    scan_pool_on_boot(&g_j.crit, &max_seen_seq);
    scan_pool_on_boot(&g_j.trans, &max_seen_seq);

    if (g_j.next_seq <= max_seen_seq) {
        g_j.next_seq = max_seen_seq + 1u;
    }
    if (g_j.next_seq == 0u) {
        g_j.next_seq = 1u;
    }

    g_j.boot_epoch++;
    if (g_j.boot_epoch == 0u) {
        g_j.boot_epoch = 1u;
    }

    uint16_t prev_reboot = g_j.last_reboot_code;
    g_j.last_reboot_code = 0u;
    if (prev_reboot != 0u) {
        g_j.meta_flags |= INCIDENT_META_FLAG_LAST_CONTROLLED;
    } else {
        g_j.meta_flags &= (uint16_t) ~INCIDENT_META_FLAG_LAST_CONTROLLED;
    }

    reset_summary_window();
    g_j.initialized = 1u;

    /* Encode boot provenance: [reset_reason | rescue_or_intent | startup | phys]. */
    uint8_t boot_reason = prev_reboot != 0u ? (uint8_t)(prev_reboot >> 8)
                                             : reset_reason;
    uint8_t boot_sub = prev_reboot != 0u ? (uint8_t)(prev_reboot & 0xFFu)
                                             : rescue_reason;
    uint32_t boot_aux = (uint32_t)boot_reason |
                        ((uint32_t)boot_sub << 8) |
                        ((uint32_t)startup_mode << 16) |
                        ((uint32_t)phys_mode << 24);
    incident_journal_record(now_ms, INCIDENT_TYPE_BOOT, INCIDENT_ORIGIN_SYSTEM,
                            relay_state_byte, boot_aux);
    build_page_response(INCIDENT_JOURNAL_SCHEMA, INCIDENT_POOL_ALL, 0u);
}

void incident_journal_set_context(uint8_t joined, uint8_t meter_valid,
                                  uint8_t v_stale, uint8_t i_stale,
                                  uint16_t voltage_cv, uint16_t current_ma,
                                  int16_t power_w) {
    g_j.joined      = joined ? 1u : 0u;
    g_j.meter_valid = meter_valid ? 1u : 0u;
    g_j.v_stale     = v_stale ? 1u : 0u;
    g_j.i_stale     = i_stale ? 1u : 0u;
    g_j.voltage_cv  = voltage_cv;
    g_j.current_ma  = current_ma;
    g_j.power_w     = power_w;
    if (meter_valid) {
        if (!v_stale && voltage_cv > 0u && voltage_cv < g_j.win_min_v_cv) {
            g_j.win_min_v_cv = voltage_cv;
        }
        if (!v_stale && voltage_cv > g_j.win_max_v_cv) {
            g_j.win_max_v_cv = voltage_cv;
        }
        if (!i_stale && current_ma > g_j.win_max_i_ma) {
            g_j.win_max_i_ma = current_ma;
        }
        if (power_w > g_j.win_max_p_w) {
            g_j.win_max_p_w = power_w;
        }
        if (g_j.win_samples < 255u) {
            g_j.win_samples++;
        }
    }
}

/* The protection check can use a partial window ahead of the displayed watts. */
void incident_journal_set_trip_power(int32_t power_w) {
    g_j.power_w = power_w > INT16_MAX ? INT16_MAX : (int16_t)power_w;
    if (g_j.power_w > g_j.win_max_p_w) {
        g_j.win_max_p_w = g_j.power_w;
    }
}

void incident_journal_set_pending_origin(incident_origin_t origin) {
    g_j.pending_origin = (uint8_t)origin;
}

incident_origin_t incident_journal_take_origin(incident_origin_t fallback) {
    uint8_t o = g_j.pending_origin;

    g_j.pending_origin = 0u;
    return o != 0u ? (incident_origin_t)o : fallback;
}

void incident_journal_record(uint32_t now_ms, incident_type_t type,
                             incident_origin_t origin, uint8_t relay_state_byte,
                             uint32_t aux) {
    if (!g_j.initialized || type == INCIDENT_TYPE_NONE) {
        return;
    }
    advance_uptime(now_ms);

    bool          crit = is_crit_type(type);
    pool_state_t *pool = crit ? &g_j.crit : &g_j.trans;

    if (crit && g_j.win_crit_count < 255u) {
        g_j.win_crit_count++;
    } else if (!crit && g_j.win_trans_count < 255u) {
        g_j.win_trans_count++;
    }

    uint8_t flags = 0u;
    if (g_j.meta_flags & INCIDENT_META_FLAG_CLOCK_VALID) {
        flags |= INCIDENT_FLAG_CLOCK_VALID;
    }
    if (g_j.meter_valid) {
        flags |= INCIDENT_FLAG_METER_VALID;
    }
    if (g_j.v_stale) {
        flags |= INCIDENT_FLAG_V_STALE;
    }
    if (g_j.i_stale) {
        flags |= INCIDENT_FLAG_I_STALE;
    }
    if (g_j.joined) {
        flags |= INCIDENT_FLAG_JOINED;
    }
    if (g_j.is_router) {
        flags |= INCIDENT_FLAG_IS_ROUTER;
    }
    if (!crit) {
        flags |= INCIDENT_FLAG_POOL_TRANS;
    }

    /* Storm coalescing: fold identical back-to-back noisy events in RAM. */
    uint8_t count = pool->active_buf[3];
    if (count > 0u && pool->last_type == (uint8_t)type &&
        pool->last_origin == (uint8_t)origin &&
        pool->last_relay == relay_state_byte &&
        (!crit || g_j.last_critical.aux == aux)) {
        uint32_t window_ms = crit ? CRIT_STORM_COALESCE_MS
                                  : TRANS_COALESCE_WINDOW_MS;
        bool allow_coalesce = !crit || can_coalesce_crit(type);
        if (allow_coalesce && (uint32_t)(now_ms - pool->last_event_ms) < window_ms) {
            uint8_t *slot_ptr = pool->active_buf + INCIDENT_PAGE_HEADER_SIZE +
                                (uint16_t)(count - 1u) * INCIDENT_RECORD_SIZE;
            incident_record_t prev;
            decode_record(slot_ptr, &prev);
            uint16_t repeats = (uint16_t)(prev.aux & 0xFFFFu);
            if (!(prev.flags & INCIDENT_FLAG_COALESCED)) {
                repeats = 1u;
            }
            repeats         = sat_inc16(repeats);
            prev.flags      = flags | INCIDENT_FLAG_COALESCED;
            prev.uptime_ds  = g_j.uptime_ds;
            prev.voltage_cv = g_j.voltage_cv;
            prev.current_ma = g_j.current_ma;
            prev.power_w    = g_j.power_w;
            if (!crit) {
                prev.aux = (prev.aux & 0xFFFF0000u) | (uint32_t)repeats;
            }
            encode_record(slot_ptr, &prev);
            pool->dirty         = 1u;
            pool->last_event_ms = now_ms;
            g_j.coalesced_total = sat_inc16(g_j.coalesced_total);
            if (crit) {
                g_j.last_critical = prev;
                g_j.has_last_crit = 1u;
            }
            update_dir_from_page(&pool_dir(pool->pool_id)[pool->active_slot],
                                 pool->active_buf);
            refresh_meta_attr();
            return;
        }
    }

    /* Rate-limit full-page TRANS rollover during rapid alternating toggle storms. */
    if (!crit && count == INCIDENT_PAGE_RECORDS &&
        (uint32_t)(now_ms - pool->last_flush_ms) < TRANS_FLUSH_INTERVAL_MS) {
        uint8_t *slot_ptr = pool->active_buf + INCIDENT_PAGE_HEADER_SIZE +
                            (uint16_t)(count - 1u) * INCIDENT_RECORD_SIZE;
        incident_record_t prev;
        decode_record(slot_ptr, &prev);
        uint16_t repeats = (prev.flags & INCIDENT_FLAG_COALESCED)
                           ? (uint16_t)(prev.aux & 0xFFFFu) : 1u;
        repeats          = sat_inc16(repeats);
        prev.flags       = flags | INCIDENT_FLAG_COALESCED;
        prev.type        = pool->last_type = (uint8_t)type;
        prev.origin      = pool->last_origin = (uint8_t)origin;
        pool->last_relay = relay_state_byte;
        prev.uptime_ds   = g_j.uptime_ds;
        prev.relay_state = relay_state_byte;
        prev.voltage_cv  = g_j.voltage_cv;
        prev.current_ma  = g_j.current_ma;
        prev.power_w     = g_j.power_w;
        prev.aux         = (aux & 0xFFFF0000u) | (uint32_t)repeats;
        encode_record(slot_ptr, &prev);
        pool->dirty         = 1u;
        pool->last_event_ms = now_ms;
        g_j.coalesced_total = sat_inc16(g_j.coalesced_total);
        update_dir_from_page(&pool_dir(pool->pool_id)[pool->active_slot],
                             pool->active_buf);
        refresh_meta_attr();
        return;
    }

    /* If active page is full, flush it if dirty and advance to the next slot. */
    if (count >= INCIDENT_PAGE_RECORDS) {
        if (!flush_pool(pool, now_ms, must_persist_now(type))) {
            /* Preserve the dirty page and make the dropped event a sequence gap. */
            if (++g_j.next_seq == 0u) {
                g_j.next_seq = 1u;
            }
            refresh_meta_attr();
            return;
        }
        advance_pool_slot(pool);
        count = 0u;
    } else if (count == 0u && pool_dir(pool->pool_id)[pool->active_slot].valid) {
        /* First append into a post-boot wrapped slot now evicts the old page. */
        page_slot_dir_t *old = &pool_dir(pool->pool_id)[pool->active_slot];
        if (crit) {
            g_j.crit_overwritten = sat_add16(g_j.crit_overwritten, old->count);
            g_j.meta_flags      |= INCIDENT_META_FLAG_CRIT_WRAPPED;
        } else {
            g_j.trans_overwritten = sat_add16(g_j.trans_overwritten, old->count);
            g_j.meta_flags       |= INCIDENT_META_FLAG_TRANS_WRAPPED;
        }
        memset(old, 0, sizeof(*old));
    }

    incident_record_t rec;
    rec.seq = g_j.next_seq++;
    if (g_j.next_seq == 0u) {
        g_j.next_seq = 1u;
    }
    rec.uptime_ds   = g_j.uptime_ds;
    rec.boot_id     = g_j.boot_epoch;
    rec.type        = (uint8_t)type;
    rec.flags       = flags;
    rec.origin      = (uint8_t)origin;
    rec.relay_state = relay_state_byte;
    rec.voltage_cv  = g_j.voltage_cv;
    rec.current_ma  = g_j.current_ma;
    rec.power_w     = g_j.power_w;
    rec.aux         = aux;

    encode_record(pool->active_buf + INCIDENT_PAGE_HEADER_SIZE +
                  (uint16_t)count * INCIDENT_RECORD_SIZE, &rec);
    pool->active_buf[3] = (uint8_t)(count + 1u);
    pool->dirty         = 1u;
    pool->last_event_ms = now_ms;
    pool->last_type     = (uint8_t)type;
    pool->last_origin   = (uint8_t)origin;
    pool->last_relay    = relay_state_byte;

    update_dir_from_page(&pool_dir(pool->pool_id)[pool->active_slot],
                         pool->active_buf);

    if (crit) {
        g_j.last_critical = rec;
        g_j.has_last_crit = 1u;
        if (should_flush_crit_immediately(type) ||
            (uint32_t)(now_ms - pool->last_flush_ms) >= 2000u ||
            pool->active_buf[3] == INCIDENT_PAGE_RECORDS) {
            if (!flush_pool(pool, now_ms, must_persist_now(type))) {
                return;
            }
            if (type == INCIDENT_TYPE_BOOT ||
                type == INCIDENT_TYPE_CONTROLLED_REBOOT ||
                type == INCIDENT_TYPE_PROTECTION_TRIP ||
                type == INCIDENT_TYPE_PROTECTION_LOCKOUT ||
                type == INCIDENT_TYPE_TIME_ANCHOR) {
                (void)save_meta_nv();
            } else {
                refresh_meta_attr();
            }
        } else {
            refresh_meta_attr();
        }
    } else {
        if (pool->active_buf[3] == INCIDENT_PAGE_RECORDS &&
            (uint32_t)(now_ms - pool->last_flush_ms) >= TRANS_FLUSH_INTERVAL_MS) {
            (void)flush_pool(pool, now_ms, false);
        } else {
            refresh_meta_attr();
        }
    }
}

void incident_journal_set_time_anchor(uint32_t now_ms, uint32_t utc_zb2000,
                                      int16_t tz_offset_min,
                                      uint8_t relay_state_byte) {
    if (!g_j.initialized || utc_zb2000 == 0u) {
        return;
    }
    advance_uptime(now_ms);

    bool jumped = false;
    if ((g_j.meta_flags & INCIDENT_META_FLAG_CLOCK_VALID) &&
        g_j.anchor_boot_id == g_j.boot_epoch) {
        uint32_t elapsed_s = (g_j.uptime_ds - g_j.anchor_uptime_ds) / 10u;
        uint32_t expected  = g_j.anchor_utc + elapsed_s;
        uint32_t diff      = utc_zb2000 > expected ? (utc_zb2000 - expected)
                                                   : (expected - utc_zb2000);
        if (diff > TIME_JUMP_THRESHOLD_S) {
            g_j.meta_flags |= INCIDENT_META_FLAG_TIME_JUMP;
            jumped          = true;
        }
    }

    g_j.anchor_utc       = utc_zb2000;
    g_j.anchor_uptime_ds = g_j.uptime_ds;
    g_j.anchor_boot_id   = g_j.boot_epoch;
    g_j.tz_offset_min    = tz_offset_min;
    g_j.meta_flags      |= INCIDENT_META_FLAG_CLOCK_VALID;

    if (!g_j.time_logged_this_boot || jumped ||
        (uint32_t)(g_j.uptime_ds - g_j.last_time_log_ds) >=
        TIME_ANCHOR_LOG_INTERVAL_DS) {
        g_j.time_logged_this_boot = 1u;
        g_j.last_time_log_ds      = g_j.uptime_ds;
        incident_journal_record(now_ms, INCIDENT_TYPE_TIME_ANCHOR,
                                INCIDENT_ORIGIN_SYSTEM, relay_state_byte,
                                utc_zb2000);
    } else {
        refresh_meta_attr();
    }
}

static uint8_t summary_voltage(uint16_t cv) {
    return cv > 51000u ? 255u : (uint8_t)(cv / 200u);
}

void incident_journal_tick(uint32_t now_ms, uint8_t relay_state_byte) {
    if (!g_j.initialized) {
        return;
    }
    advance_uptime(now_ms);

    if (g_j.crit.dirty &&
        (uint32_t)(now_ms - g_j.crit.last_flush_ms) >= 2000u) {
        (void)flush_pool(&g_j.crit, now_ms, false);
    }
    if (g_j.trans.dirty &&
        (uint32_t)(now_ms - g_j.trans.last_flush_ms) >= TRANS_FLUSH_INTERVAL_MS) {
        (void)flush_pool(&g_j.trans, now_ms, false);
    }

    if ((uint32_t)(g_j.uptime_ds - g_j.last_summary_ds) >= SUMMARY_INTERVAL_DS) {
        uint8_t min_v_2v = (g_j.win_samples && g_j.win_min_v_cv != 0xFFFFu)
                           ? summary_voltage(g_j.win_min_v_cv) : 0u;
        uint8_t max_v_2v = g_j.win_samples
                           ? summary_voltage(g_j.win_max_v_cv) : 0u;
        uint32_t aux = (uint32_t)min_v_2v |
                       ((uint32_t)max_v_2v << 8) |
                       ((uint32_t)g_j.win_crit_count << 16) |
                       ((uint32_t)g_j.win_trans_count << 24);
        uint16_t saved_v = g_j.voltage_cv;
        uint16_t saved_i = g_j.current_ma;
        int16_t  saved_p = g_j.power_w;
        if (g_j.win_samples) {
            g_j.voltage_cv = g_j.win_max_v_cv;
            g_j.current_ma = g_j.win_max_i_ma;
            g_j.power_w    = g_j.win_max_p_w;
        }
        incident_journal_record(now_ms, INCIDENT_TYPE_SUMMARY_12H,
                                INCIDENT_ORIGIN_SYSTEM, relay_state_byte, aux);
        reset_summary_window();
        g_j.voltage_cv = saved_v;
        g_j.current_ma = saved_i;
        g_j.power_w    = saved_p;
    }
}

void incident_journal_note_reboot_intent(incident_reboot_intent_t intent,
                                         uint8_t sub_reason) {
    g_j.reboot_intent     = (uint8_t)intent;
    g_j.reboot_sub_reason = sub_reason;
}

bool incident_journal_prepare_reboot(uint32_t now_ms,
                                     uint8_t relay_state_byte) {
    if (!g_j.initialized) {
        return true;
    }
    advance_uptime(now_ms);
    uint8_t intent = g_j.reboot_intent != 0u ? g_j.reboot_intent
                                             : (uint8_t)INCIDENT_REBOOT_GENERIC;
    uint8_t sub = g_j.reboot_sub_reason;
    g_j.last_reboot_code = ((uint16_t)intent << 8) | (uint16_t)sub;

    if (!g_j.reboot_logged) {
        g_j.reboot_logged = 1u;
        uint32_t aux = (uint32_t)intent | ((uint32_t)sub << 8);
        incident_journal_record(now_ms, INCIDENT_TYPE_CONTROLLED_REBOOT,
                                INCIDENT_ORIGIN_SYSTEM, relay_state_byte, aux);
    }
    bool ok_trans = flush_pool(&g_j.trans, now_ms, true);
    bool ok_crit  = flush_pool(&g_j.crit, now_ms, true);
    bool ok_meta  = ok_crit && save_meta_nv();
    return ok_trans && ok_crit && ok_meta;
}

void incident_journal_on_page_cursor_written(void) {
    if (!g_j.initialized) {
        build_page_response(0u, 0u, 0u);
        return;
    }
    uint8_t len = incident_journal_page_attr[0];
    if (len != INCIDENT_PAGE_CURSOR_LEN) {
        build_page_response(0u, 0u, 0u);
        return;
    }
    uint8_t  ver         = incident_journal_page_attr[1];
    uint8_t  pool_filter = incident_journal_page_attr[2];
    uint32_t start_seq   = get32(incident_journal_page_attr + 3);
    build_page_response(ver, pool_filter, start_seq);
}

bool incident_journal_is_initialized(void) {
    return g_j.initialized != 0u;
}

uint16_t incident_journal_boot_epoch(void) {
    return g_j.boot_epoch;
}

uint32_t incident_journal_next_seq(void) {
    return g_j.next_seq;
}

bool incident_journal_has_clock(void) {
    return (g_j.meta_flags & INCIDENT_META_FLAG_CLOCK_VALID) != 0u;
}
