"""Exercise the candidate's actual poll owner with a stubbed stack boundary."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from adaptive_overlay import poll_callbacks, poll_owner


class PollOwner(unittest.TestCase):
    def test_priority_and_remaining_fast_poll_window(self):
        upstream = Path(os.environ['ZG204ZL_SOURCE']) / 'src'
        patched = poll_owner((upstream / 'zb_appCb.c').read_text())
        start = patched.index('static ev_timer_event_t *timerFastPollEvt;')
        owner = patched[start:patched.index('#if USE_UPDATE_POLLRATE', start)]
        patched = poll_callbacks((upstream / 'zcl_appCb.c').read_text())
        start = patched.index('void sensorDevice_zclWriteReqCmd(u16 clusterId, zclWriteCmd_t *pWriteReqCmd)\n{')
        write_callback = patched[start:patched.index('#endif\t/* ZCL_WRITE */', start)]
        start = patched.index('static status_t sensorDevice_zclPollCtrlSetShortPollIntervalCmdHandler(')
        short_callback = patched[start:patched.index('\n}', start) + 2]
        stub = r'''
#include <assert.h>
#include <stddef.h>
#include <stdint.h>

typedef uint32_t u32;
typedef int32_t s32;
typedef uint8_t u8;
typedef uint16_t u16;
typedef int status_t;
typedef struct { u32 timeout; s32 (*callback)(void *); } ev_timer_event_t;
static ev_timer_event_t timer;
static unsigned rate, schedules, cancels, check_ins;
static int joined = 1;

#define ZCL_OTA
#define ZCL_POLL_CTRL
#define QUEUE_POLL_RATE 125
#define POLL_RATE_QUARTERSECONDS 250
#define IMAGE_UPGRADE_STATUS_DOWNLOAD_IN_PROGRESS 1
#define ZCL_CLUSTER_GEN_POLL_CONTROL 0x20
#define ZCL_ATTRID_CHK_IN_INTERVAL 0
#define ZCL_ATTRID_LONG_POLL_INTERVAL 1
#define ZCL_STA_SUCCESS 0
#define ZCL_STA_INVALID_VALUE 0x87
static int zcl_attr_imageUpgradeStatus;
static struct { int isFastPollMode; ev_timer_event_t *zclCheckInTimerEvt; } poll_ctrl_wrk;
typedef struct { u32 longPollInterval, shortPollInterval; } zcl_pollCtrlAttr_t;
typedef struct { u32 newShortPollInterval; } zcl_setShortPollInterval_t;
typedef struct { u16 attrID; } zclWriteRec_t;
typedef struct { u8 numAttr; zclWriteRec_t attrList[2]; } zclWriteCmd_t;
static zcl_pollCtrlAttr_t g_zcl_pollCtrlAttrs = {80, 2};
static struct { int linkDown; } g_sensorAppCtx;
static struct { unsigned config_window_seen; } nc;
u32 rtcMs;

static zcl_pollCtrlAttr_t *zcl_pollCtrlAttrGet(void) { return &g_zcl_pollCtrlAttrs; }
static void sensorDevice_zclCheckInStart(void) { check_ins++; }
static void zb_setPollRate(u32 value) { rate = value; }
static int zb_isDeviceJoinedNwk(void) { return joined; }
static ev_timer_event_t *schedule(s32 (*callback)(void *), void *arg, u32 ms) {
    (void)arg;
    schedules++;
    timer.timeout = ms;
    timer.callback = callback;
    return &timer;
}
static void cancel(ev_timer_event_t **event) { cancels++; *event = NULL; }
#define TL_ZB_TIMER_SCHEDULE schedule
#define TL_ZB_TIMER_CANCEL cancel
'''
        scenarios = r'''
int main(void) {
    zclWriteCmd_t write = {1, {{ZCL_ATTRID_LONG_POLL_INTERVAL}}};
    zcl_setShortPollInterval_t update = {3};
    app_pollRateApply();
    assert(rate == 20000);
    /* A failed foundation write reaches the app hook but cannot change cadence. */
    sensorDevice_zclWriteReqCmd(ZCL_CLUSTER_GEN_POLL_CONTROL, &write);
    assert(rate == 20000 && check_ins == 0);
    write.attrList[0].attrID = ZCL_ATTRID_CHK_IN_INTERVAL;
    sensorDevice_zclWriteReqCmd(ZCL_CLUSTER_GEN_POLL_CONTROL, &write);
    assert(check_ins == 1);
    app_fastPollWindow(25000);
    assert(rate == 1000 && schedules == 1 && cancels == 0);

    /* A 3s Time request extends the configuration window with 2s left. */
    rtcMs = 23000;
    app_fastPollWindow(3000);
    assert(schedules == 2 && cancels == 1 && timer.timeout == 3000);
    app_fastPollWindow(1000);
    assert(schedules == 2 && cancels == 1);

    nc.config_window_seen = 8;
    app_pollRateApply();
    assert(rate == 250);
    poll_ctrl_wrk.isFastPollMode = 1;
    app_pollRateApply();
    assert(rate == 500);
    zcl_attr_imageUpgradeStatus = IMAGE_UPGRADE_STATUS_DOWNLOAD_IN_PROGRESS;
    app_pollRateApply();
    assert(rate == QUEUE_POLL_RATE);
    assert(sensorDevice_zclPollCtrlSetShortPollIntervalCmdHandler(&update) == ZCL_STA_SUCCESS);
    assert(rate == QUEUE_POLL_RATE && g_zcl_pollCtrlAttrs.shortPollInterval == 3);
    zcl_attr_imageUpgradeStatus = 0;
    app_pollRateApply();
    assert(rate == 750);
    poll_ctrl_wrk.isFastPollMode = 0;
    app_pollRateApply();
    assert(rate == 250);

    nc.config_window_seen = 16;
    assert(timer.callback(NULL) == -1);
    assert(rate == 1000 && timerFastPollEvt == NULL);
    nc.config_window_seen = 0;
    app_pollRateApply();
    assert(rate == 20000);

    rtcMs = UINT32_MAX - 200;
    app_fastPollWindow(3000);
    assert(schedules == 3 && cancels == 1);
    rtcMs = 2700;
    app_fastPollWindow(1000);
    assert(schedules == 4 && cancels == 2 && timer.timeout == 1000);
    g_sensorAppCtx.linkDown = 1;
    app_fastPollWindow(3000);
    g_sensorAppCtx.linkDown = 0;
    joined = 0;
    app_fastPollWindow(3000);
    assert(schedules == 4 && cancels == 2);
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'poll_owner.c'
            executable = Path(tmp) / 'poll_owner'
            source.write_text(stub + owner + write_callback + short_callback + scenarios)
            subprocess.run(['cc', '-std=c99', '-Wall', '-Wextra', '-Werror',
                            '-Wno-unused-parameter',
                            str(source), '-o', str(executable)], check=True)
            subprocess.run([executable], check=True)
