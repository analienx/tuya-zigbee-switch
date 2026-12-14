#ifndef _INCIDENT_JOURNAL_H_
#define _INCIDENT_JOURNAL_H_

#include <stdbool.h>
#include <stdint.h>

#define INCIDENT_JOURNAL_MAGIC                0xB7u
#define INCIDENT_JOURNAL_SCHEMA               1u
#define INCIDENT_RECORD_SIZE                  24u
#define INCIDENT_PAGE_HEADER_SIZE             8u
#define INCIDENT_PAGE_RECORDS                 6u
#define INCIDENT_PAGE_SIZE                    (INCIDENT_PAGE_HEADER_SIZE + \
                                               INCIDENT_PAGE_RECORDS * INCIDENT_RECORD_SIZE)
#define INCIDENT_META_NV_SIZE                 64u
#define INCIDENT_CRIT_PAGE_COUNT              10u
#define INCIDENT_TRANS_PAGE_COUNT             4u
#define INCIDENT_CRIT_CAPACITY                (INCIDENT_CRIT_PAGE_COUNT * INCIDENT_PAGE_RECORDS)
#define INCIDENT_TRANS_CAPACITY               (INCIDENT_TRANS_PAGE_COUNT * INCIDENT_PAGE_RECORDS)
#define INCIDENT_META_ATTR_PAYLOAD_LEN        48u
#define INCIDENT_PAGE_CURSOR_LEN              6u
#define INCIDENT_PAGE_MAX_RECORDS             2u
#define INCIDENT_PAGE_ATTR_MAX_LEN            (8u + INCIDENT_PAGE_MAX_RECORDS * \
                                               INCIDENT_RECORD_SIZE + 2u)

#define INCIDENT_POOL_ALL                     0u
#define INCIDENT_POOL_CRIT                    1u
#define INCIDENT_POOL_TRANS                   2u

/* Record flags (uint8_t) */
#define INCIDENT_FLAG_CLOCK_VALID             (1u << 0)
#define INCIDENT_FLAG_METER_VALID             (1u << 1)
#define INCIDENT_FLAG_V_STALE                 (1u << 2)
#define INCIDENT_FLAG_I_STALE                 (1u << 3)
#define INCIDENT_FLAG_COALESCED               (1u << 4)
#define INCIDENT_FLAG_JOINED                  (1u << 5)
#define INCIDENT_FLAG_IS_ROUTER               (1u << 6)
#define INCIDENT_FLAG_POOL_TRANS              (1u << 7)

/* Meta flags (uint8_t on wire 0xFF14, low byte of uint16_t in NV) */
#define INCIDENT_META_FLAG_CLOCK_VALID        (1u << 0)
#define INCIDENT_META_FLAG_CRIT_WRAPPED       (1u << 1)
#define INCIDENT_META_FLAG_TRANS_WRAPPED      (1u << 2)
#define INCIDENT_META_FLAG_TORN_SEEN          (1u << 3)
#define INCIDENT_META_FLAG_TIME_JUMP          (1u << 4)
#define INCIDENT_META_FLAG_NV_FAULT           (1u << 5)
#define INCIDENT_META_FLAG_LAST_CONTROLLED    (1u << 6)
#define INCIDENT_META_FLAG_HAS_LAST_CRIT      (1u << 7)

/* Page response flags (0xFF15) */
#define INCIDENT_PAGE_FLAG_MORE               (1u << 0)
#define INCIDENT_PAGE_FLAG_GAP                (1u << 1)
#define INCIDENT_PAGE_FLAG_INVALID_CURSOR     (1u << 2)
#define INCIDENT_PAGE_FLAG_CLOCK_VALID        (1u << 3)

typedef enum {
    INCIDENT_TYPE_NONE               = 0,
    /* Critical pool (1..31) — 60-slot reserved ring, isolated from transitions */
    INCIDENT_TYPE_BOOT               = 1,
    INCIDENT_TYPE_CONTROLLED_REBOOT  = 2,
    INCIDENT_TYPE_TIME_ANCHOR        = 3,
    INCIDENT_TYPE_PROTECTION_ALARM   = 4,
    INCIDENT_TYPE_PROTECTION_TRIP    = 5,
    INCIDENT_TYPE_PROTECTION_REARM   = 6,
    INCIDENT_TYPE_PROTECTION_LOCKOUT = 7,
    INCIDENT_TYPE_VOLTAGE_ANOMALY    = 8,
    INCIDENT_TYPE_METER_STALL        = 9,
    INCIDENT_TYPE_METER_SATURATED    = 10,
    INCIDENT_TYPE_UNEXPECTED_CURRENT = 11,
    INCIDENT_TYPE_CONFIG_CHANGED     = 12,
    INCIDENT_TYPE_SUMMARY_12H        = 13,
    INCIDENT_TYPE_STORAGE_FAULT      = 14,
    /* Transition pool (32..63) — 24-slot rate-limited & coalesced ring */
    INCIDENT_TYPE_RELAY_TRANSITION   = 32,
    INCIDENT_TYPE_COMMAND_DENIED     = 33,
} incident_type_t;

typedef enum {
    INCIDENT_ORIGIN_UNKNOWN       = 0,
    INCIDENT_ORIGIN_LOCAL_BUTTON  = 1,
    INCIDENT_ORIGIN_ZIGBEE_DIRECT = 2,
    INCIDENT_ORIGIN_ZIGBEE_LEVEL  = 3,
    INCIDENT_ORIGIN_SCHEDULE      = 4,
    INCIDENT_ORIGIN_PROTECTION    = 5,
    INCIDENT_ORIGIN_BOOT_RESTORE  = 6,
    INCIDENT_ORIGIN_ZIGBEE_ATTR   = 7,
    INCIDENT_ORIGIN_METER         = 8,
    INCIDENT_ORIGIN_SYSTEM        = 9,
} incident_origin_t;

typedef enum {
    INCIDENT_REBOOT_UNKNOWN       = 0,
    INCIDENT_REBOOT_GENERIC       = 1,
    INCIDENT_REBOOT_OTA_APPLY     = 2,
    INCIDENT_REBOOT_RESCUE        = 3,
    INCIDENT_REBOOT_ROLE_CHANGE   = 4,
    INCIDENT_REBOOT_CONFIG_COMMIT = 5,
    INCIDENT_REBOOT_NETWORK_RESET = 6,
} incident_reboot_intent_t;

typedef struct {
    uint32_t seq;
    uint32_t uptime_ds;
    uint16_t boot_id;
    uint8_t  type;
    uint8_t  flags;
    uint8_t  origin;
    uint8_t  relay_state;
    uint16_t voltage_cv;
    uint16_t current_ma;
    int16_t  power_w;
    uint32_t aux;
} incident_record_t;

extern uint8_t incident_journal_meta_attr[1 + INCIDENT_META_ATTR_PAYLOAD_LEN];
extern uint8_t incident_journal_page_attr[1 + INCIDENT_PAGE_ATTR_MAX_LEN];

uint8_t incident_pack_relay_state(uint8_t logical, uint8_t physical,
                                  uint8_t latched, uint8_t requested,
                                  uint8_t phys_mode);

void incident_journal_init(uint32_t now_ms, uint8_t is_router,
                           uint8_t reset_reason, uint8_t rescue_reason,
                           uint8_t startup_mode, uint8_t phys_mode,
                           uint8_t relay_state_byte);

void incident_journal_set_context(uint8_t joined, uint8_t meter_valid,
                                  uint8_t v_stale, uint8_t i_stale,
                                  uint16_t voltage_cv, uint16_t current_ma,
                                  int16_t power_w);

void incident_journal_set_trip_power(int32_t power_w);
void incident_journal_set_pending_origin(incident_origin_t origin);
incident_origin_t incident_journal_take_origin(incident_origin_t fallback);

void incident_journal_record(uint32_t now_ms, incident_type_t type,
                             incident_origin_t origin, uint8_t relay_state_byte,
                             uint32_t aux);

void incident_journal_set_time_anchor(uint32_t now_ms, uint32_t utc_zb2000,
                                      int16_t tz_offset_min,
                                      uint8_t relay_state_byte);

void incident_journal_tick(uint32_t now_ms, uint8_t relay_state_byte);

void incident_journal_note_reboot_intent(incident_reboot_intent_t intent,
                                         uint8_t sub_reason);

bool incident_journal_prepare_reboot(uint32_t now_ms, uint8_t relay_state_byte);

void incident_journal_on_page_cursor_written(void);

bool incident_journal_is_initialized(void);
uint16_t incident_journal_boot_epoch(void);
uint32_t incident_journal_next_seq(void);
bool incident_journal_has_clock(void);

#endif /* _INCIDENT_JOURNAL_H_ */
