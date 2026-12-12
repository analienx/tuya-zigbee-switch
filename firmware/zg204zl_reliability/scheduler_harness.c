/* Host fixture for the exact C section injected into zb_appCb.c. This models
 * SDK timer ownership and asynchronous request acceptance, not RF behavior. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t s32;
#define BOARD 50
#define BOARD_ZG204ZL 50
#define USE_BLE 0
#define TRUE true
#define FALSE false
#define REJOIN_SECURITY true
#define RET_OK 0
#define sws_printf(...)
#define sws_puts(...)
typedef struct ev_timer_event_t {
    u32 timeout;
    u32 period;
    s32 (*cb)(void *);
    void *data;
    bool active;
} ev_timer_event_t;
static struct { bool linkDown; ev_timer_event_t *timerRejoinBackoffEvt; } g_sensorAppCtx;
static struct { u8 phyChannelCur; } g_zbMacPib = {11};
static struct { u8 scanDuration; } g_bdbAttrs = {3};
static ev_timer_event_t timers[8];
static uint64_t now_ms, inflight_until;
#if RECOVERY_DEADLINE
u32 rtcMs;
#endif
static bool factory_new, forced_busy, bdb_busy, stack_busy, no_timers;
static bool timer_pool_pressure;
static u8 request_status;
static bool selected_security;
static unsigned requests, rejected_requests, timer_allocations;
static unsigned full_scans, secure_full_scans, insecure_full_scans;
static u32 last_mask;
#if RECOVERY_PARENT
#include "parent_policy.h"
typedef struct { u8 status; } nlme_sync_cnf_t;
typedef struct {
    struct {
        u16 srcMacAddr;
        u8 lqi;
        u32 rx_tick;
#if RECOVERY_LIVENESS
        u16 src_short_addr, profile_id;
        u8 security_status;
#endif
    } indInfo;
} apsdeDataInd_t;
static unsigned aps_received;
void __real_af_aps_data_entry(void *message) { assert(message); ++aps_received; }
enum { MAC_SUCCESS = 0, MAC_STA_CHANNEL_ACCESS_FAILURE = 0xe1, MAC_STA_NO_ACK = 0xe9,
       MAC_STA_NO_DATA = 0xeb };
static bool PRE_PARENT_FIRST_WHEN_REJOIN;
static u8 NWK_NEIGHBORTBL_ADD_LQITHRESHOLD, last_floor;
static bool last_prefer;
static u16 parent_address = 0x1234;
static u16 zb_getParentShortAddr(void) { return parent_address; }
static u8 rf_lqi2cost(u8 lqi) { return lqi >= 100 ? 2 : 7; }
#endif
#if RECOVERY_DEGRADED
#define ZCL_OTA 1
static u8 zcl_attr_imageUpgradeStatus;
static bool recovery_safe = true, joined = true, detach_on_refusal;
bool zg_parent_recovery_safe(void) {
    return recovery_safe && joined && !factory_new && !g_sensorAppCtx.linkDown && !bdb_busy;
}
static bool zb_isDeviceJoinedNwk(void) { return joined && !factory_new; }
#endif
#if RECOVERY_LIVENESS
#define ZCL_OTA 1
#define NODE_DESC_RSP_CLID 0x8002
#define SECURITY_IN_NWKLAYER 1
#define DEEP_ANA_REG1 0x3b
#define ZDO_SUCCESS 0
typedef struct { u16 nwk_addr_interest; } zdo_node_descriptor_req_t;
typedef struct { u16 src_addr, clusterId; u8 seq_num, status; } zdo_zdpDataInd_t;
static u8 zcl_attr_imageUpgradeStatus, reset_marker, tx_seq;
static unsigned reset_count, coordinator_requests, parent_requests;
static bool probe_refused, fast_poll_enabled = true;
static bool sdk_joined = true;
static bool zb_isDeviceJoinedNwk(void) { return sdk_joined && !factory_new; }
static void (*zdo_response)(void *);
static u8 analog_read(u8 address) { assert(address == DEEP_ANA_REG1); return reset_marker; }
static void analog_write(u8 address, u8 value) { assert(address == DEEP_ANA_REG1); reset_marker = value; }
static void zb_resetDevice(void) { ++reset_count; }
static u8 zb_zdoNodeDescReq(u16 address, zdo_node_descriptor_req_t *request, u8 *seq,
                           void (*callback)(void *)) {
    assert(request->nwk_addr_interest == address);
    if (probe_refused) return 1;
    if (address) ++parent_requests;
    else ++coordinator_requests;
    *seq = ++tx_seq;
    zdo_response = callback;
    return ZDO_SUCCESS;
}
#endif
static bool zb_isDeviceFactoryNew(void) { return factory_new; }
static bool zb_isUnderRejoinMode(void) { return forced_busy || now_ms < inflight_until; }
static bool bdb_isIdle(void) { return !bdb_busy; }
static bool tl_stackBusy(void) { return stack_busy; }
static bool ev_timer_enough(void) { return !no_timers && !timer_pool_pressure; }
static u32 ev_rtc_secondsGet(void) { return (u32)(now_ms / 1000); }
static u32 zb_apsChannelMaskGet(void) { return 0x07fff800UL; }
static void zb_rejoinSecModeSet(bool secure) { selected_security = secure; }
static u8 zb_rejoinReq(u32 mask, u8 duration) {
    assert(!zb_isUnderRejoinMode() && bdb_isIdle() && !tl_stackBusy());
    assert(duration == 3);
#if RECOVERY_PARENT
    last_floor = NWK_NEIGHBORTBL_ADD_LQITHRESHOLD;
    last_prefer = PRE_PARENT_FIRST_WHEN_REJOIN;
#endif
    if (request_status != RET_OK) {
        rejected_requests++;
#if RECOVERY_DEGRADED
        if (detach_on_refusal) joined = false;
#endif
        return request_status;
    }
    requests++;
    last_mask = mask;
    full_scans += mask == zb_apsChannelMaskGet();
    if (mask == zb_apsChannelMaskGet()) {
        secure_full_scans += selected_security;
        insecure_full_scans += !selected_security;
    }
    inflight_until = now_ms + 2000;
    return RET_OK;
}
static ev_timer_event_t *schedule(s32 (*cb)(void *), void *data, u32 timeout) {
    timer_allocations++;
    if (no_timers) return NULL;
    for (unsigned i = 0; i < 8; i++) if (!timers[i].active) {
        timers[i] = (ev_timer_event_t){timeout, timeout, cb, data, true};
        return &timers[i];
    }
    return NULL;
}
static void ev_on_timer(ev_timer_event_t *timer, u32 timeout) {
    assert(timer && timer->active);
    timer->timeout = timer->period = timeout;
}
static void cancel(ev_timer_event_t **handle) {
    assert(*handle && (*handle)->active);
    (*handle)->active = false;
    *handle = NULL;
}
#define TL_ZB_TIMER_SCHEDULE schedule
#define TL_ZB_TIMER_CANCEL cancel
#include "scheduler_under_test.inc"
#if BASELINE
static void app_rejoinOnMotion(void) { }
#endif
static void advance(u32 elapsed) {
    uint64_t end = now_ms + elapsed;
    while (now_ms < end) {
        u32 step = (u32)(end - now_ms);
        for (unsigned i = 0; i < 8; i++)
            if (timers[i].active && timers[i].timeout < step) step = timers[i].timeout;
        now_ms += step;
#if RECOVERY_DEADLINE
        rtcMs = (u32)now_ms;
#endif
        for (unsigned i = 0; i < 8; i++) if (timers[i].active) timers[i].timeout -= step;
        for (unsigned i = 0; i < 8; i++) if (timers[i].active && !timers[i].timeout) {
            s32 next = timers[i].cb(timers[i].data);
            if (next < 0) timers[i].active = false;
            else {
                if (next > 0) timers[i].period = (u32)next;
                timers[i].timeout = timers[i].period;
            }
        }
    }
}
static void start(void) {
    g_sensorAppCtx.linkDown = true;
    app_saveNwkChannel();
#if BASELINE
    zb_rejoinReq(app_rejoinChannelMask(), g_bdbAttrs.scanDuration);
    app_rejoinSchedule(rejoinBackoffTbl[0]);
#else
    app_rejoinSchedule(100);
#endif
}
#if RECOVERY_LIVENESS
static bool liveness_fast_poll(void) {
    return fast_poll_enabled && zb_isDeviceJoinedNwk() && !g_sensorAppCtx.linkDown;
}

static void app_pass_after(u32 elapsed) {
    advance(elapsed);
    app_rejoinService();
}

static void respond(u16 source, u8 sequence) {
    zdo_zdpDataInd_t response = {source, NODE_DESC_RSP_CLID, sequence, ZDO_SUCCESS};
    assert(zdo_response);
    zdo_response(&response);
}

static void first_coordinator_failures(void) {
    app_pass_after(299999u);
    assert(!coordinator_requests);
    app_pass_after(1);
    app_pass_after(ZG_PROBE_WINDOW);
    app_pass_after(30000u);
    app_pass_after(ZG_PROBE_WINDOW);
    app_pass_after(60000u);
    app_pass_after(ZG_PROBE_WINDOW);
    assert(coordinator_requests == 3 && coordinatorFailures == 3);
}

static void check_live_parent(u32 delay) {
    unsigned previous = coordinator_requests;
    app_pass_after(delay - 1);
    assert(coordinator_requests == previous);
    app_pass_after(1);
    assert(coordinator_requests == previous + 1);
    app_pass_after(ZG_PROBE_WINDOW);
    respond(parent_address, tx_seq);
}

static void reach_overnight_limit(void) {
    const u32 delays[] = {120000, 240000, 480000, 900000, 1800000};
    for (unsigned i = 0; i < sizeof(delays) / sizeof(delays[0]); ++i)
        check_live_parent(delays[i]);
    while (rtcMs + 1800000u < ZG_ROUTE_SILENCE)
        check_live_parent(1800000u);
    assert(coordinator_requests == 21 && parent_requests == 19);
    assert(!g_sensorAppCtx.linkDown && !requests && !reset_count);
}

static bool liveness_scenario(const char *scenario) {
    parent_joined();
    liveness_joined();
    if (!strcmp(scenario, "live_parent") || !strcmp(scenario, "long_outage") ||
        !strcmp(scenario, "parent_retry_success")) {
        first_coordinator_failures();
        assert(parent_requests == 1);
        if (!strcmp(scenario, "parent_retry_success")) {
            app_pass_after(ZG_PROBE_WINDOW);
            assert(parent_requests == 1 && !g_sensorAppCtx.linkDown);
            app_pass_after(10000u);
            assert(parent_requests == 2);
            respond(parent_address, tx_seq - 1);
            assert(probeState == ZG_PARENT_WAIT);
        }
        respond(parent_address, tx_seq);
        assert(parentProbeResult == ZG_PARENT_RESPONDED);
        if (!strcmp(scenario, "long_outage")) {
            reach_overnight_limit();
            app_pass_after(1800000u);
            respond(0, tx_seq);
            assert(!coordinatorFailures && coordinatorSeen);
            assert(livenessDue == rtcMs + 300000u && coordinatorBackoff == 0);
        }
        assert(!g_sensorAppCtx.linkDown && !requests && !reset_count);
    } else if (!strcmp(scenario, "route_repair") ||
               !strcmp(scenario, "route_repair_cancel")) {
        first_coordinator_failures();
        respond(parent_address, tx_seq);
        reach_overnight_limit();
        check_live_parent(1800000u);
        assert(probeState == ZG_ROUTE_DUE && !requests && !reset_count);
        if (!strcmp(scenario, "route_repair_cancel")) {
            liveness_received();
            app_rejoinService();
            assert(!g_sensorAppCtx.linkDown && !requests && !routeRepairAt);
        } else {
            app_rejoinService();
            assert(g_sensorAppCtx.linkDown && recoveryTrigger == ZG_TRIGGER_ROUTE);
            assert(routeRepairAt == rtcMs && !reset_count);
            app_pass_after(100);
            assert(requests == 1 && last_floor == 118);
            /* Rejoin success does not prove a coordinator route. Cooldown
             * remains owned across joins, even after three failed probes. */
            g_sensorAppCtx.linkDown = false;
            app_rejoinReset();
            if (g_sensorAppCtx.timerRejoinBackoffEvt)
                TL_ZB_TIMER_CANCEL(&g_sensorAppCtx.timerRejoinBackoffEvt);
            zg_parent_restore();
            inflight_until = 0;
            liveness_joined();
            parent_joined();
            app_pass_after(120000u);  /* First check after successful rejoin. */
            app_pass_after(ZG_PROBE_WINDOW);
            app_pass_after(30000u);
            app_pass_after(ZG_PROBE_WINDOW);
            app_pass_after(60000u);
            app_pass_after(ZG_PROBE_WINDOW);
            respond(parent_address, tx_seq);
            assert(probeState == ZG_IDLE && !g_sensorAppCtx.linkDown && requests == 1);
        }
    } else if (!strcmp(scenario, "lost_child")) {
        first_coordinator_failures();
        nlme_sync_cnf_t poll = {MAC_STA_NO_DATA};
        zg_parent_poll(&poll);
        app_pass_after(ZG_PROBE_WINDOW);
        assert(parent_requests == 1 && !g_sensorAppCtx.linkDown);
        app_pass_after(10000u);
        assert(parent_requests == 2);
        app_pass_after(ZG_PROBE_WINDOW);
        assert(g_sensorAppCtx.linkDown && recoveryTrigger == ZG_TRIGGER_PROBE);
        assert(parentProbeResult == ZG_PARENT_UNREACHABLE);
        app_pass_after(100);
        assert(requests == 1 && last_floor == 118 && selected_security && rtcMs < 450000u);
    } else if (!strcmp(scenario, "sdk_floor_ladder")) {
        liveness_outage(ZG_TRIGGER_SDK);
        g_sensorAppCtx.linkDown = true;
        app_rejoinSchedule(100);
        const u32 delays[] = {100, 2000, 3000, 5000, 60000, 120000, 240000,
                             480000, 480000};
        const u8 floors[] = {118, 94, 69, 0, 69, 0, 0, 69, 0};
        const u32 known_mask = 1UL << 11;
        app_saveNwkChannel();
        for (unsigned i = 0; i < sizeof(floors); ++i) {
            inflight_until = 0;
            zg_parent_restore();
            app_pass_after(delays[i]);
            assert(requests == i + 1);
            assert(last_floor == floors[i] && last_prefer == !floors[i]);
            assert(last_mask == (i == 5 || i == 6 ? zb_apsChannelMaskGet() : known_mask));
        }
        assert(secure_full_scans == 1 && insecure_full_scans == 1);
        assert(g_sensorAppCtx.timerRejoinBackoffEvt->timeout == 480000u);
        /* Each complete repeating cycle must allow a low-LQI router on
         * either mask, including networks accepting only secured rejoins. */
        for (unsigned cycle = 0; cycle < 33; ++cycle) {
            unsigned coverage = 0;
            for (unsigned i = 0; i < 8; ++i) {
                app_pass_after(480000u);
                assert(requests == 10 + 8 * cycle + i);
                if (!last_floor)
                    coverage |= 1u << (2 * selected_security + (last_mask != known_mask));
            }
            assert(coverage == 15);
        }
    } else if (!strcmp(scenario, "missed_loss_callback")) {
        sdk_joined = false;
        factory_new = true;
        app_pass_after(ZG_PROBE_IDLE);
        factory_new = false;
        zcl_attr_imageUpgradeStatus = 1;
        app_rejoinService();
        zcl_attr_imageUpgradeStatus = 0;
        bdb_busy = true;
        app_rejoinService();
        assert(!g_sensorAppCtx.linkDown && !requests && !parentOutage);
        bdb_busy = false;
        app_rejoinService();
        assert(g_sensorAppCtx.linkDown && parentOutage && !coordinator_requests);
        app_pass_after(100);
        assert(requests == 1 && selected_security && last_floor == 118);
    } else if (!strcmp(scenario, "unowned_link_down")) {
        g_sensorAppCtx.linkDown = true;
        rj_secMode = false; /* Preserve an SDK-selected key recovery mode. */
        no_timers = true;
        app_pass_after(1000);
        assert(pendingRejoin && parentOutage && !requests);
        no_timers = false;
        app_pass_after(1500);
        app_pass_after(1);
        assert(requests == 1 && !selected_security);
        app_pass_after(1999);
        assert(requests == 1 && parent_window_count(PARENT_LOSS) == 1);
        app_pass_after(1);
        assert(requests == 2 && selected_security && last_floor == 94);
    } else if (!strcmp(scenario, "coordinator_frame")) {
        app_pass_after(ZG_PROBE_IDLE - 1000);
        apsdeDataInd_t frame = {.indInfo = {.srcMacAddr = parent_address, .profile_id = 0x104,
                                           .security_status = SECURITY_IN_NWKLAYER, .rx_tick = 1}};
        __wrap_af_aps_data_entry(&frame);
        assert(coordinatorSeen && !coordinatorFailures);
        app_pass_after(ZG_PROBE_IDLE - 1);
        assert(!coordinator_requests);
        app_pass_after(1);
        assert(coordinator_requests == 1);
    } else if (!strcmp(scenario, "probe_refusal")) {
        fast_poll_enabled = false;
        app_pass_after(ZG_PROBE_IDLE);
        assert(!coordinator_requests);
        fast_poll_enabled = true;
        probe_refused = true;
        app_rejoinService();
        assert(!coordinator_requests && !coordinatorFailures);
        probe_refused = false;
        app_pass_after(10000);
        assert(coordinator_requests == 1 && !coordinatorFailures);
    } else if (!strcmp(scenario, "correlate_response")) {
        app_pass_after(ZG_PROBE_IDLE);
        respond(parent_address, tx_seq);
        respond(0, tx_seq - 1);
        assert(!coordinatorSeen && probeState == ZG_COORD_WAIT);
        app_pass_after(ZG_PROBE_WINDOW);
        respond(0, tx_seq);
        assert(!coordinatorSeen && coordinatorFailures == 1);
    } else if (!strcmp(scenario, "last_resort_reset")) {
        app_pass_after(ZG_RESET_DAY - 7200001u);
        liveness_outage(ZG_TRIGGER_SDK);
        g_sensorAppCtx.linkDown = true;
        app_pass_after(7200000);
        assert(!reset_count);
        zcl_attr_imageUpgradeStatus = 1;
        app_pass_after(1);
        assert(!reset_count);
        zcl_attr_imageUpgradeStatus = 0;
        app_rejoinService();
        assert(reset_count == 1 && reset_marker == 0x81);
        /* Following a real reset the RTC and RAM uptime gate start again. */
        rtcMs = 0;
        resetUptimeReached = false;
        app_rejoinService();
        assert(reset_count == 1);
    } else if (!strcmp(scenario, "direct_coordinator_parent") ||
               !strcmp(scenario, "unknown_parent")) {
        parentAddress = !strcmp(scenario, "unknown_parent") ? ZG_PARENT_UNKNOWN : 0;
        first_coordinator_failures();
        assert(!parent_requests && !g_sensorAppCtx.linkDown && !requests);
        app_pass_after(ZG_ROUTE_SILENCE - rtcMs - ZG_PROBE_WINDOW);
        app_pass_after(ZG_PROBE_WINDOW);
        assert(probeState == ZG_ROUTE_DUE && !parent_requests && !requests);
        app_rejoinService();
        app_pass_after(100);
        assert(requests == 1 && recoveryTrigger == ZG_TRIGGER_ROUTE);
    } else if (!strcmp(scenario, "motion_deadline")) {
        now_ms = rtcMs = UINT32_MAX - 1000;
        liveness_outage(ZG_TRIGGER_SDK);
        g_sensorAppCtx.linkDown = true;
        rj_step = 10;
        app_rejoinSchedule(100);
        app_pass_after(100);
        assert(requests == 1 && rj_step == 11);
        app_pass_after(299999);
        app_rejoinOnMotion();
        assert(requests == 1 && g_sensorAppCtx.timerRejoinBackoffEvt->timeout > 100);
        app_pass_after(1);
        app_rejoinOnMotion();
        app_pass_after(100);
        assert(requests == 2 && rj_step == 12);
    } else return false;
    return true;
}
#endif
int main(int argc, char **argv) {
    assert(argc == 2);
    const char *scenario = argv[1];
#if RECOVERY_PARENT
    zg_parent_disconnected();
#endif
#if RECOVERY_LIVENESS
    if (liveness_scenario(scenario)) return 0;
#endif
    if (!strcmp(scenario, "quiet") || !strcmp(scenario, "motion")) {
        start();
        for (unsigned minute = 0; minute < 480; minute++) {
            if (!strcmp(scenario, "motion")) app_rejoinOnMotion();
            advance(60000);
        }
        printf("{\"requests\":%u,\"full_scans\":%u,\"secure_full_scans\":%u,\"insecure_full_scans\":%u}\n",
               requests, full_scans, secure_full_scans, insecure_full_scans);
        return 0;
    }
#if RECOVERY_LIVENESS
    assert(!"unknown liveness scenario");
#else
#if !BASELINE
    if (!strcmp(scenario, "schedule")) {
        start();
        advance(100);
        for (unsigned i = 0; i < REJOIN_BACKOFF_STEPS; i++) {
            assert(requests == i + 1);
            assert(g_sensorAppCtx.timerRejoinBackoffEvt->timeout == rejoinBackoffTbl[i]);
            assert(last_mask == ((i & 3) >= 2 ? zb_apsChannelMaskGet() : 1UL << 11));
            advance(rejoinBackoffTbl[i]);
        }
    } else if (!strcmp(scenario, "motion_wrap")) {
        g_sensorAppCtx.linkDown = true;
        rj_chan = 11;
        rj_step = 10;
        motionRetryReady = true;
        app_rejoinSchedule(1800000);
        app_rejoinOnMotion();
        assert(rj_step == 10 && !motionRetryReady);
        advance(100);
        assert(requests == 1 && rj_step == 11 && full_scans == 1 && timerMotionCooldownEvt);
        advance(2000);
        app_rejoinOnMotion();
        assert(g_sensorAppCtx.timerRejoinBackoffEvt->timeout > 100);
        /* After 600 s (past two raw-clock wraps), motion must work. */
        advance(598000);
        assert(!timerMotionCooldownEvt && motionRetryReady);
        app_rejoinOnMotion();
        advance(100);
        assert(requests == 2 && rj_step == 12);
        for (unsigned i = 0; i < 20; i++) {
            advance(300000);
            app_rejoinOnMotion();
            advance(100);
        }
        assert(requests == 22 && full_scans >= 10);
        assert(secure_full_scans && insecure_full_scans);
    } else if (!strcmp(scenario, "busy")) {
        start();
        for (unsigned reason = 0; reason < 3; reason++) {
            forced_busy = reason == 0;
            bdb_busy = reason == 1;
            stack_busy = reason == 2;
            advance(reason ? 1000 : 100);
            app_rejoinOnMotion();
            assert(!requests && !rj_step && !timerMotionCooldownEvt);
        }
        forced_busy = bdb_busy = stack_busy = false;
        request_status = 1;
        bool mode = rj_secMode;
        advance(1000);
        assert(!requests && !rj_step && rj_secMode == mode);
        request_status = RET_OK;
        advance(5000);
        assert(requests == 1 && rj_step == 1 && rj_secMode != mode && !rejoinDeferralStep);
        app_rejoinOnMotion(); /* SDK rejoin is still active. */
        assert(timerMotionCooldownEvt && !motionRetryReady);
    } else if (!strcmp(scenario, "success")) {
        start();
        advance(100);
        advance(1000);
        app_rejoinOnMotion();
        assert(timerMotionCooldownEvt);
        cancel(&g_sensorAppCtx.timerRejoinBackoffEvt);
        g_sensorAppCtx.linkDown = false;
        rj_step = 0;
        app_rejoinReset();
        advance(1000000);
        app_rejoinOnMotion();
        assert(requests == 1 && !timerMotionCooldownEvt);
        g_sensorAppCtx.linkDown = true;
        factory_new = true;
        app_rejoinSchedule(100);
        advance(100);
        app_rejoinOnMotion();
        assert(requests == 1 && !g_sensorAppCtx.timerRejoinBackoffEvt && !timerMotionCooldownEvt);
    } else if (!strcmp(scenario, "pool")) {
        g_sensorAppCtx.linkDown = true;
        no_timers = true;
        app_rejoinOnMotion();
        assert(!timerMotionCooldownEvt && !g_sensorAppCtx.timerRejoinBackoffEvt && !requests);
        no_timers = false;
        start();
        no_timers = true; /* Automatic timer survives cooldown allocation failure. */
        advance(100);
        assert(requests == 1 && !motionRetryReady && !timerMotionCooldownEvt);
        no_timers = false;
        advance(2000);
        assert(requests == 2 && timerMotionCooldownEvt && !motionRetryReady);
#if RECOVERY_DEADLINE
    } else if (!strcmp(scenario, "allocation_deadline")) {
        /* Lose the first timer, cross the 32-bit clock wrap, then recover a
         * slot before the original due time. */
        now_ms = rtcMs = UINT32_MAX - 1000;
        g_sensorAppCtx.linkDown = true;
        no_timers = true;
        app_rejoinSchedule(2000);
        advance(1200);
        app_rejoinService();
        assert(timer_allocations == 2 && pendingRejoin);
        no_timers = false;
        app_rejoinService();
        advance(799);
        assert(!requests);
        advance(1);
        assert(requests == 1 && rj_step == 1);

        cancel(&g_sensorAppCtx.timerRejoinBackoffEvt);
        no_timers = true;
        app_rejoinSchedule(300000);
        advance(300000);
        assert(motionRetryReady && pendingRejoin);
        app_rejoinOnMotion();
        no_timers = false;
        app_rejoinService();
        advance(1);
        assert(requests == 2 && rj_step == 2 && !pendingRejoin);
    } else if (!strcmp(scenario, "motion_pending_deadline")) {
        g_sensorAppCtx.linkDown = true;
        rj_chan = 11;
        rj_step = 2;
        motionRetryReady = true;
        no_timers = true;
        app_rejoinSchedule(300000);
        app_rejoinOnMotion();
        assert(!motionRetryReady && pendingRejoinDueMs == 100);
        advance(50);
        app_rejoinOnMotion();
        no_timers = false;
        app_rejoinService();
        assert(timer_allocations == 2 && !pendingRejoin);
        advance(50);
        assert(requests == 1 && full_scans == 1 && rj_step == 3);
#if RECOVERY_PARENT && !RECOVERY_LIVENESS
    } else if (!strcmp(scenario, "backward_clock")) {
        now_ms = rtcMs = 100000;
        g_sensorAppCtx.linkDown = true;
        no_timers = true;
        app_rejoinSchedule(2000);
        rtcMs = 50000;
        no_timers = false;
        app_rejoinService();
        assert(g_sensorAppCtx.timerRejoinBackoffEvt->timeout == 2000);
        cancel(&g_sensorAppCtx.timerRejoinBackoffEvt);
        no_timers = true;
        app_rejoinSchedule(1800000);
        rtcMs = 10000;
        no_timers = false;
        app_rejoinService();
        assert(g_sensorAppCtx.timerRejoinBackoffEvt->timeout == 300000);
        cancel(&g_sensorAppCtx.timerRejoinBackoffEvt);
        no_timers = true;
        motionRetryReady = true;
        app_rejoinSchedule(2000);
        app_rejoinOnMotion();
        rtcMs = 5000;
        no_timers = false;
        app_rejoinService();
        assert(g_sensorAppCtx.timerRejoinBackoffEvt->timeout == 100);
#if RECOVERY_DEGRADED
    } else if (!strcmp(scenario, "degraded_recovery") ||
               !strcmp(scenario, "degraded_guards") ||
               !strcmp(scenario, "degraded_rejected") ||
               !strcmp(scenario, "degraded_same_parent") ||
               !strcmp(scenario, "degraded_consecutive") ||
               !strcmp(scenario, "degraded_fallback") ||
               !strcmp(scenario, "degraded_congestion") ||
               !strcmp(scenario, "degraded_detached_refusal") ||
               !strcmp(scenario, "degraded_mild_loss")) {
        bool consecutive_only = !strcmp(scenario, "degraded_consecutive");
        bool guards = !strcmp(scenario, "degraded_guards");
        bool rejected = !strcmp(scenario, "degraded_rejected");
        bool same = !strcmp(scenario, "degraded_same_parent");
        bool fallback = !strcmp(scenario, "degraded_fallback");
        bool congestion = !strcmp(scenario, "degraded_congestion");
        bool detached = !strcmp(scenario, "degraded_detached_refusal");
        bool mild = !strcmp(scenario, "degraded_mild_loss");
        parent_joined();
        zg_parent_rx(parent_address, (consecutive_only || mild) ? 150 : 63);
        if (mild) {
            for (unsigned i = 0; i < 80; i++) {
                zg_parent_poll(&(nlme_sync_cnf_t){0xe9});
                zg_parent_poll(&(nlme_sync_cnf_t){MAC_SUCCESS});
                app_rejoinService();
            }
            assert(!requests && !parent.proactive_count);
            return 0;
        }
        /* Fewer than six sporadic failures must not initiate a scan. */
        if (congestion) {
            for (unsigned i = 0; i < 80; i++)
                zg_parent_poll(&(nlme_sync_cnf_t){MAC_STA_CHANNEL_ACCESS_FAILURE});
            app_rejoinService();
            assert(!requests && !parent.poll.count && !parent.consecutive);
        }
        for (unsigned i = 0; i < (consecutive_only ? 3u : 5u); i++) {
            zg_parent_poll(&(nlme_sync_cnf_t){0xe9});
            if (!consecutive_only)
                zg_parent_poll(&(nlme_sync_cnf_t){MAC_STA_NO_DATA});
        }
        app_rejoinService();
        assert(!requests && !parent.proactive_count && !g_sensorAppCtx.linkDown);
        zg_parent_poll(&(nlme_sync_cnf_t){MAC_STA_NO_ACK});
        if (guards) {
            recovery_safe = false;
            app_rejoinService();
            recovery_safe = true;
            joined = false;
            app_rejoinService();
            joined = true;
            g_sensorAppCtx.linkDown = true;
            app_rejoinService();
            g_sensorAppCtx.linkDown = false;
            zcl_attr_imageUpgradeStatus = 1;
            app_rejoinService();
            zcl_attr_imageUpgradeStatus = 0;
            stack_busy = true;
            app_rejoinService();
            stack_busy = false;
            assert(!requests && !parent.proactive_count);
        }
        if (rejected || detached) request_status = 0x8a;
        detach_on_refusal = detached;
        app_rejoinService();
        assert(parent.proactive_count == 1);
        if (detached) {
            assert(rejected_requests == 1 && !requests && g_sensorAppCtx.linkDown);
            assert(parent.proactive_result == 4); /* fallback initialized on next request */
            assert(g_sensorAppCtx.timerRejoinBackoffEvt || pendingRejoin);
            request_status = RET_OK;
            advance(1000);
            assert(requests == 1 && last_prefer && last_floor == 0 && selected_security);
            assert(parentWatchdog && parent.proactive_result == 5);
        } else if (rejected) {
            assert(rejected_requests == 1 && !requests && !g_sensorAppCtx.linkDown);
            assert(parent.proactive_result == 3 && !parentWatchdog && PRE_PARENT_FIRST_WHEN_REJOIN);
            request_status = RET_OK;
            app_rejoinService();
            assert(!requests);
            advance(300000);
            zg_parent_rx(parent_address, 63);
            app_rejoinService();
            assert(requests == 1 && parent.proactive_count == 2);
        } else {
            assert(requests == 1 && g_sensorAppCtx.linkDown);
            assert(selected_security && !last_prefer && last_floor == 118);
        }
        if (fallback) {
            /* Actual failure restores SDK settings; the next owned timer
             * must prefer the previous parent, not another strong scan. */
            zg_parent_restore();
            advance(2000);
            assert(requests == 2 && last_prefer && last_floor == 0 && parentWatchdog);
            assert(parent.proactive_result == 5 && selected_security);
        }
        advance(1000);
        g_sensorAppCtx.linkDown = false;
        app_rejoinReset();
        if (g_sensorAppCtx.timerRejoinBackoffEvt)
            TL_ZB_TIMER_CANCEL(&g_sensorAppCtx.timerRejoinBackoffEvt);
        joined = true;
        if (!same) parent_address = 0x4321;
        parent_joined();
        assert(parent.proactive_result == (same ? 2 : 1));
        assert(!parent.consecutive && !parent.poll.count);
        zg_parent_diagnostics(true);
        assert(zg_parent_link[11] == parent.proactive_count &&
               zg_parent_link[12] == parent.proactive_result);
        for (unsigned i = 0; i < 10; i++)
            zg_parent_poll(&(nlme_sync_cnf_t){MAC_STA_NO_ACK});
        app_rejoinService();
        assert(requests == (fallback ? 2u : 1u));
        advance(21600000);
        for (unsigned i = 0; i < 8; i++)
            zg_parent_poll(&(nlme_sync_cnf_t){MAC_STA_NO_ACK});
        app_rejoinService();
        assert(requests == (fallback ? 3u : 2u));
        unsigned saved_count = parent.proactive_count;
        zg_parent_disconnected();
        assert(parent.proactive_count == saved_count && parent.proactive_result == 6);
#endif
    } else if (!strcmp(scenario, "parent_policy")) {
        u32 first = UINT32_MAX - 1000;
        zg_parent_policy_t p = {0};
        assert(!zg_parent_prefer(&p, 0, first));
        assert(zg_parent_prefer(&p, 2, first));
        assert(!zg_parent_prefer(&p, 3, first));
        assert(zg_parent_floor(true, 0) == 69 && zg_parent_floor(false, 0) == 118);
        assert(zg_parent_floor(false, 1) == 94 && zg_parent_floor(false, 2) == 69);
        zg_parent_sample(&p, 40, first);
        zg_parent_sample(&p, 60, first + 500);
        assert(p.samples == 2 && p.average == 45 && p.first_sample_ms == first);
        zg_parent_sample(&p, 60, first + 1000);
        zg_parent_sample(&p, 60, first + ZG_PARENT_SAMPLE_MS - 1);
        assert(!zg_parent_poor(&p, p.last_sample_ms));
        zg_parent_sample(&p, 60, first + ZG_PARENT_SAMPLE_MS);
        assert(zg_parent_poor(&p, p.last_sample_ms + ZG_PARENT_SAMPLE_MS));
        assert(zg_parent_fresh(&p, p.last_sample_ms + ZG_PARENT_SAMPLE_MS - 1));
        assert(!zg_parent_fresh(&p, p.last_sample_ms + ZG_PARENT_SAMPLE_MS));
        assert(!zg_parent_poor(&p, p.last_sample_ms + ZG_PARENT_SAMPLE_MS + 1));
        p.samples = 0;
        zg_parent_poll_failure(&p, first);
        zg_parent_poll_failure(&p, first + 500);
        assert(!zg_parent_poor(&p, first + 500));
        zg_parent_poll_failure(&p, first + 1000);
        assert(zg_parent_poor(&p, first + ZG_PARENT_POLL_WINDOW_MS - 1));
        assert(!zg_parent_poor(&p, first + ZG_PARENT_POLL_WINDOW_MS));
        zg_parent_note(&p.light, first, ZG_PARENT_LIGHT_WINDOW_MS);
        assert(!zg_parent_poor(&p, first + ZG_PARENT_POLL_WINDOW_MS));
        for (unsigned i = 0; i < 256; ++i)
            zg_parent_note(&p.light, first + 1000, ZG_PARENT_LIGHT_WINDOW_MS);
        assert(zg_parent_count(&p.light, first + 1000, ZG_PARENT_LIGHT_WINDOW_MS) == 255);
        assert(zg_parent_poor(&p, first + ZG_PARENT_LIGHT_WINDOW_MS - 1));
        assert(!zg_parent_poor(&p, first + ZG_PARENT_LIGHT_WINDOW_MS));
        bseed_parent_policy_note_loss(&p.losses, first);
        bseed_parent_policy_note_loss(&p.losses, first + 1000);
        bseed_parent_policy_note_loss(&p.losses, first + 2000);
        assert(!zg_parent_prefer(&p, 2, first + 3000));
        assert(zg_parent_prefer(&p, 2, first + 2000 + BSEED_PARENT_STABLE_MS));
        assert(!zg_parent_battery_ok(2599, 0));
        assert(zg_parent_battery_ok(2600, 120000));
        assert(!zg_parent_battery_ok(2600, 120001));
    } else if (!strcmp(scenario, "parent_recovery")) {
        assert(PRE_PARENT_FIRST_WHEN_REJOIN && NWK_NEIGHBORTBL_ADD_LQITHRESHOLD == 69);
        parent_joined();
        __wrap_af_aps_data_entry(&(apsdeDataInd_t){.indInfo = {.srcMacAddr = 0x4321, .lqi = 150, .rx_tick = 100}});
        __wrap_af_aps_data_entry(&(apsdeDataInd_t){.indInfo = {.srcMacAddr = 0x1234}});
        zg_parent_poll(&(nlme_sync_cnf_t){MAC_STA_NO_DATA});
        zg_parent_poll(&(nlme_sync_cnf_t){MAC_SUCCESS});
        assert(!parent.samples && !parent.poll.count);
        __wrap_af_aps_data_entry(&(apsdeDataInd_t){.indInfo = {.srcMacAddr = 0x1234, .lqi = 55, .rx_tick = 100}});
        assert(parent.samples == 1 && parent.average == 55 && aps_received == 3);
        zg_parent_poll(&(nlme_sync_cnf_t){MAC_STA_NO_ACK});
        zg_parent_tx_failure(MAC_STA_CHANNEL_ACCESS_FAILURE);
        zg_parent_tx_failure(MAC_STA_NO_ACK);
        zg_parent_tx_failure(0xa7);
        parent_lost();
        parent_lost();
        assert(parent.losses.loss_count == 1 && parent.poll_since_loss == 0);
        start();
        advance(100);
        assert(!last_prefer && last_floor == 118 && parentWatchdog);
        zg_parent_restore(); /* Commissioning rejoin failure. */
        assert(!parentWatchdog && PRE_PARENT_FIRST_WHEN_REJOIN);
        advance(2000);
        assert(!last_prefer && last_floor == 94 && parentWatchdog);
        zg_parent_restore();
        advance(3000);
        assert(!last_prefer && last_floor == 69);
        g_sensorAppCtx.linkDown = false;
        app_rejoinReset(); /* Commissioning success. */
        parent_address = 0x4321;
        parent_joined();
        zg_parent_diagnostics(false);
        const u8 expected[] = {16,1,18,0x21,0x43,0,0,1,2,1,1,0,0,69,0,0,0};
        assert(!memcmp(expected, zg_parent_link, sizeof expected));
        assert(!parentWatchdog && PRE_PARENT_FIRST_WHEN_REJOIN);
        zg_parent_rx(0x4321, 160);
        parent_lost();
        parent_select();
        assert(PRE_PARENT_FIRST_WHEN_REJOIN && NWK_NEIGHBORTBL_ADD_LQITHRESHOLD == 69);
        zg_parent_disconnected(); /* Leave, reset and cold startup. */
        assert(parent.address == ZG_PARENT_UNKNOWN && !parent.samples && !parentWatchdog);
    } else if (!strcmp(scenario, "parent_watchdog")) {
        parent_select();
        assert(!PRE_PARENT_FIRST_WHEN_REJOIN && NWK_NEIGHBORTBL_ADD_LQITHRESHOLD == 118);
        advance(14999);
        assert(parentWatchdog && !PRE_PARENT_FIRST_WHEN_REJOIN);
        advance(1);
        assert(!parentWatchdog && PRE_PARENT_FIRST_WHEN_REJOIN && NWK_NEIGHBORTBL_ADD_LQITHRESHOLD == 69);
    } else if (!strcmp(scenario, "parent_busy")) {
        start();
        request_status = 1;
        advance(100);
        assert(rejected_requests == 1 && !last_prefer && last_floor == 118 && !parent.attempts);
        assert(!parentWatchdog && PRE_PARENT_FIRST_WHEN_REJOIN && NWK_NEIGHBORTBL_ADD_LQITHRESHOLD == 69);
        parent_select();
        stack_busy = true;
        advance(1000);
        assert(!requests && !parent.attempts && !parentWatchdog);
        assert(PRE_PARENT_FIRST_WHEN_REJOIN && NWK_NEIGHBORTBL_ADD_LQITHRESHOLD == 69);
    } else if (!strcmp(scenario, "parent_owned_scan")) {
        g_sensorAppCtx.linkDown = true;
        app_rejoinSchedule(100);
        advance(100);
        assert(requests == 1 && full_scans == 1 && last_floor == 118);
        inflight_until = now_ms + 2300;
        advance(2000);
        assert(requests == 1 && parent.attempts == 1 && parentWatchdog);
        assert(!PRE_PARENT_FIRST_WHEN_REJOIN && NWK_NEIGHBORTBL_ADD_LQITHRESHOLD == 118);
        zg_parent_restore(); /* Asynchronous terminal callback. */
        assert(!parentWatchdog && PRE_PARENT_FIRST_WHEN_REJOIN && NWK_NEIGHBORTBL_ADD_LQITHRESHOLD == 69);
    } else if (!strcmp(scenario, "parent_timer_pool")) {
        start();
        no_timers = true;
        advance(100);
        assert(requests == 1 && last_prefer && last_floor == 69 && !parentWatchdog);
        assert(!timerMotionCooldownEvt && !motionRetryReady);
    } else if (!strcmp(scenario, "parent_watchdog_replaced")) {
        start();
        advance(2100); /* The first SDK attempt ends without a terminal callback. */
        assert(requests == 2 && parentWatchdog && last_floor == 94);
        unsigned watchdogs = 0;
        for (unsigned i = 0; i < sizeof(timers) / sizeof(timers[0]); ++i)
            if (timers[i].active && timers[i].cb == parent_watchdog) ++watchdogs;
        assert(watchdogs == 1 && parentWatchdog->timeout == 15000);
#endif
#else
    } else if (!strcmp(scenario, "first_retry_allocation")) {
        no_timers = true;
        start(); /* The first unattended request has no timer slot. */
        assert(timer_allocations == 1 && !g_sensorAppCtx.timerRejoinBackoffEvt);
        for (unsigned i = 0; i < 100; i++) app_rejoinService();
        assert(timer_allocations == 1);
        advance(1000);
        app_rejoinService();
        assert(timer_allocations == 2 && pendingRejoinDelayMs == 100);
        no_timers = false;
        timer_pool_pressure = true; /* A slot is free, but SDK reservation is still low. */
        advance(1000);
        app_rejoinService();
        app_rejoinService();
        assert(timer_allocations == 3 && !pendingRejoinDelayMs);
        advance(100);
        assert(requests == 1 && rj_step == 1);

        cancel(&g_sensorAppCtx.timerRejoinBackoffEvt);
        no_timers = true;
        app_rejoinSchedule(100);
        assert(pendingRejoinDelayMs == 100);
        g_sensorAppCtx.linkDown = false;
        app_rejoinReset();
        no_timers = timer_pool_pressure = false;
        app_rejoinService();
        advance(1000);
        assert(requests == 1 && !pendingRejoinDelayMs && !g_sensorAppCtx.timerRejoinBackoffEvt);
#endif
    } else if (!strcmp(scenario, "persistent_rejection")) {
        const u32 expected[] = {1000, 1000, 1000, 5000, 15000, 60000, 300000, 300000};
        start();
        bool mode = rj_secMode;
        request_status = 1;
        u32 elapsed = 100;
        for (unsigned i = 0; i < sizeof(expected) / sizeof(expected[0]); i++) {
            advance(elapsed);
            assert(rejected_requests == i + 1);
            assert(!requests && !rj_step && rj_secMode == mode);
            assert(g_sensorAppCtx.timerRejoinBackoffEvt->timeout == expected[i]);
            elapsed = expected[i];
        }
        request_status = RET_OK;
        advance(elapsed);
        assert(requests == 1 && rj_step == 1 && !rejoinDeferralStep);
        request_status = 1;
        advance(2000);
        assert(rejected_requests == 9 && g_sensorAppCtx.timerRejoinBackoffEvt->timeout == 1000);
    } else if (!strcmp(scenario, "shared_floor")) {
        start();
        advance(160100);
        assert(requests == 8);
        advance(299900);
        app_rejoinOnMotion();
        assert(requests == 8 && !motionRetryReady);
        advance(100); /* Automatic retry owns the same five-minute motion floor. */
        assert(requests == 9 && !motionRetryReady);
        advance(300000);
        assert(motionRetryReady);
        app_rejoinOnMotion();
        advance(100);
        assert(requests == 10 && !motionRetryReady);
        assert(g_sensorAppCtx.timerRejoinBackoffEvt->timeout == 1800000);
    } else if (!strcmp(scenario, "unknown_channel")) {
        g_sensorAppCtx.linkDown = true;
        app_rejoinSchedule(100);
        advance(2100);
        assert(requests == 2 && full_scans == 2);
        assert(secure_full_scans == 1 && insecure_full_scans == 1);
    } else if (!strcmp(scenario, "cold_boot_restored_channel")) {
        /* bdbInitCb(FAILURE, joined) after a cold boot: the MAC channel has
         * not been saved, but BDB restored the NV operating channel. */
        g_zbMacPib.phyChannelCur = 0;
        app_rememberChannel(0);
        app_rememberChannel(27);
        assert(!rj_chan);
        app_rememberChannel(15);
        g_sensorAppCtx.linkDown = true;
        app_rejoinSchedule(rejoinBackoffTbl[0]);
        advance(2000);
        assert(requests == 1 && last_mask == 1UL << 15 && !full_scans);
        advance(2000);
        assert(requests == 2 && last_mask == 1UL << 15 && !full_scans);
        advance(3000);
        assert(requests == 3 && full_scans == 1);
        advance(5000);
        assert(requests == 4 && full_scans == 2);
        advance(10000);
        assert(requests == 5 && last_mask == 1UL << 15 && full_scans == 2);
    } else if (!strcmp(scenario, "counter_wrap")) {
        g_sensorAppCtx.linkDown = true;
        rj_chan = 11;
        rj_step = 254;
        app_rejoinSchedule(100);
        advance(100);
        advance(1800000);
        assert(requests == 2 && full_scans == 2 && rj_step == 252);
        advance(1800000);
        assert(requests == 3 && full_scans == 2 && rj_step == 253);
        assert(secure_full_scans == 1 && insecure_full_scans == 1);
    } else if (!strcmp(scenario, "button")) {
        /* Button recovery remains usable before the lost-parent callback. */
        rj_step = 7;
        app_rejoinNow();
        assert(g_sensorAppCtx.linkDown && !rj_step);
        advance(100);
        assert(requests == 1);
        app_rejoinNow();
        assert(rj_step == 1); /* Cannot reset an active SDK attempt. */
    } else assert(!"unknown scenario");
#endif
#endif
    puts("ok");
    return 0;
}
