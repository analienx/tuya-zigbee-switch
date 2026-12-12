/* ZG-204ZL liveness. The regular app pass owns these deadlines.
 * Each accepted request borrows the existing fast-poll window. */
#define ZG_PROBE_WINDOW 5000u
#define ZG_PROBE_IDLE 300000u
#define ZG_RESET_DAY 86400000u
#define ZG_ROUTE_SILENCE 28800000u
#define ZG_ROUTE_COOLDOWN 21600000u

enum { ZG_IDLE, ZG_COORD_WAIT, ZG_PARENT_DUE, ZG_PARENT_WAIT, ZG_ROUTE_DUE };
enum { ZG_TRIGGER_NONE, ZG_TRIGGER_SDK, ZG_TRIGGER_PROBE, ZG_TRIGGER_RESET, ZG_TRIGGER_ROUTE };
enum { ZG_PARENT_UNTESTED, ZG_PARENT_RESPONDED, ZG_PARENT_UNREACHABLE };
enum { ZG_REJOIN_NONE, ZG_REJOIN_PENDING, ZG_REJOIN_FAILED, ZG_REJOIN_JOINED };

static u32 livenessDue = ZG_PROBE_IDLE;
static u32 coordinatorSeenAt;
static u32 outageStartedAt;
static u32 routeRepairAt;
static u16 probeAddress;
static u8 probeState, probeSequence, coordinatorFailures, parentProbeResult;
static u8 recoveryTrigger, rejoinResult, coordinatorBackoff;
static bool parentMissed;
static bool coordinatorSeen, resetUptimeReached;
u8 zg_boot_reason = 0;
static bool liveness_fast_poll(void);

static __attribute__((noinline)) void liveness_backoff(void) {
    static const u8 minutes[] = {2, 4, 8, 15, 30};
    livenessDue = rtcMs + 60000u * minutes[coordinatorBackoff];
    if (coordinatorBackoff < sizeof(minutes) - 1) ++coordinatorBackoff;
}

static void liveness_received(void) {
    coordinatorSeen = true;
    coordinatorSeenAt = rtcMs;
    coordinatorFailures = coordinatorBackoff = 0;
    parentMissed = false;
    probeState = ZG_IDLE;
    livenessDue = rtcMs + ZG_PROBE_IDLE;
}

static void liveness_route_check(void) {
    /* A direct child has no separate router to probe. Apply the same
     * prolonged-silence limit even when the parent address is unknown. */
    if (rtcMs - coordinatorSeenAt >= ZG_ROUTE_SILENCE &&
        rtcMs - routeRepairAt >= ZG_ROUTE_COOLDOWN) {
        probeState = ZG_ROUTE_DUE;
        livenessDue = rtcMs;
    } else {
        probeState = ZG_IDLE;
        liveness_backoff();
    }
}

static void liveness_response(void *value) {
    const zdo_zdpDataInd_t *response = value;
    if (!response || (probeState != ZG_COORD_WAIT && probeState != ZG_PARENT_WAIT) ||
        (s32)(rtcMs - livenessDue) >= 0 || response->status != ZDO_SUCCESS ||
        response->src_addr != probeAddress || response->seq_num != probeSequence ||
        response->clusterId != NODE_DESC_RSP_CLID)
        return;
    if (probeState == ZG_COORD_WAIT) {
        liveness_received();
    } else {
        parentMissed = false;
        parentProbeResult = ZG_PARENT_RESPONDED;
        liveness_route_check();
    }
}

static void liveness_track_outage(u8 trigger) {
    if (parentOutage) return;
    parent_lost();
    outageStartedAt = rtcMs;
    recoveryTrigger = trigger;
    rejoinResult = ZG_REJOIN_PENDING;
    probeState = ZG_IDLE;
}

static void liveness_outage(u8 trigger) {
    if (parentOutage) return;
    liveness_track_outage(trigger);
    parentAttempts = rj_step = 0;
#if !USE_BLE
    rj_secMode = REJOIN_SECURITY;
#endif
}

static void liveness_recover(u8 trigger) {
    liveness_outage(trigger);
    g_sensorAppCtx.linkDown = true;
    app_rejoinSchedule(100);
}

static void liveness_joined(void) {
    probeState = ZG_IDLE;
    livenessDue = rtcMs + (parentOutage ? 120000u : ZG_PROBE_IDLE);
    coordinatorFailures = coordinatorBackoff = 0;
    parentMissed = false;
    if (parentOutage) rejoinResult = ZG_REJOIN_JOINED;
}

static void liveness_disconnected(void) {
    probeState = ZG_IDLE;
    coordinatorFailures = coordinatorBackoff = 0;
    parentMissed = false;
    livenessDue = rtcMs + ZG_PROBE_IDLE;
}

static void liveness_diagnostics(void) {
    u16 minutes = parent_age_minutes(coordinatorSeenAt, coordinatorSeen);
    zg_parent_link[11] = zg_boot_reason == 2 && !recoveryTrigger ? ZG_TRIGGER_RESET : recoveryTrigger;
    zg_parent_link[12] = rejoinResult;
    zg_parent_link[16] = parentProbeResult;
    zg_parent_link[17] = coordinatorFailures;
    zg_parent_link[18] = minutes;
    zg_parent_link[19] = minutes >> 8;
    zg_parent_link[20] = analog_read(DEEP_ANA_REG1) & 0x7f;
    zg_parent_link[21] = zg_boot_reason;
}

/* 0x3a is reserved for the SDK's frame-counter flag and 0x3c for PM.
 * 0x3b survives a software reset without an NV write. Bit 7 is consumed
 * once at boot. Bits 0..6 count liveness resets since power-on. */
static void liveness_reset(void) {
    u8 count = analog_read(DEEP_ANA_REG1) & 0x7f;
    analog_write(DEEP_ANA_REG1, 0x80 | (count == 0x7f ? count : count + 1));
    zb_resetDevice();
}

static void liveness_service(void) {
    if (rtcMs >= ZG_RESET_DAY) resetUptimeReached = true;
#ifdef ZCL_OTA
    if (zcl_attr_imageUpgradeStatus != 0) return;
#endif
    if (zb_isDeviceFactoryNew()) return;
    if (g_sensorAppCtx.linkDown) {
        /* A failed startup or commissioning callback can leave the app
         * down without a parent-loss indication or an owned retry. */
        liveness_track_outage(ZG_TRIGGER_SDK);
        app_rejoinSchedule(100);
        if (parentOutage && resetUptimeReached &&
            rtcMs - coordinatorSeenAt >= 21600000u &&
            rtcMs - outageStartedAt >= 7200000u && !app_rejoinBusy()) {
            recoveryTrigger = ZG_TRIGGER_RESET;
            liveness_reset();
        }
        return;
    }
    if ((s32)(rtcMs - livenessDue) < 0) return;

    if (probeState == ZG_COORD_WAIT) {
        probeState = ZG_IDLE;
        if (coordinatorFailures < 3) ++coordinatorFailures;
        if (coordinatorFailures < 3) {
            livenessDue = rtcMs + (coordinatorFailures == 1 ? 30000u : 60000u);
            return;
        }
        if (!parentAddress || parentAddress == ZG_PARENT_UNKNOWN) {
            liveness_route_check();
            return;
        }
        probeState = ZG_PARENT_DUE;
    } else if (probeState == ZG_PARENT_WAIT) {
        if (!parentMissed) {
            parentMissed = true;
            probeState = ZG_PARENT_DUE;
            livenessDue = rtcMs + 10000u;
            return;
        }
        parentProbeResult = ZG_PARENT_UNREACHABLE;
        liveness_recover(ZG_TRIGGER_PROBE);
        return;
    }

    if (app_rejoinBusy()) return;
    /* A missed loss indication makes app_fastPollWindow silently refuse.
     * Reconcile with the SDK before trying to open a receive window. */
    if (!zb_isDeviceJoinedNwk()) {
        liveness_recover(ZG_TRIGGER_SDK);
        return;
    }
    if (probeState == ZG_ROUTE_DUE) {
        routeRepairAt = rtcMs;
        liveness_recover(ZG_TRIGGER_ROUTE);
        return;
    }
    if (!liveness_fast_poll()) return;
    probeAddress = probeState == ZG_PARENT_DUE ? parentAddress : 0;
    zdo_node_descriptor_req_t request = {probeAddress};
    if (zb_zdoNodeDescReq(probeAddress, &request, &probeSequence, liveness_response) != ZDO_SUCCESS) {
        /* SDK refusal is local contention, not a failed on-air probe. */
        livenessDue = rtcMs + 10000u;
        return;
    }
    probeState = probeState == ZG_PARENT_DUE ? ZG_PARENT_WAIT : ZG_COORD_WAIT;
    livenessDue = rtcMs + ZG_PROBE_WINDOW;
}
