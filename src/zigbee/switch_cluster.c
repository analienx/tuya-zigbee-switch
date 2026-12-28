#include "switch_cluster.h"
#include "base_components/relay.h"
#include "cluster_common.h"
#include "consts.h"
#include "device_config/nvm_items.h"
#include "hal/nvm.h"

#include "hal/printf_selector.h"
#include "hal/system.h"
#include "hal/tasks.h"
#include "relay_cluster.h"
#include "zigbee_commands.h"
#ifdef BSEED_INCIDENT_JOURNAL
#include "base_components/incident_journal.h"
#endif

const uint8_t  multistate_out_of_service = 0;
const uint8_t  multistate_flags          = 0;
const uint16_t multistate_num_of_states  = 3;

#define MULTISTATE_NOT_PRESSED     0
#define MULTISTATE_PRESS           1
#define MULTISTATE_LONG_PRESS      2
#define MULTISTATE_POSITION_ON     3
#define MULTISTATE_POSITION_OFF    4

extern zigbee_relay_cluster relay_clusters[];
extern uint8_t relay_clusters_cnt;
extern zigbee_switch_cluster switch_clusters[];
extern uint8_t switch_clusters_cnt;

void switch_cluster_on_button_press(zigbee_switch_cluster *cluster);
void switch_cluster_on_button_release(zigbee_switch_cluster *cluster);
void switch_cluster_on_button_long_press(zigbee_switch_cluster *cluster);
static bool switch_cluster_has_valid_relay(
    const zigbee_switch_cluster *cluster);

zigbee_switch_cluster *switch_cluster_by_endpoint[10];

static void sync_switch_indicator_led(zigbee_switch_cluster *cluster) {
    if (cluster->indicator_led == NULL) {
        return;
    }

    if (cluster->relay_mode != ZCL_ONOFF_CONFIGURATION_RELAY_MODE_DETACHED &&
        switch_cluster_has_valid_relay(cluster)) {
        return;
    }

    led_off(cluster->indicator_led);
}

void update_switch_clusters() {
    for (int i = 0; i < switch_clusters_cnt; i++) {
        sync_switch_indicator_led(&switch_clusters[i]);
    }
}

static bool switch_cluster_has_valid_relay(const zigbee_switch_cluster *cluster) {
    return cluster->relay_index > 0 && cluster->relay_index <= relay_clusters_cnt;
}

static void switch_cluster_flash_indicator(zigbee_switch_cluster *cluster) {
    if (cluster->indicator_led == NULL) {
        return;
    }
    // Skip flash when relay is attached — the relay toggle itself changes the
    // indicator, and the blink would race with sync_indicator_led.
    if (cluster->relay_mode != ZCL_ONOFF_CONFIGURATION_RELAY_MODE_DETACHED &&
        switch_cluster_has_valid_relay(cluster)) {
        return;
    }
    // Only flash when LED is idle (not in "not connected" forever-blink)
    if (cluster->indicator_led->blink_times_left == 0) {
        led_blink(cluster->indicator_led, 50, 50, 1);
    }
}

void switch_cluster_store_attrs_to_nv(zigbee_switch_cluster *cluster);
void switch_cluster_load_attrs_from_nv(zigbee_switch_cluster *cluster);
static void switch_cluster_store_binding_command_mode(
    zigbee_switch_cluster *cluster);
static void switch_cluster_load_binding_command_mode(
    zigbee_switch_cluster *cluster);
void switch_cluster_on_write_attr(zigbee_switch_cluster *cluster,
                                  uint16_t attribute_id);

void switch_cluster_report_action(zigbee_switch_cluster *cluster);

void switch_cluster_callback_attr_write_trampoline(uint8_t endpoint,
                                                   uint16_t attribute_id) {
    if (endpoint >= 10 || switch_cluster_by_endpoint[endpoint] == NULL) {
        return;
    }
    switch_cluster_on_write_attr(switch_cluster_by_endpoint[endpoint],
                                 attribute_id);
}

void switch_cluster_add_to_endpoint(zigbee_switch_cluster *cluster,
                                    hal_zigbee_endpoint *endpoint) {
    switch_cluster_by_endpoint[endpoint->endpoint] = cluster;
    cluster->endpoint = endpoint->endpoint;
    switch_cluster_load_attrs_from_nv(cluster);

    cluster->button->on_press =
        (ev_button_callback_t)switch_cluster_on_button_press;
    cluster->button->on_release =
        (ev_button_callback_t)switch_cluster_on_button_release;
    cluster->button->on_long_press =
        (ev_button_callback_t)switch_cluster_on_button_long_press;
    cluster->button->callback_param = cluster;

    SETUP_ATTR(0, ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_TYPE, ZCL_DATA_TYPE_ENUM8,
               ATTR_READONLY, cluster->mode);
    SETUP_ATTR(1, ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_ACTIONS,
               ZCL_DATA_TYPE_ENUM8, ATTR_WRITABLE, cluster->action);
    SETUP_ATTR(2, ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_MODE, ZCL_DATA_TYPE_ENUM8,
               ATTR_WRITABLE, cluster->mode);
    SETUP_ATTR(3, ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_RELAY_MODE,
               ZCL_DATA_TYPE_ENUM8, ATTR_WRITABLE, cluster->relay_mode);
    SETUP_ATTR(4, ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_RELAY_INDEX,
               ZCL_DATA_TYPE_UINT8, ATTR_WRITABLE, cluster->relay_index);
    SETUP_ATTR(5, ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_LONG_PRESS_DUR,
               ZCL_DATA_TYPE_UINT16, ATTR_WRITABLE,
               cluster->button->long_press_duration_ms);
    SETUP_ATTR(6, ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_LEVEL_MOVE_RATE,
               ZCL_DATA_TYPE_UINT8, ATTR_WRITABLE, cluster->level_move_rate);
    SETUP_ATTR(7, ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_BINDING_MODE,
               ZCL_DATA_TYPE_ENUM8, ATTR_WRITABLE, cluster->binded_mode);
    SETUP_ATTR(8, ZCL_ATTR_ONOFF_CONFIGURATION_BINDING_COMMAND_MODE,
               ZCL_DATA_TYPE_ENUM8, ATTR_WRITABLE,
               cluster->binding_command_mode);

    // Configuration
    endpoint->clusters[endpoint->cluster_count].cluster_id =
        ZCL_CLUSTER_ON_OFF_SWITCH_CONFIG;
    endpoint->clusters[endpoint->cluster_count].attribute_count = 9;
    endpoint->clusters[endpoint->cluster_count].attributes      = cluster->attr_infos;
    endpoint->clusters[endpoint->cluster_count].is_server       = 1;
    endpoint->cluster_count++;

    // Output ON OFF to bind to other devices
    endpoint->clusters[endpoint->cluster_count].cluster_id      = ZCL_CLUSTER_ON_OFF;
    endpoint->clusters[endpoint->cluster_count].attribute_count = 0;
    endpoint->clusters[endpoint->cluster_count].attributes      = NULL;
    endpoint->clusters[endpoint->cluster_count].is_server       = 0;
    endpoint->cluster_count++;

    SETUP_ATTR_FOR_TABLE(cluster->multistate_attr_infos, 0,
                         ZCL_ATTR_MULTISTATE_INPUT_NUMBER_OF_STATES,
                         ZCL_DATA_TYPE_UINT16, ATTR_READONLY,
                         multistate_num_of_states);
    SETUP_ATTR_FOR_TABLE(cluster->multistate_attr_infos, 1,
                         ZCL_ATTR_MULTISTATE_INPUT_OUT_OF_SERVICE,
                         ZCL_DATA_TYPE_BOOLEAN, ATTR_READONLY,
                         multistate_out_of_service);
    SETUP_ATTR_FOR_TABLE(cluster->multistate_attr_infos, 2,
                         ZCL_ATTR_MULTISTATE_INPUT_PRESENT_VALUE,
                         ZCL_DATA_TYPE_UINT16, ATTR_READONLY,
                         cluster->multistate_state);
    SETUP_ATTR_FOR_TABLE(cluster->multistate_attr_infos, 3,
                         ZCL_ATTR_MULTISTATE_INPUT_STATUS_FLAGS,
                         ZCL_DATA_TYPE_BITMAP8, ATTR_READONLY, multistate_flags);

    // Output
    endpoint->clusters[endpoint->cluster_count].cluster_id =
        ZCL_CLUSTER_MULTISTATE_INPUT_BASIC;
    endpoint->clusters[endpoint->cluster_count].attribute_count = 4;
    endpoint->clusters[endpoint->cluster_count].attributes      =
        cluster->multistate_attr_infos;
    endpoint->clusters[endpoint->cluster_count].is_server = 1;
    endpoint->cluster_count++;

    // Output Level for other devices
    endpoint->clusters[endpoint->cluster_count].cluster_id =
        ZCL_CLUSTER_LEVEL_CONTROL;
    endpoint->clusters[endpoint->cluster_count].attribute_count = 0;
    endpoint->clusters[endpoint->cluster_count].attributes      = NULL;
    endpoint->clusters[endpoint->cluster_count].is_server       = 0;
    endpoint->cluster_count++;
}

// Perform the relay action for ON position (position 1 in ZCL docs)
void switch_cluster_relay_action_on(zigbee_switch_cluster *cluster) {
    if (!switch_cluster_has_valid_relay(cluster))
        return;

    zigbee_relay_cluster *relay_cluster =
        &relay_clusters[cluster->relay_index - 1];

#ifdef BSEED_INCIDENT_JOURNAL
    incident_journal_set_pending_origin(INCIDENT_ORIGIN_LOCAL_BUTTON);
#endif
    switch (cluster->action) {
    case ZCL_ONOFF_CONFIGURATION_SWITCH_ACTION_ONOFF:
        relay_cluster_on(relay_cluster);
        break;
    case ZCL_ONOFF_CONFIGURATION_SWITCH_ACTION_OFFON:
        relay_cluster_off(relay_cluster);
        break;
    case ZCL_ONOFF_CONFIGURATION_SWITCH_ACTION_TOGGLE_SIMPLE:
        relay_cluster_toggle(relay_cluster);
        break;
    }
}

// Perform the relay action for OFF position (position 2 in ZCL docs)
void switch_cluster_relay_action_off(zigbee_switch_cluster *cluster) {
    if (!switch_cluster_has_valid_relay(cluster))
        return;

    zigbee_relay_cluster *relay_cluster =
        &relay_clusters[cluster->relay_index - 1];

#ifdef BSEED_INCIDENT_JOURNAL
    incident_journal_set_pending_origin(INCIDENT_ORIGIN_LOCAL_BUTTON);
#endif
    switch (cluster->action) {
    case ZCL_ONOFF_CONFIGURATION_SWITCH_ACTION_ONOFF:
        relay_cluster_off(relay_cluster);
        break;
    case ZCL_ONOFF_CONFIGURATION_SWITCH_ACTION_OFFON:
        relay_cluster_on(relay_cluster);
        break;
    case ZCL_ONOFF_CONFIGURATION_SWITCH_ACTION_TOGGLE_SIMPLE:
        relay_cluster_toggle(relay_cluster);
        break;
    }
}

// Update the independent binding-intent latch only after a command was accepted
// for an actually configured binding. The latch represents local command
// intent; it is deliberately not a claim about remote target state.
static void switch_cluster_apply_binding_intent(
    zigbee_switch_cluster *cluster, uint8_t cmd_id) {
    if (!switch_cluster_has_valid_relay(cluster)) {
        return;
    }

    zigbee_relay_cluster *relay_cluster =
        &relay_clusters[cluster->relay_index - 1];

    switch (cmd_id) {
    case ZCL_CMD_ONOFF_ON:
        relay_cluster_set_binding_intent(relay_cluster, 1);
        break;
    case ZCL_CMD_ONOFF_OFF:
        relay_cluster_set_binding_intent(relay_cluster, 0);
        break;
    case ZCL_CMD_ONOFF_TOGGLE:
        relay_cluster_set_binding_intent(
            relay_cluster, !relay_cluster->binding_intent_state);
        break;
    default:
        break;
    }
}

static bool switch_cluster_send_binding_onoff(
    zigbee_switch_cluster *cluster, uint8_t cmd_id) {
    if (hal_zigbee_get_network_status() != HAL_ZIGBEE_NETWORK_JOINED ||
        !hal_zigbee_has_binding(cluster->endpoint, ZCL_CLUSTER_ON_OFF)) {
        return false;
    }

    hal_zigbee_cmd c = build_onoff_cmd(cluster->endpoint, cmd_id);
    if (hal_zigbee_send_cmd_to_bindings(&c) != HAL_ZIGBEE_OK) {
        return false;
    }

    switch_cluster_apply_binding_intent(cluster, cmd_id);
    return true;
}

static void switch_cluster_binding_action(
    zigbee_switch_cluster *cluster, bool position_on) {
    if (cluster->binded_mode == ZCL_ONOFF_CONFIGURATION_BINDED_MODE_DISABLED) {
        return;
    }

    uint8_t cmd_id;

    switch (cluster->binding_command_mode) {
    case ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_ONOFF:
        cmd_id = position_on ? ZCL_CMD_ONOFF_ON : ZCL_CMD_ONOFF_OFF;
        break;

    case ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_OFFON:
        cmd_id = position_on ? ZCL_CMD_ONOFF_OFF : ZCL_CMD_ONOFF_ON;
        break;

    case ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_TOGGLE:
        cmd_id = ZCL_CMD_ONOFF_TOGGLE;
        break;

    case ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_MATCH_LOCAL_STATE:
    case ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_OPPOSITE_LOCAL_STATE:
        if (!switch_cluster_has_valid_relay(cluster)) {
            cmd_id = ZCL_CMD_ONOFF_TOGGLE;
        } else {
            zigbee_relay_cluster *relay_cluster =
                &relay_clusters[cluster->relay_index - 1];
            const bool logical_on = relay_cluster->relay->on != 0;
            const bool sync       =
                cluster->binding_command_mode ==
                ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_MATCH_LOCAL_STATE;
            const bool intended_on = sync ? logical_on : !logical_on;
            cmd_id = intended_on ? ZCL_CMD_ONOFF_ON : ZCL_CMD_ONOFF_OFF;
        }
        break;

    default:
        return;
    }

    (void)switch_cluster_send_binding_onoff(cluster, cmd_id);
}

// Send OnOff command to bound device based on ON position (position 1).
void switch_cluster_binding_action_on(zigbee_switch_cluster *cluster) {
    switch_cluster_binding_action(cluster, true);
}

// Send OnOff command to bound device based on OFF position (position 2).
void switch_cluster_binding_action_off(zigbee_switch_cluster *cluster) {
    switch_cluster_binding_action(cluster, false);
}

void switch_cluster_level_stop(zigbee_switch_cluster *cluster) {
    if (cluster->binded_mode == ZCL_ONOFF_CONFIGURATION_BINDED_MODE_DISABLED) {
        return;
    }
    if (hal_zigbee_get_network_status() != HAL_ZIGBEE_NETWORK_JOINED ||
        !hal_zigbee_has_binding(cluster->endpoint, ZCL_CLUSTER_LEVEL_CONTROL)) {
        return;
    }

    hal_zigbee_cmd c = build_level_stop_onoff_cmd(cluster->endpoint);
    (void)hal_zigbee_send_cmd_to_bindings(&c);
}

void switch_cluster_level_control(zigbee_switch_cluster *cluster) {
    if (cluster->binded_mode == ZCL_ONOFF_CONFIGURATION_BINDED_MODE_DISABLED) {
        return;
    }
    if (hal_zigbee_get_network_status() != HAL_ZIGBEE_NETWORK_JOINED ||
        !hal_zigbee_has_binding(cluster->endpoint, ZCL_CLUSTER_LEVEL_CONTROL)) {
        return;
    }

    hal_zigbee_cmd c = build_level_move_onoff_cmd(cluster->endpoint,
                                                  cluster->level_move_direction,
                                                  cluster->level_move_rate);
    if (hal_zigbee_send_cmd_to_bindings(&c) == HAL_ZIGBEE_OK &&
        switch_cluster_has_valid_relay(cluster)) {
        // MoveWithOnOff has "turn/keep the target on while moving" intent.
        // StopWithOnOff above intentionally does not change this latch.
        relay_cluster_set_binding_intent(
            &relay_clusters[cluster->relay_index - 1], 1);
    }

    if (cluster->level_move_direction == ZCL_LEVEL_MOVE_DOWN) {
        cluster->level_move_direction = ZCL_LEVEL_MOVE_UP;
    } else {
        cluster->level_move_direction = ZCL_LEVEL_MOVE_DOWN;
    }
}

void switch_cluster_on_button_press(zigbee_switch_cluster *cluster) {
    switch_cluster_flash_indicator(cluster);

    if (cluster->mode == ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_TOGGLE) {
        // Toggle does not support modes (RISE, SHORT, LONG)
        if (cluster->relay_mode != ZCL_ONOFF_CONFIGURATION_RELAY_MODE_DETACHED) {
            switch_cluster_relay_action_on(cluster);
        }
        switch_cluster_binding_action_on(cluster);
        cluster->multistate_state = MULTISTATE_POSITION_ON;
        hal_zigbee_notify_attribute_changed(
            cluster->endpoint, ZCL_CLUSTER_MULTISTATE_INPUT_BASIC,
            ZCL_ATTR_MULTISTATE_INPUT_PRESENT_VALUE);
        return;
    }

    if (cluster->relay_mode == ZCL_ONOFF_CONFIGURATION_RELAY_MODE_RISE) {
        switch_cluster_relay_action_on(cluster);
    }

    if (cluster->binded_mode == ZCL_ONOFF_CONFIGURATION_BINDED_MODE_RISE) {
        switch_cluster_binding_action_on(cluster);
    }

    cluster->multistate_state = MULTISTATE_PRESS;
    hal_zigbee_notify_attribute_changed(cluster->endpoint,
                                        ZCL_CLUSTER_MULTISTATE_INPUT_BASIC,
                                        ZCL_ATTR_MULTISTATE_INPUT_PRESENT_VALUE);
}

void switch_cluster_on_button_release(zigbee_switch_cluster *cluster) {
    if (cluster->mode == ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_TOGGLE) {
        // Only flash on release for toggles,
        // for momentary flash on press only
        switch_cluster_flash_indicator(cluster);
    }

    if (cluster->mode == ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_TOGGLE) {
        // Toggle does not support modes (RISE, SHORT, LONG)
        if (cluster->relay_mode != ZCL_ONOFF_CONFIGURATION_RELAY_MODE_DETACHED) {
            switch_cluster_relay_action_off(cluster);
        }
        switch_cluster_binding_action_off(cluster);
        cluster->multistate_state = MULTISTATE_POSITION_OFF;
        hal_zigbee_notify_attribute_changed(
            cluster->endpoint, ZCL_CLUSTER_MULTISTATE_INPUT_BASIC,
            ZCL_ATTR_MULTISTATE_INPUT_PRESENT_VALUE);
        return;
    }

    if (cluster->multistate_state == MULTISTATE_NOT_PRESSED) {
        // Release of a press never seen (held since boot, see btn_init()).
        return;
    }

    if (cluster->multistate_state != MULTISTATE_LONG_PRESS) {
        if (cluster->relay_mode == ZCL_ONOFF_CONFIGURATION_RELAY_MODE_SHORT) {
            switch_cluster_relay_action_on(cluster);
        }
        if (cluster->binded_mode == ZCL_ONOFF_CONFIGURATION_BINDED_MODE_SHORT) {
            switch_cluster_binding_action_on(cluster);
        }
    } else {
        // This is end of long press, send zcl_level stop
        switch_cluster_level_stop(cluster);
    }

    cluster->multistate_state = MULTISTATE_NOT_PRESSED;
    hal_zigbee_notify_attribute_changed(cluster->endpoint,
                                        ZCL_CLUSTER_MULTISTATE_INPUT_BASIC,
                                        ZCL_ATTR_MULTISTATE_INPUT_PRESENT_VALUE);
}

void switch_cluster_on_button_long_press(zigbee_switch_cluster *cluster) {
    if (cluster->mode == ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_TOGGLE) {
        // Toggle does not support modes (RISE, SHORT, LONG)
        return;
    }

    if (cluster->relay_mode == ZCL_ONOFF_CONFIGURATION_RELAY_MODE_LONG) {
        if (switch_cluster_has_valid_relay(cluster)) {
#ifdef BSEED_INCIDENT_JOURNAL
            incident_journal_set_pending_origin(INCIDENT_ORIGIN_LOCAL_BUTTON);
#endif
            relay_cluster_toggle(&relay_clusters[cluster->relay_index - 1]);
        }
    }

    if (cluster->binded_mode == ZCL_ONOFF_CONFIGURATION_BINDED_MODE_LONG) {
        switch_cluster_binding_action_on(cluster);
    }

    switch_cluster_level_control(cluster);

    cluster->multistate_state = MULTISTATE_LONG_PRESS;
    hal_zigbee_notify_attribute_changed(cluster->endpoint,
                                        ZCL_CLUSTER_MULTISTATE_INPUT_BASIC,
                                        ZCL_ATTR_MULTISTATE_INPUT_PRESENT_VALUE);
}

void synchronize_multistate_state(zigbee_switch_cluster *cluster) {
    if (cluster->mode == ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_TOGGLE) {
        if (cluster->button->pressed) {
            cluster->multistate_state = MULTISTATE_POSITION_ON;
        } else {
            cluster->multistate_state = MULTISTATE_POSITION_OFF;
        }
    } else if (cluster->multistate_state == MULTISTATE_POSITION_ON ||
               cluster->multistate_state == MULTISTATE_POSITION_OFF) {
        // Momentary state tracks the presses this cluster saw. A contact
        // already closed when leaving toggle mode is not one: its pending
        // long press is cancelled and its release ignored, as at boot.
        cluster->button->long_pressed = cluster->button->pressed;
        cluster->multistate_state     = MULTISTATE_NOT_PRESSED;
    }
    hal_zigbee_notify_attribute_changed(cluster->endpoint,
                                        ZCL_CLUSTER_MULTISTATE_INPUT_BASIC,
                                        ZCL_ATTR_MULTISTATE_INPUT_PRESENT_VALUE);
}

// Unsupported values fall back the same way on a write as at boot, so a
// setting never changes meaning after a restart.
static void switch_cluster_sanitize_modes(zigbee_switch_cluster *cluster) {
    if (cluster->mode > ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY_NC) {
        cluster->mode = ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_TOGGLE;
    }
    if (cluster->relay_mode > ZCL_ONOFF_CONFIGURATION_RELAY_MODE_SHORT) {
        cluster->relay_mode = ZCL_ONOFF_CONFIGURATION_RELAY_MODE_SHORT;
    }
    if (cluster->binded_mode > ZCL_ONOFF_CONFIGURATION_BINDED_MODE_SHORT) {
        cluster->binded_mode = ZCL_ONOFF_CONFIGURATION_BINDED_MODE_DISABLED;
    }
}

void switch_cluster_on_write_attr(zigbee_switch_cluster *cluster,
                                  uint16_t attribute_id) {
    printf("Index at write attr: %d\r\n", cluster->switch_idx);
    switch_cluster_sanitize_modes(cluster);

    if (attribute_id == ZCL_ATTR_ONOFF_CONFIGURATION_BINDING_COMMAND_MODE) {
        if (cluster->binding_command_mode >
            ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_MAX) {
            cluster->binding_command_mode =
                ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_TOGGLE;
        }
        switch_cluster_store_binding_command_mode(cluster);
        return;
    }

    if (attribute_id == ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_ACTIONS) {
        // Preserve the historical/generic contract: standard action writes
        // 0..2 also choose the same direct-binding command policy. If an old
        // BSEED client writes legacy 3/4, retain that intent in custom 0xff06
        // while normalizing standard SwitchActions back to Toggle.
        const uint8_t requested_action = cluster->action;
        if (requested_action <=
            ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_MAX) {
            cluster->binding_command_mode = requested_action;
            switch_cluster_store_binding_command_mode(cluster);
        }
        if (cluster->action >
            ZCL_ONOFF_CONFIGURATION_SWITCH_ACTION_TOGGLE_SIMPLE) {
            cluster->action =
                ZCL_ONOFF_CONFIGURATION_SWITCH_ACTION_TOGGLE_SIMPLE;
        }
    }

    if (attribute_id == ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_LONG_PRESS_DUR &&
        cluster->button->long_press_duration_ms < 100u) {
        cluster->button->long_press_duration_ms = 800u;
    }
    if (attribute_id == ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_RELAY_INDEX) {
        if (relay_clusters_cnt == 0) {
            cluster->relay_index = 0;
        } else if (cluster->relay_index < 1 || cluster->relay_index > relay_clusters_cnt) {
            cluster->relay_index = 1;
        }
    }
    if (attribute_id == ZCL_ATTR_ONOFF_CONFIGURATION_SWITCH_MODE) {
        button_t *button            = cluster->button;
        uint8_t   pressed_when_high =
            button->active_high ^
            (cluster->mode == ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY_NC);
        if (button->pressed_when_high != pressed_when_high) {
            // Re-read the settled level under the new polarity, as btn_init
            // does; as at boot, a contact closed now is not a press.
            button->pressed_when_high = pressed_when_high;
            button->pressed           = button->debounce_last_state == pressed_when_high;
            button->long_pressed      = button->pressed;
            cluster->multistate_state = MULTISTATE_NOT_PRESSED;
        }
        synchronize_multistate_state(cluster);
    }
    switch_cluster_store_attrs_to_nv(cluster);
}

zigbee_switch_cluster_config nv_config_buffer;

void switch_cluster_store_attrs_to_nv(zigbee_switch_cluster *cluster) {
    nv_config_buffer.action      = cluster->action;
    nv_config_buffer.mode        = cluster->mode;
    nv_config_buffer.relay_index = cluster->relay_index;
    nv_config_buffer.relay_mode  = cluster->relay_mode;
    nv_config_buffer.button_long_press_duration =
        cluster->button->long_press_duration_ms;
    nv_config_buffer.level_move_rate = cluster->level_move_rate;
    nv_config_buffer.binded_mode     = cluster->binded_mode;
    hal_nvm_write(NV_ITEM_SWITCH_CLUSTER_DATA(cluster->switch_idx),
                  sizeof(zigbee_switch_cluster_config),
                  (uint8_t *)&nv_config_buffer);
}

static void switch_cluster_store_binding_command_mode(
    zigbee_switch_cluster *cluster) {
    hal_nvm_write(NV_ITEM_SWITCH_BINDING_COMMAND_MODE(cluster->switch_idx),
                  sizeof(cluster->binding_command_mode),
                  &cluster->binding_command_mode);
}

static void switch_cluster_load_binding_command_mode(
    zigbee_switch_cluster *cluster) {
    uint8_t          stored = ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_TOGGLE;
    hal_nvm_status_t st     = hal_nvm_read(
        NV_ITEM_SWITCH_BINDING_COMMAND_MODE(cluster->switch_idx),
        sizeof(stored), &stored);

    if (st == HAL_NVM_SUCCESS &&
        stored <= ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_MAX) {
        cluster->binding_command_mode = stored;
    } else {
        // Compatibility migration from v5 and earlier: 0..2 keep their
        // standard meaning; legacy 3/4 become the new custom policy.
        if (cluster->action <=
            ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_MAX) {
            cluster->binding_command_mode = cluster->action;
        } else {
            cluster->binding_command_mode =
                ZCL_ONOFF_CONFIGURATION_BINDING_COMMAND_TOGGLE;
        }
        switch_cluster_store_binding_command_mode(cluster);
    }

    // The standard on-wire SwitchActions attribute must never expose legacy
    // BSEED 3/4 values after this firmware boots. Relay behavior for those
    // legacy modes was toggle, so Toggle is a behavior-preserving migration.
    if (cluster->action >
        ZCL_ONOFF_CONFIGURATION_SWITCH_ACTION_TOGGLE_SIMPLE) {
        cluster->action = ZCL_ONOFF_CONFIGURATION_SWITCH_ACTION_TOGGLE_SIMPLE;
        switch_cluster_store_attrs_to_nv(cluster);
    }
}

void switch_cluster_load_attrs_from_nv(zigbee_switch_cluster *cluster) {
    hal_nvm_status_t st = hal_nvm_read(
        NV_ITEM_SWITCH_CLUSTER_DATA(cluster->switch_idx),
        sizeof(zigbee_switch_cluster_config), (uint8_t *)&nv_config_buffer);

    if (st != HAL_NVM_SUCCESS) {
        printf("No switch config in NV, using defaults\r\n");
        // Preserve parser-provided relay_index/relay_mode defaults exactly as
        // older firmware did; only initialize the new independent policy.
        switch_cluster_load_binding_command_mode(cluster);
        return;
    } else {
        cluster->action      = nv_config_buffer.action;
        cluster->mode        = nv_config_buffer.mode;
        cluster->relay_index = nv_config_buffer.relay_index;
        cluster->relay_mode  = nv_config_buffer.relay_mode;
        cluster->button->long_press_duration_ms =
            nv_config_buffer.button_long_press_duration;
        cluster->level_move_rate = nv_config_buffer.level_move_rate;
        cluster->binded_mode     = nv_config_buffer.binded_mode;
    }

    // Sanitize corrupt persisted settings before button timers or routing use.
    if (cluster->button->long_press_duration_ms < 100u) {
        cluster->button->long_press_duration_ms = 800u;
    }
    switch_cluster_sanitize_modes(cluster);
    // A written NC mode sets this polarity. btn_init() already latched the
    // contact under the config polarity, so re-latch it as btn_init() does.
    if (cluster->mode == ZCL_ONOFF_CONFIGURATION_SWITCH_TYPE_MOMENTARY_NC) {
        cluster->button->pressed_when_high = !cluster->button->active_high;
        cluster->button->pressed           = cluster->button->debounce_last_state ==
                                             cluster->button->pressed_when_high;
        cluster->button->long_pressed      = cluster->button->pressed;
    }
    // Validate relay_index to prevent out-of-bounds access.
    if (relay_clusters_cnt == 0) {
        cluster->relay_index = 0;
    } else if (cluster->relay_index < 1 || cluster->relay_index > relay_clusters_cnt) {
        printf("Invalid relay_index %d in NV, resetting to default\r\n",
               cluster->relay_index);
        cluster->relay_index = cluster->switch_idx + 1;
    }

    switch_cluster_load_binding_command_mode(cluster);
}
