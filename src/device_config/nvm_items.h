#ifndef DEVICE_CONFIG_NVM_ITEMS_H_
#define DEVICE_CONFIG_NVM_ITEMS_H_

#define MAX_RELAYS                       5
#define MAX_SWITCHES                     5
#define MAX_COVER_SWITCHES               3
#define MAX_COVERS                       3

#define NV_ITEM_CURRENT_VERSION_IN_NV    1
#define NV_ITEM_DEVICE_CONFIG            2
#define NV_ITEM_BASIC_CLUSTER_DATA       3
// switch_idx and relay_idx below are zero indexes, e.g. first switch has
// switch_idx = 0
#define NV_ITEM_SWITCH_CLUSTER_DATA(switch_idx) \
        (NV_ITEM_BASIC_CLUSTER_DATA + 1 + switch_idx)
#define NV_ITEM_RELAY_CLUSTER_DATA(relay_idx) \
        (NV_ITEM_BASIC_CLUSTER_DATA + MAX_SWITCHES + 1 + relay_idx)
#define NV_ITEM_COVER_SWITCH_CONFIG(cover_switch_idx) \
        (NV_ITEM_BASIC_CLUSTER_DATA + MAX_SWITCHES + MAX_RELAYS + 1 + cover_switch_idx)
#define NV_ITEM_COVER_CONFIG(cover_idx)                                                    \
        (NV_ITEM_BASIC_CLUSTER_DATA + MAX_SWITCHES + MAX_RELAYS + MAX_COVER_SWITCHES + 1 + \
         cover_idx)

// 3 + 5 (switches) + 5 (relays) + 3 (cover switches) + 3 (covers) = 19
// Adding room for future items, so starting from 32
#define NV_ITEM_DEVICE_TYPE                32

#define NV_ITEM_MULTI_PRESS_RESET_COUNT    33
#define NV_ITEM_POLL_CONTROL_CONFIG        34

// Physical relay mode is stored separately from the legacy relay-cluster
// structure so older NVM data remains binary-compatible. Five slots are
// reserved for relay indexes 0..4.
#define NV_ITEM_RELAY_PHYSICAL_MODE(relay_idx)    (35 + (relay_idx))

// Device-specific one-shot migration marker (device_migration.c). Written
// only after every other change the migration makes is complete, so a crash
// mid-migration simply re-runs it on the next boot.
#define NV_ITEM_MIGRATION_MARKER    40

// Locally tracked/intended On/Off state of each switch's binding target.
// Separate storage preserves the legacy relay-cluster NVM record ABI.
#define NV_ITEM_RELAY_BINDING_INTENT(relay_idx)    (41 + (relay_idx))

// Direct-binding command policy for switch indexes 0..4. Separate storage
// keeps the legacy zigbee_switch_cluster_config ABI unchanged.
#define NV_ITEM_SWITCH_BINDING_COMMAND_MODE(switch_idx)    (46 + (switch_idx))

/* Unified V8 metering NVM region.
 *
 * The historical metering fork used 40..44 (and later 51 for protection).
 * Those IDs overlap V7/V8 BSEED dimmer state and MUST NOT be reused by the
 * unified firmware. Four endpoint accumulation slots leave room for generic
 * multi-endpoint devices while the BSEED PM socket uses endpoint 1. */
#define NV_ITEM_ENERGY_ACCUMULATION(endpoint)              (64 + (endpoint) - 1)
#define NV_ITEM_ENERGY_CALIBRATION       68
#define NV_ITEM_OVERLOAD_CONFIG          69
/* Independent Router rescue counter; previously unused APP NVM ID. */
#define NV_ITEM_ROUTER_RESCUE_BUDGET     70
/* Separate slow-lane credit: do not change item 70's four-byte ABI. */
#define NV_ITEM_RECOVERY_WEDGE_CREDIT    71
/* Last controlled recovery reason (versioned 4-byte record; no secrets). */
#define NV_ITEM_RECOVERY_DIAGNOSTIC      72
#define NV_ITEM_RELAY_SCHEDULE           73

/* PM legacy-migration attempt counter. IDs 52..63 are free (51 is a legacy
 * fork record, 40..50 belong to dimmer state). The counter bounds migration
 * retries so poison legacy data can never wedge the boot in a reboot loop;
 * once capped the legacy items are quarantined and the boot proceeds. */
#define NV_ITEM_PM_MIGRATION_ATTEMPTS    52

/* LED brightness (1-byte percent). Separate from NV_ITEM_BASIC_CLUSTER_DATA so
 * the legacy one-byte basic-cluster record keeps its ABI. */
#define NV_ITEM_LED_BRIGHTNESS              53

/* BSEED PM 7-day autonomous incident journal (IDs 80..94, inside NV_MODULE_APP).
 * Disjoint from Telink SDK nv_item_t (0..44, 0x80, 0xFF) and app IDs (1..73). */
#define NV_ITEM_INCIDENT_META               80
#define NV_ITEM_INCIDENT_CRIT_PAGE(slot)    (81 + (slot))
#define NV_ITEM_INCIDENT_TRANS_PAGE(slot)   (91 + (slot))

#endif /* DEVICE_CONFIG_NVM_ITEMS_H_ */
