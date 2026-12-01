#pragma once

#include "hal/zigbee.h"

#pragma pack(push, 1)
#include "tl_common.h"
#include "zb_api.h"
#include "zcl_include.h"
#pragma pack(pop)

// Shared constants
#define MAX_ENDPOINTS         8
#define MAX_IN_CLUSTERS       32
#define MAX_OUT_CLUSTERS      32
#define MAX_ATTRS             128
#define OTA_QUERY_INTERVAL    15 * 60 // 15 minutes

// Network module functions (implemented in zigbee_network.c)
void telink_zigbee_hal_network_init(void);

#if ZB_ROUTER_ROLE && !ZB_COORDINATOR_ROLE
/* Periodic last-resort recovery for a non-factory-new Router stuck unjoined. */
void telink_zigbee_hal_router_recovery_tick(void);
void telink_zigbee_hal_router_note_inbound(void);
bool telink_zigbee_hal_router_ota_in_progress(void);

#endif
/* Re-arms SDK recovery ownership after a terminal, quiet operation. */
void telink_zigbee_hal_sdk_owner_rearm_tick(void);
bool telink_zigbee_hal_hold_coordinator_telemetry(void);
void telink_zigbee_hal_telemetry_tick(void);

#ifdef BSEED_MAINS_CLIENT
void telink_zigbee_hal_client_recovery_tick(void);

#endif
#ifdef BSEED_LINK_POLICY
/* Refreshes the Basic 0xFF13 link snapshot (rate-limited internally). */
void telink_zigbee_hal_link_snapshot_update(void);

#endif
void telink_zigbee_hal_bdb_init(af_simple_descriptor_t *endpoint_descriptor);

/* Safe before or after ota_init(): a pre-init join is remembered and starts
 * periodic querying as soon as the OTA client owns its SDK state. */
void telink_zigbee_hal_request_ota_query(void);

// OTA poll management (implemented in zigbee_network.c, end-device builds
// only). Routers keep byte-identical binaries: the call compiles to nothing.
#if defined(ZB_ED_ROLE)
void hal_zigbee_set_ota_poll_active(bool fast);

#else
static inline void hal_zigbee_set_ota_poll_active(bool fast) {
    (void)fast;
}

#endif

// ZCL module functions (implemented in zigbee_zcl.c)
void telink_zigbee_hal_zcl_init(hal_zigbee_endpoint *endpoints,
                                uint8_t endpoints_cnt);
af_simple_descriptor_t *telink_zigbee_hal_zcl_get_descriptors(void);

#ifdef BSEED_RELAY_SCHEDULE
void telink_zigbee_hal_relay_schedule_tick(void);

#endif

void telink_gpio_hal_setup_wake_ups();

void telink_gpio_reinit_after_deep_retention();
void telink_gpio_to_pull_for_deep_retention();
void telink_gpio_reinit_interrupts();
