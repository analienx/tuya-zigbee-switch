#ifndef _BASIC_CLUSTER_H_
#define _BASIC_CLUSTER_H_

#include "hal/zigbee.h"

#include <stddef.h>

#ifdef BSEED_LINK_POLICY
#define BASIC_CLUSTER_LINK_ATTRS        1
#else
#define BASIC_CLUSTER_LINK_ATTRS        0
#endif
#ifdef LED_DIMMING
#define BASIC_CLUSTER_LED_ATTRS         1
#else
#define BASIC_CLUSTER_LED_ATTRS         0
#endif
#ifdef BSEED_INCIDENT_JOURNAL
#define BASIC_CLUSTER_INCIDENT_ATTRS    2
#else
#define BASIC_CLUSTER_INCIDENT_ATTRS    0
#endif

typedef struct {
    uint8_t              deviceEnable;
    char                 manuName[32];
    char                 modelId[32];
    /* 17 base; + 0xFF13 link snapshot; + 0xFF03 LED; + 0xFF14/0xFF15 journal */
    hal_zigbee_attribute attr_infos[17 + BASIC_CLUSTER_LINK_ATTRS +
                                    BASIC_CLUSTER_LED_ATTRS +
                                    BASIC_CLUSTER_INCIDENT_ATTRS];
} zigbee_basic_cluster;

void basic_cluster_add_to_endpoint(zigbee_basic_cluster *cluster,
                                   hal_zigbee_endpoint *endpoint);

void basic_cluster_callback_attr_write_trampoline(uint16_t attribute_id);

hal_zigbee_cmd_result_t basic_cluster_callback_trampoline(
    uint8_t endpoint, uint16_t cluster_id, uint8_t command_id,
    void *cmd_payload, uint16_t cmd_payload_len);

#endif
