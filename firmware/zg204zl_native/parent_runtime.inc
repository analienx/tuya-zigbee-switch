static zg_parent_policy_t parent;
static ev_timer_event_t *parentWatchdog;
static u8 parentLastFloor;
static bool parentLastPrefer;
u8 zg_parent_link[17] = {0};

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

static void parent_select(void) {
    /* A completed SDK request can lose its terminal callback. Retire its
     * watchdog before a new request acquires the global settings. */
    if (parentWatchdog) TL_ZB_TIMER_CANCEL(&parentWatchdog);
    bool prefer = parent.manual ||
        zg_parent_prefer(&parent, parent.samples ? rf_lqi2cost(parent.average) : 0, rtcMs);
    u8 floor = zg_parent_floor(prefer, parent.attempts);
    if (!prefer) {
        /* Fail open if no watchdog can own restoration. */
        if (ev_timer_enough())
            parentWatchdog = TL_ZB_TIMER_SCHEDULE(parent_watchdog, NULL, 15000);
        if (!parentWatchdog) {
            prefer = TRUE;
            floor = BSEED_PARENT_FLOOR_DEFAULT;
        }
    }
    PRE_PARENT_FIRST_WHEN_REJOIN = prefer;
    NWK_NEIGHBORTBL_ADD_LQITHRESHOLD = floor;
}

static void parent_accepted(void) {
    parentLastFloor = NWK_NEIGHBORTBL_ADD_LQITHRESHOLD;
    parentLastPrefer = PRE_PARENT_FIRST_WHEN_REJOIN;
    if (parent.attempts < 2) ++parent.attempts;
    parent.manual = false;
}

static void parent_lost(void) {
    if (parent.outage) return;
    parent.outage = true;
    parent.poll_since_loss = 0;
    bseed_parent_policy_note_loss(&parent.losses, rtcMs);
}

static void parent_joined(void) {
    u16 address = zb_getParentShortAddr();
    if (parent.address != ZG_PARENT_UNKNOWN && parent.address != address) {
        zg_parent_increment(&parent.changes);
        parent.change_ms = rtcMs;
    }
    parent.address = address;
    parent.average = parent.samples = parent.attempts = 0;
    parent.manual = parent.outage = false;
}

void zg_parent_disconnected(void) {
    zg_parent_restore();
    parent.address = ZG_PARENT_UNKNOWN;
    parent.average = parent.samples = parent.attempts = 0;
    parent.manual = parent.outage = false;
}

static void zg_parent_rx(u16 mac_source, u8 lqi) {
    if (!g_sensorAppCtx.linkDown && parent.address != ZG_PARENT_UNKNOWN &&
        parent.address == mac_source)
        zg_parent_sample(&parent, lqi, rtcMs);
}

void __real_af_aps_data_entry(void *message);
void __wrap_af_aps_data_entry(void *message) {
    const apsdeDataInd_t *ind = message;
    /* Local APS binding loopback zeroes the receive timestamp and LQI. */
    if (ind->indInfo.rx_tick || ind->indInfo.lqi)
        zg_parent_rx(ind->indInfo.srcMacAddr, ind->indInfo.lqi);
    __real_af_aps_data_entry(message);
}

void zg_parent_poll(nlme_sync_cnf_t *confirm) {
    if (!g_sensorAppCtx.linkDown && parent.address != ZG_PARENT_UNKNOWN &&
        confirm->status != MAC_SUCCESS && confirm->status != MAC_STA_NO_DATA)
        zg_parent_poll_failure(&parent, rtcMs);
}

void zg_parent_tx_failure(u8 status) {
    if (status == MAC_STA_NO_ACK || status == MAC_STA_CHANNEL_ACCESS_FAILURE)
        zg_parent_note(&parent.light, rtcMs, ZG_PARENT_LIGHT_WINDOW_MS);
}

void zg_parent_diagnostics(bool battery_ok) {
    u32 now = rtcMs;
    u32 age = (now - parent.change_ms) / 60000u;
    u16 minutes = parent.changes && age < UINT16_MAX ? age : UINT16_MAX;
    zg_parent_link[0] = 16;
    zg_parent_link[1] = 1;
    zg_parent_link[2] = (!bseed_parent_policy_prefer_previous(&parent.losses, now)) |
        (zg_parent_poor(&parent, now) << 1) | (parentLastPrefer << 2) |
        (zg_parent_fresh(&parent, now) << 3) | (!battery_ok << 4);
    zg_parent_link[3] = parent.address;
    zg_parent_link[4] = parent.address >> 8;
    zg_parent_link[5] = parent.average;
    zg_parent_link[6] = parent.samples ? rf_lqi2cost(parent.average) : 0;
    zg_parent_link[7] = zg_parent_count(&parent.poll, now, ZG_PARENT_POLL_WINDOW_MS);
    zg_parent_link[8] = zg_parent_count(&parent.light, now, ZG_PARENT_LIGHT_WINDOW_MS);
    zg_parent_link[9] = bseed_parent_losses_recent(&parent.losses, now);
    zg_parent_link[10] = parent.changes;
    zg_parent_link[13] = parentLastFloor ? parentLastFloor : BSEED_PARENT_FLOOR_DEFAULT;
    zg_parent_link[14] = minutes;
    zg_parent_link[15] = minutes >> 8;
}
