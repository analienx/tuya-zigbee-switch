#ifndef RELAY_SCHEDULE_H_
#define RELAY_SCHEDULE_H_

#include "relay_cluster.h"

#define RELAY_SCHEDULE_ENDPOINT        2
#define RELAY_SCHEDULE_TIME_CLUSTER    0x000a
#define RELAY_SCHEDULE_ATTR            0xff05
#define RELAY_SCHEDULE_CAPACITY        35

/* One relay schedule on the supported TS011F boards. The first byte is the
* ZCL short octet string length, followed by version, count and entries. */
extern uint8_t  relay_schedule_attribute[RELAY_SCHEDULE_CAPACITY];
extern uint32_t relay_schedule_holdover;
#define RELAY_SCHEDULE_HOLDOVER_ATTR       0xff06
#ifdef BSEED_INCIDENT_JOURNAL
#define RELAY_SCHEDULE_TIME_SYNC_ALWAYS    1
#else
#define RELAY_SCHEDULE_TIME_SYNC_ALWAYS    0
#endif

void relay_schedule_init(zigbee_relay_cluster *cluster);
void relay_schedule_attribute_written(void);
bool relay_schedule_enabled(void);
bool relay_schedule_take_sync_request(void);
bool relay_schedule_preserve_clock(uint32_t now);
bool relay_schedule_accept_time(const uint8_t *payload, uint16_t length,
                                uint32_t now);
void relay_schedule_tick(uint32_t now);

#endif
