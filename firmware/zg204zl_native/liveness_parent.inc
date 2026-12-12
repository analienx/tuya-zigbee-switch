/* v0164 parent policy and the parentLink fields shared with v1. Keep the
 * RTC counters in naturally aligned arrays instead of packed SDK structs. */
enum { PARENT_POLL, PARENT_LIGHT, PARENT_LOSS, PARENT_WINDOWS };
static u32 parentWindowStart[PARENT_WINDOWS];
static u8 parentWindowCount[PARENT_WINDOWS];
static u32 parentFirstSampleAt, parentSampleAt, parentChangedAt;
static u16 parentAddress;
static u8 parentAverage, parentSamples, parentChanges, parentPollSinceLoss;
static u8 parentAttempts, parentLastFloor = BSEED_PARENT_FLOOR_DEFAULT;
static bool parentOutage;
static ev_timer_event_t *parentWatchdog;
u8 zg_parent_link[22];

static void liveness_diagnostics(void);
static void liveness_disconnected(void);
static void liveness_received(void);

static __attribute__((noinline)) u16 parent_age_minutes(u32 since, bool known) {
    if (!known) return UINT16_MAX;
    u32 minutes = (rtcMs - since) / 60000u;
    return minutes < UINT16_MAX ? minutes : UINT16_MAX;
}

static u32 parent_window_length(u8 window) {
    return window == PARENT_LIGHT ? 86400000u : 3600000u;
}

static __attribute__((noinline)) u8 parent_window_count(u8 window) {
    return rtcMs - parentWindowStart[window] < parent_window_length(window)
        ? parentWindowCount[window] : 0;
}

static void parent_increment(u8 *count) {
    if (*count != UINT8_MAX) ++*count;
}

static __attribute__((noinline)) void parent_note(u8 window) {
    if (!parent_window_count(window)) {
        parentWindowStart[window] = rtcMs;
        parentWindowCount[window] = 0;
        if (window == PARENT_POLL) parentPollSinceLoss = 0;
    }
    parent_increment(&parentWindowCount[window]);
}

static void parent_defaults(void) {
    PRE_PARENT_FIRST_WHEN_REJOIN = TRUE;
    NWK_NEIGHBORTBL_ADD_LQITHRESHOLD = BSEED_PARENT_FLOOR_DEFAULT;
}

void zg_parent_restore(void) {
    parent_defaults();
    if (parentWatchdog) TL_ZB_TIMER_CANCEL(&parentWatchdog);
}

static s32 parent_watchdog(void *arg) {
    (void)arg;
    parentWatchdog = NULL;
    parent_defaults();
    return -1;
}

/* Keep the strong-parent opening. The eight repeating entries cover both
 * security modes at floor zero on the saved channel and on full scans.
 * Alternating just two floors locked every secured retry to floor 69. */
static const u8 parentFloors[] = {118, 94, 69, 0, 69, 0, 0, 69, 0, 69, 69};

static bool parent_select(void) {
    u8 floor = parentFloors[parentAttempts];
    if (parentWatchdog) TL_ZB_TIMER_CANCEL(&parentWatchdog);
    if (ev_timer_enough())
        parentWatchdog = TL_ZB_TIMER_SCHEDULE(parent_watchdog, NULL, 15000);
    if (!parentWatchdog) return false;
    PRE_PARENT_FIRST_WHEN_REJOIN = !floor;
    NWK_NEIGHBORTBL_ADD_LQITHRESHOLD = floor;
    return true;
}

static void parent_accepted(void) {
    parentLastFloor = NWK_NEIGHBORTBL_ADD_LQITHRESHOLD;
    if (++parentAttempts == sizeof(parentFloors)) parentAttempts = 3;
}

static void parent_lost(void) {
    parentOutage = true;
    parentPollSinceLoss = 0;
    parent_note(PARENT_LOSS);
}

static __attribute__((noinline)) void parent_set(u16 address) {
    parentAddress = address;
    parentAverage = parentSamples = parentAttempts = 0;
    parentOutage = false;
}

static void parent_joined(void) {
    u16 address = zb_getParentShortAddr();
    if (parentAddress != ZG_PARENT_UNKNOWN && parentAddress != address) {
        parent_increment(&parentChanges);
        parentChangedAt = rtcMs;
    }
    parent_set(address);
}

void zg_parent_disconnected(void) {
    liveness_disconnected();
    zg_parent_restore();
    parent_set(ZG_PARENT_UNKNOWN);
}

void __real_af_aps_data_entry(void *message);
void __wrap_af_aps_data_entry(void *message) {
    const apsdeDataInd_t *ind = message;
    /* Local APS binding loopback zeroes the receive timestamp and LQI. */
    if (ind->indInfo.rx_tick || ind->indInfo.lqi) {
        if (!ind->indInfo.src_short_addr && ind->indInfo.profile_id &&
            (ind->indInfo.security_status & SECURITY_IN_NWKLAYER))
            liveness_received();
        if (!g_sensorAppCtx.linkDown && parentAddress != ZG_PARENT_UNKNOWN &&
            parentAddress == ind->indInfo.srcMacAddr) {
            u8 lqi = ind->indInfo.lqi;
            if (!parentSamples) parentFirstSampleAt = rtcMs;
            parentAverage = parentSamples ? (3u * parentAverage + lqi) / 4u : lqi;
            parentSampleAt = rtcMs;
            parent_increment(&parentSamples);
        }
    }
    __real_af_aps_data_entry(message);
}

void zg_parent_poll(nlme_sync_cnf_t *confirm) {
    if (!g_sensorAppCtx.linkDown && parentAddress != ZG_PARENT_UNKNOWN &&
        confirm->status != MAC_SUCCESS && confirm->status != MAC_STA_NO_DATA) {
        parent_note(PARENT_POLL);
        parent_increment(&parentPollSinceLoss);
    }
}

void zg_parent_tx_failure(u8 status) {
    if (status == MAC_STA_NO_ACK || status == MAC_STA_CHANNEL_ACCESS_FAILURE)
        parent_note(PARENT_LIGHT);
}

void zg_parent_diagnostics(bool battery_ok) {
    u8 polls = parent_window_count(PARENT_POLL);
    u8 light = parent_window_count(PARENT_LIGHT);
    bool fresh = parentSamples && rtcMs - parentSampleAt < 1800000u;
    bool weak = parentSamples >= 4 && parentAverage <= 60 &&
        parentSampleAt - parentFirstSampleAt >= 1800000u && fresh;
    bool poor = weak || (parentPollSinceLoss >= 3 && polls) || light >= 2;
    u16 minutes = parent_age_minutes(parentChangedAt, parentChanges != 0);
    zg_parent_link[0] = 21;
    zg_parent_link[1] = 2;
    zg_parent_link[2] = parentOutage | (poor << 1) | ((!parentLastFloor) << 2) |
        (fresh << 3) | (!battery_ok << 4);
    zg_parent_link[3] = parentAddress;
    zg_parent_link[4] = parentAddress >> 8;
    zg_parent_link[5] = parentAverage;
    zg_parent_link[6] = parentSamples ? rf_lqi2cost(parentAverage) : 0;
    zg_parent_link[7] = polls;
    zg_parent_link[8] = light;
    zg_parent_link[9] = parent_window_count(PARENT_LOSS);
    zg_parent_link[10] = parentChanges;
    zg_parent_link[13] = parentLastFloor;
    zg_parent_link[14] = minutes;
    zg_parent_link[15] = minutes >> 8;
    liveness_diagnostics();
}
