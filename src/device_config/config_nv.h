#ifndef _CONFIG_NV_H_
#define _CONFIG_NV_H_

#include <stdbool.h>
#include <stdint.h>

// Parser storage capacities. These intentionally describe the concrete arrays
// in config_parser.c, not the wider NVM slot reservation. A candidate that
// exceeds the parser's current runtime capacity is rejected before parsing;
// increasing capacity is a separate compatibility decision.
#define DEVICE_CONFIG_MAX_LEDS               5
#define DEVICE_CONFIG_MAX_BUTTONS            11
#define DEVICE_CONFIG_MAX_RELAYS             10
#define DEVICE_CONFIG_MAX_SWITCH_CLUSTERS    4
#define DEVICE_CONFIG_MAX_RELAY_CLUSTERS     4
#define DEVICE_CONFIG_MAX_ENDPOINTS          10
#define DEVICE_CONFIG_CLUSTER_POOL_SIZE      32

// Following structure (2 byte length, data follows) is ZCL LONG_STRING format.
// This way it allows us to use it directly inside Basic cluster
typedef struct {
    uint16_t size;
    uint8_t  data[128];
} device_config_str_t;

extern device_config_str_t device_config_str;

void device_config_write_to_nv();
void device_config_remove_from_nv();

// Raw reads are needed during the migration-classification phase: foreign or
// corrupt stored bytes must remain visible to that state machine. app_init()
// enables parser preflight only after migrations have declared the NVM safe to
// continue. Subsequent device_config_read_from_nv() calls then fail closed to
// the compiled default before parse_config can touch GPIOs/Zigbee structures.
void device_config_read_raw_from_nv();
void device_config_read_from_nv();
void device_config_enable_parser_preflight(void);

// Safe replacement used by the chunked Zigbee transport. The candidate is
// validated before this call; the NVM write is read back byte-for-byte before
// the in-memory config is changed.
bool device_config_replace_verified(const uint8_t *data, uint16_t size);

// Full validation used for commits. This includes structural/resource checks
// plus any board-specific guard selected by the release build.
bool device_config_is_valid(const uint8_t *data, uint16_t size);

// device_config_is_valid plus the TS0726 migration pin-map rule. For OTA
// commits only: boot must still parse a map older firmware stored.
bool device_config_commit_is_safe(const uint8_t *data, uint16_t size);

// Generic parser-capacity preflight. It deliberately does not enforce a
// board-specific identity/topology policy; it only proves that parsing cannot
// overflow fixed storage or the endpoint/cluster pools.
bool device_config_resources_are_safe(const uint8_t *data, uint16_t size);

// Reject unsafe or board-incompatible stored pin mappings at boot; use the
// compiled default in RAM without overwriting the suspect NVM.
bool device_config_prepare_for_parse(void);

#ifdef DEVICE_MIGRATION_FROM_CONFIG
// True when `data` differs from `reference` only by option tokens (D<ms>,
// SLP) or level suffixes (pull; inversion on L, and on I if trim_inversion),
// i.e. drives the same pins at the same levels where that matters.
bool config_same_pin_map(const uint8_t *data, uint16_t size,
                         const char *reference, bool trim_inversion);

#endif

void handle_version_changes();

#endif
