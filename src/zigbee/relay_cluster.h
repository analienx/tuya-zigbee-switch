#ifndef _RELAY_CLUSTER_H_
#define _RELAY_CLUSTER_H_

#include "base_components/led.h"
#include "base_components/relay.h"
#include <stdbool.h>
#include <stdint.h>

#include "hal/zigbee.h"

/* Fixes carried over from the dimmer's boot1 release; TS0726 Router only, so
 * other images keep their sealed bytes. */
#if defined(DEVICE_CONFIG_GUARD_BSEED_TS0726_3GANG) && !defined(END_DEVICE)
#define BSEED_TS0726_BOOT_FIXES    1
#endif

typedef struct {
    uint8_t              relay_idx;
    uint8_t              endpoint;
    uint8_t              startup_mode;
    uint8_t              indicator_led_mode;
    uint8_t              physical_relay_mode;
    uint8_t              binding_intent_state;
    uint8_t              current_level;
#ifdef BSEED_TS0726_BOOT_FIXES
    // Runtime-only guards; the legacy four-byte NVM record is unchanged.
    bool                 restoring_from_nv;
    bool                 relay_nv_read_error;
    bool                 relay_nv_loaded;
    uint8_t              stored_on_off;
#endif
    hal_zigbee_attribute level_attr_infos[1];
#ifdef BSEED_RELAY_SCHEDULE
    hal_zigbee_attribute attr_infos[8];
#else
    hal_zigbee_attribute attr_infos[6];
#endif
    relay_t *            relay;
    led_t *              indicator_led;
    uint8_t              indicator_state;

    /* Protection-trip latch: while set, the physical output is forced off
     * regardless of physical_relay_mode (including detached/Always-on).
     * Boot-volatile. Ordinary ON/OFF commands never clear it; only the
     * overload state machine's explicit reconnect path may rearm. */
    uint8_t              protection_tripped;

    /* The last command while tripped was OFF: the reconnect clears the trip
     * but leaves the relay OFF. */
    uint8_t              protection_off_requested;
} zigbee_relay_cluster;

void relay_cluster_add_to_endpoint(zigbee_relay_cluster *cluster,
                                   hal_zigbee_endpoint *endpoint);

void relay_cluster_on(zigbee_relay_cluster *cluster);
void relay_cluster_off(zigbee_relay_cluster *cluster);
void relay_cluster_toggle(zigbee_relay_cluster *cluster);

/* Protection-trip cut-off: forces logical OFF and drives the physical output
 * off in every physical mode, then latches. Ordinary commands cannot clear the
 * latch. Startup/reboot starts unlatched; a persistent overload re-trips once
 * monitoring resumes. */
void relay_cluster_protection_trip(zigbee_relay_cluster *cluster);

/* Called only by the overload state machine after its reconnect delay/retry
 * policy admits a retry, or by an explicit protection reset. Clears the
 * physical trip latch and restores ON, or OFF if that was requested while
 * tripped, using the configured physical mode. */
void relay_cluster_protection_rearm(zigbee_relay_cluster *cluster);

/* Open every relay contact without callbacks, reports or flash writes. For a
 * fault path that never returns to the main loop. */
void relay_clusters_cut_output(void);

/* Effective physical energization: 0 while protection-tripped, otherwise the
 * mode-resolved output state. Protection monitoring must use this, never the
 * logical state alone: in detached modes the contact can be energized while
 * the logical state is off and vice versa. */
uint8_t relay_cluster_is_physically_on(const zigbee_relay_cluster *cluster);

// Update only the locally tracked/intended direct-binding On/Off state.
// This never emits a Zigbee command and never changes logical or mains state.
void relay_cluster_set_binding_intent(zigbee_relay_cluster *cluster,
                                      uint8_t state);

void relay_cluster_report(zigbee_relay_cluster *cluster);

// Verified NVM helpers for device-specific migrations. They run before
// parse_config(), i.e. before the clusters exist, and operate purely on the
// stored NVM records. Every write is read back and verified.
bool relay_cluster_nv_set_indicator_safety(uint8_t relay_idx);
bool relay_cluster_nv_set_indicator_mode(uint8_t relay_idx, uint8_t mode);
bool relay_cluster_nv_ensure_physical_mode(uint8_t relay_idx, uint8_t mode);
bool relay_cluster_nv_ensure_valid_physical_mode(uint8_t relay_idx,
                                                 uint8_t safe_default_mode);
bool relay_cluster_nv_delete_physical_mode(uint8_t relay_idx);

void update_relay_clusters();

/* Re-drive relay indicator LEDs from relay state, without attribute
 * reports (e.g. after a network-indicator blink ends). */
void update_relay_indicator_leds(void);

void relay_cluster_callback_attr_write_trampoline(uint8_t endpoint,
                                                  uint16_t attribute_id);

#endif
