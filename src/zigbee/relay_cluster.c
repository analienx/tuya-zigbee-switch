#include "relay_cluster.h"
#include "cluster_common.h"
#include "consts.h"
#include "device_config/nvm_items.h"
#include "hal/nvm.h"
#include "hal/printf_selector.h"
#ifdef BSEED_RELAY_SCHEDULE
#include "relay_schedule.h"
#endif
#ifdef BSEED_INCIDENT_JOURNAL
#include "base_components/incident_journal.h"
#include "hal/timer.h"
#endif

#include <stdbool.h>
#include <string.h>

hal_zigbee_cmd_result_t relay_cluster_callback(zigbee_relay_cluster *cluster,
                                               uint8_t command_id,
                                               void *cmd_payload,
                                               uint16_t cmd_payload_len);
hal_zigbee_cmd_result_t relay_cluster_callback_trampoline(uint8_t endpoint,
                                                          uint16_t cluster_id,
                                                          uint8_t command_id,
                                                          void *cmd_payload,
                                                          uint16_t cmd_payload_len);

hal_zigbee_cmd_result_t relay_cluster_level_callback(zigbee_relay_cluster *cluster,
                                                     uint8_t command_id,
                                                     void *cmd_payload,
                                                     uint16_t cmd_payload_len);
hal_zigbee_cmd_result_t relay_cluster_level_callback_trampoline(uint8_t endpoint,
                                                                uint16_t cluster_id,
                                                                uint8_t command_id,
                                                                void *cmd_payload,
                                                                uint16_t cmd_payload_len);

void relay_cluster_on_relay_change(zigbee_relay_cluster *cluster,
                                   uint8_t state);
void relay_cluster_on_write_attr(zigbee_relay_cluster *cluster,
                                 uint16_t attribute_id);

void relay_cluster_store_attrs_to_nv(zigbee_relay_cluster *cluster);
void relay_cluster_load_attrs_from_nv(zigbee_relay_cluster *cluster);
void relay_cluster_store_physical_mode_to_nv(zigbee_relay_cluster *cluster);
void relay_cluster_load_physical_mode_from_nv(zigbee_relay_cluster *cluster);
static void relay_cluster_store_binding_intent_to_nv(
    zigbee_relay_cluster *cluster);
static bool relay_cluster_load_binding_intent_from_nv(
    zigbee_relay_cluster *cluster);
void relay_cluster_handle_startup_mode(zigbee_relay_cluster *cluster);
void relay_cluster_apply_physical_mode(zigbee_relay_cluster *cluster);

void sync_indicator_led(zigbee_relay_cluster *cluster);

zigbee_relay_cluster *relay_cluster_by_endpoint[10];

void relay_cluster_callback_attr_write_trampoline(uint8_t endpoint,
                                                  uint16_t attribute_id) {
    if (endpoint >= 10 || relay_cluster_by_endpoint[endpoint] == NULL) {
        return;
    }
    relay_cluster_on_write_attr(relay_cluster_by_endpoint[endpoint],
                                attribute_id);
}

void update_relay_clusters() {
    for (int i = 0; i < 10; i++) {
        if (relay_cluster_by_endpoint[i] != NULL) {
            sync_indicator_led(relay_cluster_by_endpoint[i]);
        }
    }
}

void relay_cluster_add_to_endpoint(zigbee_relay_cluster *cluster,
                                   hal_zigbee_endpoint *endpoint) {
    relay_cluster_by_endpoint[endpoint->endpoint] = cluster;
    cluster->endpoint = endpoint->endpoint;

    /* The protection-trip latch is boot-volatile: every boot starts unlatched
     * and applies the persisted startup/mode policy. A persistent overload
     * re-trips once metering-driven monitoring resumes. */
    cluster->protection_tripped       = 0;
    cluster->protection_off_requested = 0;
#ifdef BSEED_TS0726_BOOT_FIXES
    cluster->restoring_from_nv = true;
#endif
    relay_cluster_load_attrs_from_nv(cluster);
    relay_cluster_load_physical_mode_from_nv(cluster);
    bool binding_intent_loaded =
        relay_cluster_load_binding_intent_from_nv(cluster);

    // Enable the relay outputs only now that the persisted physical policy
    // is known: the FIRST output enable already carries the correct
    // electrical level, so detached_on boots never drive the contact LOW
    // first. ATTACHED (and invalid/missing NVM, which maps to ATTACHED)
    // keeps the legacy boot-at-OFF behavior.
    uint8_t initial_physical_state = 0;
    if (cluster->physical_relay_mode ==
        ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON) {
        initial_physical_state = 1;
    }
#ifdef BSEED_TS0726_BOOT_FIXES
    // Target-specific RIGHT channel (index 2) only: when the persisted
    // physical policy is ATTACHED and the validated startup policy will
    // restore ON, initialize the ordinary non-latching output HIGH at its
    // FIRST enable. Do not pre-energize on unreadable/missing NVM, OFF,
    // TOGGLE, latching relays or electrically detached operation.
    // The MCU reset interval may still interrupt power; this only prevents
    // the avoidable software-driven OFF->ON transition at GPIO enable.
    if (cluster->relay_idx == 2 && !cluster->relay->is_latching &&
        cluster->physical_relay_mode == ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED &&
        cluster->relay_nv_loaded &&
        (cluster->startup_mode == ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON ||
         (cluster->startup_mode == ZCL_START_UP_ONOFF_SET_ONOFF_TO_PREVIOUS &&
          cluster->stored_on_off == 1))) {
        initial_physical_state = 1;
    }
#endif
    relay_init(cluster->relay, initial_physical_state);

    cluster->relay->callback_param = cluster;
    cluster->relay->on_change      = (relay_callback_t)relay_cluster_on_relay_change;

    relay_cluster_handle_startup_mode(cluster);
    if (cluster->physical_relay_mode != ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED) {
        // In the default attached mode the startup-mode handler above has
        // already driven the contact to cluster->relay->on. Driving it a second
        // time here would issue an extra latching pulse on every boot, and
        // because relay.c serialises pulses through a single global pulse slot,
        // that extra pulse defers the pulses of every other latching relay.
        relay_cluster_apply_physical_mode(cluster);
    }

    if (!binding_intent_loaded) {
        // Deterministic first-boot initialization for the new independent
        // binding-intent latch. Existing devices start from their settled
        // logical state; future direct-binding commands own subsequent changes.
        cluster->binding_intent_state = cluster->relay->on ? 1 : 0;
        relay_cluster_store_binding_intent_to_nv(cluster);
    }
    sync_indicator_led(cluster);
    cluster->current_level = cluster->relay->on ? 254 : 0;

    SETUP_ATTR(0, ZCL_ATTR_ONOFF, ZCL_DATA_TYPE_BOOLEAN, ATTR_READONLY,
               cluster->relay->on);
    SETUP_ATTR(1, ZCL_ATTR_START_UP_ONOFF, ZCL_DATA_TYPE_ENUM8, ATTR_WRITABLE,
               cluster->startup_mode);
    SETUP_ATTR(2, ZCL_ATTR_ONOFF_PHYSICAL_RELAY_MODE, ZCL_DATA_TYPE_ENUM8,
               ATTR_WRITABLE, cluster->physical_relay_mode);
    SETUP_ATTR(3, ZCL_ATTR_ONOFF_BINDING_INTENT_STATE, ZCL_DATA_TYPE_BOOLEAN,
               ATTR_WRITABLE, cluster->binding_intent_state);
    if (cluster->indicator_led != NULL) {
        SETUP_ATTR(4, ZCL_ATTR_ONOFF_INDICATOR_MODE, ZCL_DATA_TYPE_ENUM8,
                   ATTR_WRITABLE, cluster->indicator_led_mode);
        SETUP_ATTR(5, ZCL_ATTR_ONOFF_INDICATOR_STATE, ZCL_DATA_TYPE_BOOLEAN,
                   ATTR_WRITABLE, cluster->indicator_state);
    }

    endpoint->clusters[endpoint->cluster_count].cluster_id = ZCL_CLUSTER_ON_OFF;
    uint8_t on_off_attrs = cluster->indicator_led != NULL ? 6 : 4;
#ifdef BSEED_RELAY_SCHEDULE
    if (endpoint->endpoint == RELAY_SCHEDULE_ENDPOINT) {
        relay_schedule_init(cluster);
        SETUP_ATTR(on_off_attrs, RELAY_SCHEDULE_ATTR, ZCL_DATA_TYPE_OCTET_STR,
                   ATTR_WRITABLE, relay_schedule_attribute);
        on_off_attrs++;
        SETUP_ATTR(on_off_attrs, RELAY_SCHEDULE_HOLDOVER_ATTR, ZCL_DATA_TYPE_UINT32,
                   ATTR_DIAGNOSTIC, relay_schedule_holdover);
        on_off_attrs++;
    }
#endif
    endpoint->clusters[endpoint->cluster_count].attribute_count = on_off_attrs;
    endpoint->clusters[endpoint->cluster_count].attributes      = cluster->attr_infos;
    endpoint->clusters[endpoint->cluster_count].is_server       = 1;
    endpoint->clusters[endpoint->cluster_count].cmd_callback    =
        relay_cluster_callback_trampoline;
    endpoint->cluster_count++;

    // Relay level is binary, not a physical dimming output. Expose a readable
    // logical 0/254 level because this endpoint accepts MoveToLevelWithOnOff.
    // This is separate from the switch input endpoints (Level Control clients).
    SETUP_ATTR_FOR_TABLE(cluster->level_attr_infos, 0,
                         ZCL_ATTR_LEVEL_CURRENT_LEVEL, ZCL_DATA_TYPE_UINT8,
                         ATTR_READONLY, cluster->current_level);
    endpoint->clusters[endpoint->cluster_count].cluster_id      = ZCL_CLUSTER_LEVEL_CONTROL;
    endpoint->clusters[endpoint->cluster_count].attribute_count = 1;
    endpoint->clusters[endpoint->cluster_count].attributes      = cluster->level_attr_infos;
    endpoint->clusters[endpoint->cluster_count].is_server       = 1;
    endpoint->clusters[endpoint->cluster_count].cmd_callback    =
        relay_cluster_level_callback_trampoline;
    endpoint->cluster_count++;

#ifdef BSEED_RELAY_SCHEDULE
    if (endpoint->endpoint == RELAY_SCHEDULE_ENDPOINT) {
        hal_zigbee_cluster *time_client = &endpoint->clusters[endpoint->cluster_count++];
        memset(time_client, 0, sizeof(*time_client));
        time_client->cluster_id = RELAY_SCHEDULE_TIME_CLUSTER;
    }
#endif
#ifdef BSEED_TS0726_BOOT_FIXES
    cluster->restoring_from_nv = false;
#endif
}

hal_zigbee_cmd_result_t relay_cluster_callback_trampoline(uint8_t endpoint,
                                                          uint16_t cluster_id,
                                                          uint8_t command_id,
                                                          void *cmd_payload,
                                                          uint16_t cmd_payload_len) {
    return relay_cluster_callback(relay_cluster_by_endpoint[endpoint], command_id,
                                  cmd_payload, cmd_payload_len);
}

hal_zigbee_cmd_result_t relay_cluster_callback(zigbee_relay_cluster *cluster,
                                               uint8_t command_id,
                                               void *cmd_payload,
                                               uint16_t cmd_payload_len) {
#ifdef BSEED_INCIDENT_JOURNAL
    incident_journal_set_pending_origin(INCIDENT_ORIGIN_ZIGBEE_DIRECT);
#endif
    switch (command_id) {
    case ZCL_CMD_ONOFF_ON:
    case ZCL_CMD_ON_WITH_RECALL_GLOBAL_SCENE:
        relay_cluster_on(cluster);
        break;

    case ZCL_CMD_ONOFF_OFF:
    case ZCL_CMD_OFF_WITH_EFFECT:
        relay_cluster_off(cluster);
        break;

    case ZCL_CMD_ONOFF_TOGGLE:
        relay_cluster_toggle(cluster);
        break;

    default:
        printf("Unknown OnOff command: %d\r\n", command_id);
        return HAL_ZIGBEE_CMD_SKIPPED;
    }
    return HAL_ZIGBEE_CMD_PROCESSED;
}

hal_zigbee_cmd_result_t relay_cluster_level_callback_trampoline(uint8_t endpoint,
                                                                uint16_t cluster_id,
                                                                uint8_t command_id,
                                                                void *cmd_payload,
                                                                uint16_t cmd_payload_len) {
    return relay_cluster_level_callback(relay_cluster_by_endpoint[endpoint], command_id,
                                        cmd_payload, cmd_payload_len);
}

hal_zigbee_cmd_result_t relay_cluster_level_callback(zigbee_relay_cluster *cluster,
                                                     uint8_t command_id,
                                                     void *cmd_payload,
                                                     uint16_t cmd_payload_len) {
    switch (command_id) {
    case ZCL_CMD_LEVEL_MOVE_TO_LEVEL_WITH_ON_OFF:
        if (cmd_payload == NULL || cmd_payload_len < 1) {
            return HAL_ZIGBEE_MALFORMED_COMMAND;
        }
#ifdef BSEED_INCIDENT_JOURNAL
        incident_journal_set_pending_origin(INCIDENT_ORIGIN_ZIGBEE_LEVEL);
#endif
        uint8_t level = *(uint8_t *)cmd_payload;
        if (level == 0) {
            relay_cluster_off(cluster);
        } else {
            relay_cluster_on(cluster);
        }
        break;

    default:
        printf("Unknown LevelCtrl command: %d\r\n", command_id);
        return HAL_ZIGBEE_CMD_SKIPPED;
    }
    return HAL_ZIGBEE_CMD_PROCESSED;
}

uint8_t relay_cluster_is_physically_on(const zigbee_relay_cluster *cluster) {
    if (cluster->protection_tripped) {
        return 0;
    }
    switch (cluster->physical_relay_mode) {
    case ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON:
        return 1;

    case ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF:
        return 0;

    case ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED:
    default:
        return cluster->relay->on ? 1 : 0;
    }
}

/* Recompute and drive the indicator LED from the relay state. */
static void drive_indicator_led(zigbee_relay_cluster *cluster) {
    switch (cluster->indicator_led_mode) {
    case ZCL_ONOFF_INDICATOR_MODE_SAME:
        cluster->indicator_state = cluster->relay->on ? 1 : 0;
        break;
    case ZCL_ONOFF_INDICATOR_MODE_OPPOSITE:
        cluster->indicator_state = cluster->relay->on ? 0 : 1;
        break;
    case ZCL_ONOFF_INDICATOR_MODE_MANUAL:
        break;
    case ZCL_ONOFF_INDICATOR_MODE_PHYSICAL_OUTPUT:
        cluster->indicator_state =
            relay_cluster_is_physically_on(cluster);
        break;
    case ZCL_ONOFF_INDICATOR_MODE_BINDING_INTENT:
        cluster->indicator_state = cluster->binding_intent_state ? 1 : 0;
        break;
    default:
        // Unknown future/corrupt values fail to the non-automatic legacy
        // manual behavior rather than accidentally coupling an LED to mains.
        cluster->indicator_led_mode = ZCL_ONOFF_INDICATOR_MODE_MANUAL;
        break;
    }

#ifdef BSEED_SEARCH_LEDS
    // The network-search blink owns the LED until the join stops it.
    if (cluster->indicator_led->blink_times_left != LED_BLINK_FOREVER)
#endif
    cluster->indicator_state ? led_on(cluster->indicator_led)
                           : led_off(cluster->indicator_led);
}

void sync_indicator_led(zigbee_relay_cluster *cluster) {
    if (cluster->indicator_led == NULL) {
        return;
    }
    drive_indicator_led(cluster);
    hal_zigbee_notify_attribute_changed(cluster->endpoint, ZCL_CLUSTER_ON_OFF,
                                        ZCL_ATTR_ONOFF_INDICATOR_STATE);
}

void update_relay_indicator_leds(void) {
    for (int i = 0; i < 10; i++) {
        zigbee_relay_cluster *cluster = relay_cluster_by_endpoint[i];
        if (cluster != NULL && cluster->indicator_led != NULL)
            drive_indicator_led(cluster);
    }
}

static void relay_cluster_set_virtual_state(zigbee_relay_cluster *cluster,
                                            uint8_t state) {
    cluster->relay->on = state ? 1 : 0;
    if (cluster->relay->on_change != NULL) {
        cluster->relay->on_change(cluster->relay->callback_param,
                                  cluster->relay->on);
    }
}

void relay_cluster_apply_physical_mode(zigbee_relay_cluster *cluster) {
    if (cluster->protection_tripped) {
        relay_drive_physical(cluster->relay, 0);
        return;
    }
    switch (cluster->physical_relay_mode) {
    case ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED:
        relay_drive_physical(cluster->relay, cluster->relay->on);
        break;
    case ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_ON:
        relay_drive_physical(cluster->relay, 1);
        break;
    case ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF:
        relay_drive_physical(cluster->relay, 0);
        break;
    default:
        cluster->physical_relay_mode = ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED;
        relay_drive_physical(cluster->relay, cluster->relay->on);
        break;
    }
}

void relay_cluster_on(zigbee_relay_cluster *cluster) {
#ifdef BSEED_INCIDENT_JOURNAL
    incident_origin_t origin =
        incident_journal_take_origin(INCIDENT_ORIGIN_UNKNOWN);
#endif
    if (cluster->protection_tripped) {
        /* Protection owns re-arm.  A user/binding command must never bypass a
         * timed retry or lockout by clearing the physical safety latch. It
         * does withdraw an earlier OFF, so the timed retry restores ON. */
        cluster->protection_off_requested = 0;
#ifdef BSEED_INCIDENT_JOURNAL
        incident_journal_record(
            hal_millis(), INCIDENT_TYPE_COMMAND_DENIED, origin,
            incident_pack_relay_state(cluster->relay->on, 0u, 1u, 1u,
                                      cluster->physical_relay_mode),
            0u);
#endif
        sync_indicator_led(cluster);
        return;
    }
#ifdef BSEED_INCIDENT_JOURNAL
    uint8_t prev_log  = cluster->relay->on;
    uint8_t prev_phys = relay_cluster_is_physically_on(cluster);
#endif
    if (cluster->physical_relay_mode == ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED) {
        relay_on(cluster->relay);
    } else {
        relay_cluster_set_virtual_state(cluster, 1);
    }
    sync_indicator_led(cluster);
#ifdef BSEED_INCIDENT_JOURNAL
    uint8_t cur_phys = relay_cluster_is_physically_on(cluster);
    if (prev_log != cluster->relay->on || prev_phys != cur_phys) {
        incident_journal_record(
            hal_millis(), INCIDENT_TYPE_RELAY_TRANSITION, origin,
            incident_pack_relay_state(cluster->relay->on, cur_phys,
                                      cluster->protection_tripped, 1u,
                                      cluster->physical_relay_mode),
            0u);
    }
#endif
}

void relay_cluster_off(zigbee_relay_cluster *cluster) {
#ifdef BSEED_INCIDENT_JOURNAL
    incident_origin_t origin =
        incident_journal_take_origin(INCIDENT_ORIGIN_UNKNOWN);
    uint8_t prev_log  = cluster->relay->on;
    uint8_t prev_phys = relay_cluster_is_physically_on(cluster);
#endif
    if (cluster->protection_tripped)
        cluster->protection_off_requested = 1;
    if (cluster->physical_relay_mode == ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED) {
        relay_off(cluster->relay);
    } else {
        relay_cluster_set_virtual_state(cluster, 0);
    }
    sync_indicator_led(cluster);
#ifdef BSEED_INCIDENT_JOURNAL
    uint8_t cur_phys = relay_cluster_is_physically_on(cluster);
    if (prev_log != cluster->relay->on || prev_phys != cur_phys) {
        incident_journal_record(
            hal_millis(), INCIDENT_TYPE_RELAY_TRANSITION, origin,
            incident_pack_relay_state(cluster->relay->on, cur_phys,
                                      cluster->protection_tripped, 0u,
                                      cluster->physical_relay_mode),
            0u);
    }
#endif
}

void relay_cluster_toggle(zigbee_relay_cluster *cluster) {
    if (cluster->relay->on) {
        relay_cluster_off(cluster);
    } else {
        relay_cluster_on(cluster);
    }
}

void relay_cluster_protection_trip(zigbee_relay_cluster *cluster) {
    cluster->protection_tripped       = 1;
    cluster->protection_off_requested = 0;
#ifdef BSEED_PM_B28WRPVX
    relay_drive_physical(cluster->relay, 0);
    /* The state callback can report attributes and compact flash synchronously. */
    relay_cluster_set_virtual_state(cluster, 0);
#else
    relay_cluster_set_virtual_state(cluster, 0);
    relay_drive_physical(cluster->relay, 0);
#endif
    sync_indicator_led(cluster);
}

void relay_cluster_protection_rearm(zigbee_relay_cluster *cluster) {
    if (!cluster || !cluster->protection_tripped)
        return;

    cluster->protection_tripped = 0;
    if (cluster->protection_off_requested) {
        cluster->protection_off_requested = 0;
        relay_cluster_apply_physical_mode(cluster);
    } else if (cluster->physical_relay_mode ==
               ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED) {
        relay_on(cluster->relay);
    } else {
        relay_cluster_set_virtual_state(cluster, 1);
        relay_cluster_apply_physical_mode(cluster);
    }
    sync_indicator_led(cluster);
}

void relay_clusters_cut_output(void) {
    for (int i = 0; i < 10; i++) {
        if (relay_cluster_by_endpoint[i] != NULL)
            relay_drive_physical(relay_cluster_by_endpoint[i]->relay, 0);
    }
}

void relay_cluster_on_relay_change(zigbee_relay_cluster *cluster,
                                   uint8_t state) {
    cluster->current_level = state ? 254 : 0;
    hal_zigbee_notify_attribute_changed(cluster->endpoint, ZCL_CLUSTER_ON_OFF,
                                        ZCL_ATTR_ONOFF);
    hal_zigbee_notify_attribute_changed(cluster->endpoint,
                                        ZCL_CLUSTER_LEVEL_CONTROL,
                                        ZCL_ATTR_LEVEL_CURRENT_LEVEL);
#ifdef BSEED_TS0726_BOOT_FIXES
    if (cluster->restoring_from_nv) {
        return;
    }
#endif
    if (cluster->startup_mode == ZCL_START_UP_ONOFF_SET_ONOFF_TOGGLE ||
        cluster->startup_mode == ZCL_START_UP_ONOFF_SET_ONOFF_TO_PREVIOUS) {
        relay_cluster_store_attrs_to_nv(cluster);
    }
}

void relay_cluster_set_binding_intent(zigbee_relay_cluster *cluster,
                                      uint8_t state) {
    state = state ? 1 : 0;
    if (cluster->binding_intent_state == state) {
        if (cluster->indicator_led_mode ==
            ZCL_ONOFF_INDICATOR_MODE_BINDING_INTENT) {
            sync_indicator_led(cluster);
        }
        return;
    }

    cluster->binding_intent_state = state;
    relay_cluster_store_binding_intent_to_nv(cluster);
    hal_zigbee_notify_attribute_changed(cluster->endpoint, ZCL_CLUSTER_ON_OFF,
                                        ZCL_ATTR_ONOFF_BINDING_INTENT_STATE);
    if (cluster->indicator_led_mode ==
        ZCL_ONOFF_INDICATOR_MODE_BINDING_INTENT) {
        sync_indicator_led(cluster);
    }
}

static void relay_cluster_sanitize_startup_mode(zigbee_relay_cluster *cluster) {
    /* PREVIOUS is 0xFF; comparison against it accepts every uint8_t. */
    if (cluster->startup_mode != ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF &&
        cluster->startup_mode != ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON &&
        cluster->startup_mode != ZCL_START_UP_ONOFF_SET_ONOFF_TOGGLE &&
        cluster->startup_mode != ZCL_START_UP_ONOFF_SET_ONOFF_TO_PREVIOUS) {
        cluster->startup_mode = ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF;
    }
}

void relay_cluster_on_write_attr(zigbee_relay_cluster *cluster,
                                 uint16_t attribute_id) {
#ifdef BSEED_RELAY_SCHEDULE
    if (cluster->endpoint == RELAY_SCHEDULE_ENDPOINT &&
        attribute_id == RELAY_SCHEDULE_ATTR) {
        relay_schedule_attribute_written();
        return;
    }
#endif
    if (attribute_id == ZCL_ATTR_ONOFF_PHYSICAL_RELAY_MODE) {
#ifdef BSEED_INCIDENT_JOURNAL
        uint8_t prev_phys = relay_cluster_is_physically_on(cluster);
#endif
        if (cluster->physical_relay_mode >
            ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF) {
            // Keep the committed mode: coercing to ATTACHED would cut mains
            // to a DETACHED_ON smart bulb whose virtual state is OFF.
            relay_cluster_load_physical_mode_from_nv(cluster);
            return;
        }
        relay_cluster_apply_physical_mode(cluster);
        relay_cluster_store_physical_mode_to_nv(cluster);
#ifdef BSEED_INCIDENT_JOURNAL
        uint8_t cur_phys = relay_cluster_is_physically_on(cluster);
        uint8_t rs       = incident_pack_relay_state(
            cluster->relay->on, cur_phys, cluster->protection_tripped,
            cur_phys, cluster->physical_relay_mode);
        incident_journal_record(
            hal_millis(), INCIDENT_TYPE_CONFIG_CHANGED,
            INCIDENT_ORIGIN_ZIGBEE_ATTR, rs,
            (0x06u << 24) | (0x03u << 16) | cluster->physical_relay_mode);
        if (prev_phys != cur_phys) {
            incident_journal_record(
                hal_millis(), INCIDENT_TYPE_RELAY_TRANSITION,
                INCIDENT_ORIGIN_ZIGBEE_ATTR, rs, 0u);
        }
#endif
    }

    if (attribute_id == ZCL_ATTR_START_UP_ONOFF)
        relay_cluster_sanitize_startup_mode(cluster);

#ifdef BSEED_INCIDENT_JOURNAL
    if (attribute_id == ZCL_ATTR_START_UP_ONOFF) {
        uint8_t cur_phys = relay_cluster_is_physically_on(cluster);
        incident_journal_record(
            hal_millis(), INCIDENT_TYPE_CONFIG_CHANGED,
            INCIDENT_ORIGIN_ZIGBEE_ATTR,
            incident_pack_relay_state(cluster->relay->on, cur_phys,
                                      cluster->protection_tripped, cur_phys,
                                      cluster->physical_relay_mode),
            (0x06u << 24) | (0x43u << 16) | cluster->startup_mode);
    }
#endif

    if (attribute_id == ZCL_ATTR_ONOFF_BINDING_INTENT_STATE) {
        cluster->binding_intent_state =
            cluster->binding_intent_state ? 1 : 0;
        relay_cluster_store_binding_intent_to_nv(cluster);
        if (cluster->indicator_led_mode ==
            ZCL_ONOFF_INDICATOR_MODE_BINDING_INTENT) {
            sync_indicator_led(cluster);
        }
    }

    if (attribute_id == ZCL_ATTR_ONOFF_INDICATOR_MODE &&
        cluster->indicator_led_mode > ZCL_ONOFF_INDICATOR_MODE_MAX) {
        cluster->indicator_led_mode = ZCL_ONOFF_INDICATOR_MODE_MANUAL;
    }

    if (attribute_id == ZCL_ATTR_ONOFF_INDICATOR_STATE ||
        cluster->indicator_led_mode != ZCL_ONOFF_INDICATOR_MODE_MANUAL) {
        sync_indicator_led(cluster);
    }

    relay_cluster_store_attrs_to_nv(cluster);
}

typedef struct {
    uint8_t on_off;
    uint8_t startup_mode;
    uint8_t indicator_led_mode;
    uint8_t indicator_led_on;
} zigbee_relay_cluster_config;

#ifdef BSEED_TS0726_BOOT_FIXES
void relay_cluster_store_attrs_to_nv(zigbee_relay_cluster *cluster) {
    // If startup could not read a pre-existing record, NEVER replace it with
    // default indicator/startup fields on an unrelated attribute update.
    if (cluster->relay_nv_read_error) {
        printf("Relay %d: NVM load failed; refusing config overwrite\r\n",
               cluster->relay_idx);
        return;
    }

    zigbee_relay_cluster_config cfg = { 0 };
    cfg.on_off             = cluster->relay->on;
    cfg.startup_mode       = cluster->startup_mode;
    cfg.indicator_led_mode = cluster->indicator_led_mode;
    if (cluster->indicator_led != NULL) {
        cfg.indicator_led_on = cluster->indicator_state;
    }

    uint8_t item = NV_ITEM_RELAY_CLUSTER_DATA(cluster->relay_idx);
    if (hal_nvm_write(item, sizeof(cfg), (uint8_t *)&cfg) !=
        HAL_NVM_SUCCESS) {
        printf("Relay %d: NVM config write failed\r\n", cluster->relay_idx);
        return;
    }
    zigbee_relay_cluster_config check = { 0 };
    if (hal_nvm_read(item, sizeof(check), (uint8_t *)&check) !=
        HAL_NVM_SUCCESS ||
        memcmp(&check, &cfg, sizeof(cfg)) != 0) {
        printf("Relay %d: NVM config readback failed\r\n", cluster->relay_idx);
    }
}

void relay_cluster_load_attrs_from_nv(zigbee_relay_cluster *cluster) {
    zigbee_relay_cluster_config cfg = { 0 };

    cluster->relay_nv_loaded     = false;
    cluster->relay_nv_read_error = false;
    hal_nvm_status_t st = hal_nvm_read(
        NV_ITEM_RELAY_CLUSTER_DATA(cluster->relay_idx),
        sizeof(cfg), (uint8_t *)&cfg);
    if (st != HAL_NVM_SUCCESS) {
        if (st != HAL_NVM_NOT_FOUND) {
            cluster->relay_nv_read_error = true;
            printf("Relay %d: NVM config unreadable, preserving stored bytes\r\n",
                   cluster->relay_idx);
        }
        return;
    }
    cluster->relay_nv_loaded = true;
    cluster->stored_on_off   = cfg.on_off;
    cluster->startup_mode    = cfg.startup_mode;
    relay_cluster_sanitize_startup_mode(cluster);
    cluster->indicator_led_mode = cfg.indicator_led_mode;
    if (cluster->indicator_led_mode > ZCL_ONOFF_INDICATOR_MODE_MAX) {
        cluster->indicator_led_mode = ZCL_ONOFF_INDICATOR_MODE_MANUAL;
    }
    cluster->indicator_state = cfg.indicator_led_on ? 1 : 0;
}

#else
static zigbee_relay_cluster_config nv_config_buffer;

void relay_cluster_store_attrs_to_nv(zigbee_relay_cluster *cluster) {
    nv_config_buffer.on_off             = cluster->relay->on;
    nv_config_buffer.startup_mode       = cluster->startup_mode;
    nv_config_buffer.indicator_led_mode = cluster->indicator_led_mode;
    if (cluster->indicator_led != NULL) {
        nv_config_buffer.indicator_led_on = cluster->indicator_state;
    }

    hal_nvm_write(NV_ITEM_RELAY_CLUSTER_DATA(cluster->relay_idx),
                  sizeof(zigbee_relay_cluster_config),
                  (uint8_t *)&nv_config_buffer);
}

void relay_cluster_load_attrs_from_nv(zigbee_relay_cluster *cluster) {
    hal_nvm_status_t st = hal_nvm_read(
        NV_ITEM_RELAY_CLUSTER_DATA(cluster->relay_idx),
        sizeof(zigbee_relay_cluster_config), (uint8_t *)&nv_config_buffer);

    if (st != HAL_NVM_SUCCESS)
        return;

    cluster->startup_mode = nv_config_buffer.startup_mode;
    relay_cluster_sanitize_startup_mode(cluster);
    cluster->indicator_led_mode = nv_config_buffer.indicator_led_mode;
    if (cluster->indicator_led_mode > ZCL_ONOFF_INDICATOR_MODE_MAX) {
        cluster->indicator_led_mode = ZCL_ONOFF_INDICATOR_MODE_MANUAL;
    }
    cluster->indicator_state = nv_config_buffer.indicator_led_on ? 1 : 0;
}

#endif

void relay_cluster_store_physical_mode_to_nv(
    zigbee_relay_cluster *cluster) {
    hal_nvm_write(NV_ITEM_RELAY_PHYSICAL_MODE(cluster->relay_idx),
                  sizeof(cluster->physical_relay_mode),
                  (uint8_t *)&cluster->physical_relay_mode);
}

void relay_cluster_load_physical_mode_from_nv(
    zigbee_relay_cluster *cluster) {
    cluster->physical_relay_mode = ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED;

    uint8_t          mode = ZCL_ONOFF_PHYSICAL_RELAY_MODE_ATTACHED;
    hal_nvm_status_t st   = hal_nvm_read(
        NV_ITEM_RELAY_PHYSICAL_MODE(cluster->relay_idx), sizeof(mode), &mode);

    if (st == HAL_NVM_SUCCESS &&
        mode <= ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF) {
        cluster->physical_relay_mode = mode;
    }
}

static void relay_cluster_store_binding_intent_to_nv(
    zigbee_relay_cluster *cluster) {
    hal_nvm_write(NV_ITEM_RELAY_BINDING_INTENT(cluster->relay_idx),
                  sizeof(cluster->binding_intent_state),
                  &cluster->binding_intent_state);
}

static bool relay_cluster_load_binding_intent_from_nv(
    zigbee_relay_cluster *cluster) {
    uint8_t          state = 0;
    hal_nvm_status_t st    = hal_nvm_read(
        NV_ITEM_RELAY_BINDING_INTENT(cluster->relay_idx), sizeof(state), &state);

    if (st != HAL_NVM_SUCCESS || state > 1) {
        return false;
    }

    cluster->binding_intent_state = state;
    return true;
}

static bool relay_cluster_nv_write_and_verify(uint8_t item_id, uint16_t size,
                                              const uint8_t *data) {
    if (size > 32) {
        return false;
    }

    if (hal_nvm_write(item_id, size, (uint8_t *)data) != HAL_NVM_SUCCESS) {
        return false;
    }

    uint8_t readback[32];
    if (hal_nvm_read(item_id, size, readback) != HAL_NVM_SUCCESS) {
        return false;
    }

    return memcmp(readback, data, size) == 0;
}

bool relay_cluster_nv_set_indicator_safety(uint8_t relay_idx) {
    // Zeroed fields match the defaults the cluster uses when the NVM record
    // is absent, so writing a fresh record below preserves stock semantics.
    zigbee_relay_cluster_config cfg;

    memset(&cfg, 0, sizeof(cfg));

    hal_nvm_status_t st = hal_nvm_read(NV_ITEM_RELAY_CLUSTER_DATA(relay_idx),
                                       sizeof(cfg), (uint8_t *)&cfg);
    if (st != HAL_NVM_SUCCESS && st != HAL_NVM_NOT_FOUND) {
        return false;
    }

    if (cfg.indicator_led_mode == ZCL_ONOFF_INDICATOR_MODE_MANUAL &&
        cfg.indicator_led_on == 1) {
        return true; // already safe
    }

    cfg.indicator_led_mode = ZCL_ONOFF_INDICATOR_MODE_MANUAL;
    cfg.indicator_led_on   = 1;

    return relay_cluster_nv_write_and_verify(
        NV_ITEM_RELAY_CLUSTER_DATA(relay_idx), sizeof(cfg),
        (const uint8_t *)&cfg);
}

bool relay_cluster_nv_set_indicator_mode(uint8_t relay_idx, uint8_t mode) {
    if (mode > ZCL_ONOFF_INDICATOR_MODE_MAX) {
        return false;
    }

    zigbee_relay_cluster_config cfg;
    memset(&cfg, 0, sizeof(cfg));

    hal_nvm_status_t st = hal_nvm_read(NV_ITEM_RELAY_CLUSTER_DATA(relay_idx),
                                       sizeof(cfg), (uint8_t *)&cfg);
    if (st != HAL_NVM_SUCCESS && st != HAL_NVM_NOT_FOUND) {
        return false;
    }

    if (st == HAL_NVM_SUCCESS && cfg.indicator_led_mode == mode) {
        return true;
    }

    cfg.indicator_led_mode = mode;
    return relay_cluster_nv_write_and_verify(
        NV_ITEM_RELAY_CLUSTER_DATA(relay_idx), sizeof(cfg),
        (const uint8_t *)&cfg);
}

bool relay_cluster_nv_ensure_physical_mode(uint8_t relay_idx, uint8_t mode) {
    // The migration is the explicit authorization to establish this
    // invariant, so ANY other stored value (ATTACHED, DETACHED_OFF or an
    // invalid byte) is overwritten - never silently preserved.
    uint8_t stored = 0;

    hal_nvm_status_t st = hal_nvm_read(NV_ITEM_RELAY_PHYSICAL_MODE(relay_idx),
                                       sizeof(stored), &stored);

    if (st != HAL_NVM_SUCCESS && st != HAL_NVM_NOT_FOUND) {
        return false;
    }

    if (st == HAL_NVM_SUCCESS && stored == mode) {
        return true; // already exactly the required invariant
    }

    return relay_cluster_nv_write_and_verify(
        NV_ITEM_RELAY_PHYSICAL_MODE(relay_idx), sizeof(mode), &mode);
}

bool relay_cluster_nv_ensure_valid_physical_mode(
    uint8_t relay_idx, uint8_t safe_default_mode) {
    if (safe_default_mode > ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF) {
        return false;
    }

    uint8_t          stored = 0;
    hal_nvm_status_t st     = hal_nvm_read(
        NV_ITEM_RELAY_PHYSICAL_MODE(relay_idx), sizeof(stored), &stored);

    if (st == HAL_NVM_SUCCESS &&
        stored <= ZCL_ONOFF_PHYSICAL_RELAY_MODE_DETACHED_OFF) {
        // A valid persisted user choice is authoritative after migration.
        return true;
    }
    if (st != HAL_NVM_SUCCESS && st != HAL_NVM_NOT_FOUND) {
        return false;
    }

    // Missing/corrupt NVM is repaired to the migration's electrically safe
    // default. This is intentionally different from ensure_physical_mode(),
    // which force-establishes an exact invariant during migration/recovery.
    return relay_cluster_nv_write_and_verify(
        NV_ITEM_RELAY_PHYSICAL_MODE(relay_idx), sizeof(safe_default_mode),
        &safe_default_mode);
}

bool relay_cluster_nv_delete_physical_mode(uint8_t relay_idx) {
    // Ignore the delete result: absence is the target state and is verified
    // below regardless of whether the item was there.
    hal_nvm_delete(NV_ITEM_RELAY_PHYSICAL_MODE(relay_idx));

    uint8_t probe = 0;
    return hal_nvm_read(NV_ITEM_RELAY_PHYSICAL_MODE(relay_idx), sizeof(probe),
                        &probe) == HAL_NVM_NOT_FOUND;
}

void relay_cluster_handle_startup_mode(zigbee_relay_cluster *cluster) {
#ifdef BSEED_TS0726_BOOT_FIXES
    // Reuse the already validated snapshot. A second read used to let a
    // transient first-read failure restore the relay but overwrite the LED
    // mode with an in-memory default during the relay-change callback.
    if (!cluster->relay_nv_loaded) {
        return;
    }
    uint8_t prev_on = cluster->stored_on_off;
#else
    hal_nvm_status_t st = hal_nvm_read(
        NV_ITEM_RELAY_CLUSTER_DATA(cluster->relay_idx),
        sizeof(zigbee_relay_cluster_config), (uint8_t *)&nv_config_buffer);

    if (st != HAL_NVM_SUCCESS)
        return;

    uint8_t prev_on = nv_config_buffer.on_off;
#endif

    switch (cluster->startup_mode) {
    case ZCL_START_UP_ONOFF_SET_ONOFF_TO_OFF:
        relay_cluster_off(cluster);
        break;

    case ZCL_START_UP_ONOFF_SET_ONOFF_TO_ON:
        relay_cluster_on(cluster);
        break;

    case ZCL_START_UP_ONOFF_SET_ONOFF_TOGGLE:
        if (prev_on) {
            relay_cluster_off(cluster);
        } else {
            relay_cluster_on(cluster);
        }
        break;

    case ZCL_START_UP_ONOFF_SET_ONOFF_TO_PREVIOUS:
        if (prev_on) {
            relay_cluster_on(cluster);
        } else {
            relay_cluster_off(cluster);
        }
        break;
    }

    // Restore indicator LED state
    sync_indicator_led(cluster);
}
