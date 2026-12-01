"""Functional candidate overlay for target-authoritative timed unicast.

The reference source stays immutable. No group-level read or guessed brightness.
Enable timed mode only on targets qualified to preserve and expose CurrentLevel
while OFF after MoveToLevelWithOnOff(0). No target attributes are rewritten.
"""
from startup_diagnostic import replace_once as rep


def apply(root, output):
    h, cfg, ctrl, tx, rx = (root / n for n in
        ('nc.h', 'nc_cfg.c', 'nc_ctrl.c', 'nc_tx.c', 'nc_rx.c'))
    ht, ct, control, t = (output[p] for p in (h, cfg, ctrl, tx))
    ht = rep(ht, '#define NC_PREVIOUS 4', '#define NC_PREVIOUS 4\n#define NC_PREVIOUS_TIMED 8')
    ht = rep(ht, 'TX_FAILED, TX_BLOCKED };', 'TX_FAILED, TX_BLOCKED, TX_READ_WAIT };')
    ht = rep(ht, 'uint8_t flags, aps, zcl, fly_on, tries, padding;',
        '''uint8_t flags, aps, zcl, fly_on;
    uint8_t tries : 2, read_step : 2, prev_off : 2;
    uint8_t padding, read_value, remembered;
    uint16_t off_started_tenths;''')
    ht = rep(ht, 'extern nc_state_t nc;',
        '''typedef char nc_timed_destination_size[(sizeof(nc_dst_t) == 28) ? 1 : -1];
extern nc_state_t nc;''')
    ht = rep(ht, 'void nc_rejection(', '''int nc_timed_off_pending(uint32_t now);
void nc_previous_response(const nc_addr_t *addr, uint8_t seq,
                          uint16_t cluster, const uint8_t *payload, unsigned n);
void nc_rejection(''')
    ct = rep(ct, '(NC_TIME | NC_LUX | NC_PREVIOUS)))',
        '(NC_TIME | NC_LUX | NC_PREVIOUS | NC_PREVIOUS_TIMED)))')
    ct = rep(ct, 'memcpy(&c, p, sizeof(c));',
        '''if ((p[1] & NC_PREVIOUS_TIMED) && !(p[1] & NC_PREVIOUS)) return NC_INVALID_FIELD;
    memcpy(&c, p, sizeof(c));''')
    ct = rep(ct, '!(nc.cfg.flags & NC_PREVIOUS) && (nc.dst[i].caps & NC_LEVEL)',
        '(!(nc.cfg.flags & NC_PREVIOUS) || (nc.cfg.flags & NC_PREVIOUS_TIMED)) && (nc.dst[i].caps & NC_LEVEL)')
    control = rep(control, '((nc.cfg.flags & NC_PREVIOUS) ? 2 : 1)',
        '((nc.cfg.flags & NC_PREVIOUS_TIMED) ? 3 : (nc.cfg.flags & NC_PREVIOUS) ? 2 : 1)')
    control = rep(control, 'nc.phase == NC_RELEASING && !nc_due(now, nc.grace)',
        'nc.phase == NC_RELEASING && (!nc_due(now, nc.grace) || nc_timed_off_pending(now))')
    # Timed mode deliberately requires both clusters on the same unicast endpoint.
    t = rep(t, 'return (r->caps & NC_ONOFF) || (nc.want_native == 1 && (r->caps & NC_LEVEL));',
        '''if (nc.want_native == 3) return !r->addr.group && (r->caps & 3) == 3;
    if (nc.want_native == 2) return !r->addr.group && (r->caps & NC_ONOFF);
    return (r->caps & NC_ONOFF) || (nc.want_native == 1 && (r->caps & NC_LEVEL));''')
    control = rep(control, "    nc_tx_service();\n    nc_time_service();",
        "    nc_lighting_burst_service();\n    nc_tx_service();\n    nc_lighting_burst_service();\n    nc_time_service();")
    control = rep(control, "    delay = nc_tx_delay();",
        """    delay = nc_tx_delay();
    if (nc.config_window_seen & 8) {
        uint32_t elapsed = nc_port_now() - nc.born;
        uint32_t d = elapsed >= 5000u ? 1 : 5000u - elapsed;
        if (!delay || d < delay) delay = d;
    }""")
    t = rep(t, 'static int flying(', '''enum { PREV_NONE, PREV_LEVEL, PREV_ONOFF, PREV_COMMAND };
enum { PREV_UNKNOWN = 255 };
static int previous_read(const nc_dst_t *r) {
    return r->read_step == PREV_LEVEL || r->read_step == PREV_ONOFF;
}

static int reversing_pending_off(const nc_dst_t *r) {
    return nc.want_native == 3 && nc.on && nc.reason == NC_RESUMED &&
           r->read_step == PREV_COMMAND && !r->fly_on && r->prev_off == 1;
}

static int flying(''')
    t = rep(t, 'if (!eligible(r)) {', '''if (!eligible(r)) {
            if (native >= 2) nc.last_zcl = 0x81; /* unsupported binding */''')
    t = rep(t, 'if (!flying(r)) { r->state = TX_READY; r->tries = 0; r->due = nc.born; }',
        '''if (!flying(r)) {
            r->state = TX_READY; r->tries = 0; r->due = nc.born;
            r->read_step = native == 3 ? PREV_LEVEL : PREV_NONE;
            r->read_value = PREV_UNKNOWN;
        }
        if (!on && native == 3) {
            /* An unresolved-only recovery preserves earlier delivery evidence,
             * but it starts a new intent and uses that intent's deadline. */
            r->off_started_tenths = 0;
            if (!unresolved_only) r->prev_off = 0;
        }
        if (native != 3 || (on && nc.reason != NC_RESUMED)) r->prev_off = 0;''')
    t = rep(t, 'unsigned nc_tx_inflight(void) {', '''/* Motion can supersede an OFF still being prepared after the original fade
 * grace. Bound that allowance to two 3 s reads plus their dispatch windows. */
int nc_timed_off_pending(uint32_t now) {
    unsigned i;
    if (nc.want_native != 3 || nc.on || now - nc.born >= 8000u) return 0;
    for (i = 0; i < NC_MAX_DST; i++) {
        const nc_dst_t *r = &nc.dst[i];
        if (!r->prev_off && (r->flags & NC_PENDING) && eligible(r) &&
            r->state != TX_BLOCKED && r->state != TX_FAILED && r->state != TX_DONE) return 1;
    }
    return 0;
}

/* The same 5 s hard budget covers all destinations and retries for a
 * lighting intent; no restart from each received packet. Stop on no work,
 * network loss, stale/low VBAT, or expiry. The SDK's OTA/PollControl
 * priorities remain higher than this candidate fast-poll request. */
void nc_lighting_burst_service(void) {
    unsigned i;
    uint8_t requested = 0;
    uint32_t now = nc_port_now();
    if (nc.want_native == 3 && nc_port_joined() &&
        !nc.clock.pending && !nc.clock.sending) {
        int burst = !(nc.config_window_seen & NC_LIGHTING_BURST_SPENT) &&
            now - nc.born < 5000u && nc.battery_seen &&
            now - nc.battery_sample_at <= 120000u && nc_port_battery() >= 2200;
        for (i = 0; i < NC_MAX_DST; i++) {
            nc_dst_t *r = &nc.dst[i];
            if (!eligible(r) || !(r->flags & NC_PENDING) ||
                r->state == TX_BLOCKED || r->state == TX_FAILED ||
                r->state == TX_DONE) continue;
            if (burst) { requested = 8; break; }
            /* After burst expiry or low VBAT, poll at the existing 1 s
             * rate only while a real response is still expected. */
            if ((previous_read(r) || r->read_step == PREV_COMMAND) && r->fly_gen == nc.generation &&
                r->read_value == PREV_UNKNOWN && !(r->flags & NC_REJECTED) &&
                ((r->state == TX_FLY && !nc_due(now, r->due - 27000u)) ||
                 (r->state == TX_READ_WAIT && !nc_due(now, r->due)))) requested = 16;
        }
    }
    if (requested != (nc.config_window_seen & 24)) {
        nc.config_window_seen = (nc.config_window_seen & ~24) | requested;
        nc_port_lighting_poll();
    }
}

unsigned nc_tx_inflight(void) {''')
    t = rep(t, 'n += flying(&nc.dst[i]);',
        'n += flying(&nc.dst[i]) || (nc.dst[i].state == TX_READ_WAIT && previous_read(&nc.dst[i]));')
    t = rep(t, 'static void unsuccessful(', '''static void restart_previous(nc_dst_t *r) {
    r->read_step = nc.want_native == 3 ? PREV_LEVEL : PREV_NONE;
    r->read_value = PREV_UNKNOWN;
}

static void unsuccessful(''')
    t = rep(t, 'r->state = TX_READY; r->tries = 0; r->due = nc_port_now(); return;',
        'restart_previous(r); r->state = TX_READY; r->tries = 0; r->due = nc_port_now(); return;')
    t = rep(t, 'if (++r->tries > 2) {', '''if (nc.want_native == 3) {
        /* Restart observation after failure, including a failed final power read:
         * a saved level may now be stale. No blind retransmit of a lighting command. */
        restart_previous(r);
    }
    if (++r->tries > 2) {''')
    t = rep(t, "r->state = TX_WAIT; r->due = nc_port_now() + (r->tries == 1 ? 2000u : 10000u);",
        """r->state = TX_WAIT;
        r->due = nc_port_now() + (nc.want_native == 3 ?
            (r->tries == 1 ? 250u : 1000u) : (r->tries == 1 ? 2000u : 10000u));""")
    t = rep(t, 'void nc_confirm(', '''static void previous_done(nc_dst_t *r) {
    r->state = TX_DONE;
    r->flags &= ~(NC_PENDING | NC_OFF_UNKNOWN);
    r->read_step = PREV_NONE;
    r->prev_off = 0;
}

/* Application Default Response may be missing despite delivery. An APS
 * success retires delivery, but diagnostics retain unknown application status.
 * Keep the command TSN until the next generation so a late rejection is seen. */
static void previous_command_done(nc_dst_t *r) {
    r->state = TX_DONE;
    r->flags &= ~NC_PENDING;
    /* ACK-only OFF is not confirmed acceptance. Reobserve it on the existing
     * unresolved-OFF recovery path; never resend solely due to missing ZCL. */
    if (nc.on || r->read_value == 0) r->flags &= ~NC_OFF_UNKNOWN;
    else r->flags |= NC_OFF_UNKNOWN;
    r->flags |= NC_HOP_OK;
    r->prev_off = nc.on ? 0 : 2;
}

static void previous_error(nc_dst_t *r) {
    r->state = TX_FAILED;
    r->flags &= ~NC_PENDING;
    if (!nc.on) r->flags |= NC_OFF_UNKNOWN;
    r->read_step = PREV_NONE;
    nc.last_zcl = 0x87; /* invalid/unknown target state; not a target ACK */
}

/* A response and an APS confirm are independent. Do not advance to the next
 * stage until both are observed; stale generations cannot issue a command. */
static void previous_advance(nc_dst_t *r) {
    uint8_t value = r->read_value;
    int resume = nc.reason == NC_RESUMED && r->prev_off == 2 && !nc_due(nc_port_now(), nc.grace);
    if (r->fly_gen != nc.generation) {
        restart_previous(r); r->state = TX_READY; r->tries = 0; r->due = nc_port_now();
        return;
    }
    if (value == PREV_UNKNOWN) return;
    if (r->read_step == PREV_LEVEL) {
        /* Observe the level first, then power immediately before deciding.
         * Even level zero is valid as an observation of an OFF lamp; never
         * substitute a fabricated level when an ON transition is needed. */
        r->padding = value;
        r->read_step = PREV_ONOFF;
        r->read_value = PREV_UNKNOWN;
    } else {
        if (value > 1) { previous_error(r); return; }
        if (!nc.on && !value) { previous_done(r); return; }
        if (nc.on && value && !resume) { previous_done(r); return; }
        if (nc.on && resume && r->prev_off == 2 && r->remembered)
            r->read_value = r->remembered;
        else {
            if (!r->padding) { previous_error(r); return; }
            r->read_value = r->padding;
        }
        if (!nc.on && !r->prev_off) r->remembered = r->read_value;
        r->read_step = PREV_COMMAND;
    }
    r->state = TX_READY;
    r->due = nc_port_now() + 1000u;
    /* Keep a single retry budget across the whole transaction. */
}

/* Called after the real APS completion, with its status in the retired APS
 * counter slot. Keep matching the application response until its deadline. */
static void previous_wait(nc_dst_t *r, uint32_t now) {
    if (r->flags & NC_REJECTED) {
        uint8_t rejected = r->read_value;
        previous_error(r);
        nc.last_zcl = rejected;
    } else if (r->read_step == PREV_COMMAND && r->read_value == 0) {
        previous_command_done(r);
    } else if (nc_due(now, r->due)) {
        if (r->read_step == PREV_COMMAND && !r->aps) previous_command_done(r);
        else unsuccessful(r, r->aps ? r->aps : 0xf2);
    } else if (previous_read(r)) previous_advance(r);
}

void nc_previous_response(const nc_addr_t *addr, uint8_t seq,
                          uint16_t cluster, const uint8_t *p, unsigned n) {
    unsigned i;
    for (i = 0; i < NC_MAX_DST; i++) {
        nc_dst_t *r = &nc.dst[i];
        if (!previous_read(r) || (r->state != TX_FLY && r->state != TX_READ_WAIT) ||
            r->fly_gen != nc.generation || r->zcl != seq || !same(addr, &r->addr) ||
            cluster != (r->read_step == PREV_LEVEL ? 8 : 6) ||
            r->read_value != PREV_UNKNOWN || (r->flags & NC_REJECTED) || nc_due(nc_port_now(),
                r->state == TX_FLY ? r->due - 27000u : r->due)) continue;
        /* Read Attributes Response for exactly attribute 0, correct type. */
        if (n == 3 && !nc_le16(p) && p[2]) {
            /* A valid negative response is an application rejection, not loss.
             * Keep the APS slot until real completion. */
            r->flags |= NC_REJECTED;
            r->read_value = p[2];
            nc.last_zcl = p[2];
            if (r->state == TX_READ_WAIT) previous_wait(r, nc_port_now());
            return;
        }
        if (n != 5 || nc_le16(p) || p[2] ||
            p[3] != (cluster == 6 ? 0x10 : 0x20)) return;
        if (p[4] == 255 && cluster == 6) return; /* invalid boolean */
        r->read_value = p[4] == 255 ? 0 : p[4]; /* unavailable level; no fabricated default */
        if (r->state == TX_READ_WAIT) previous_wait(r, nc_port_now());
        return;
    }
}

void nc_confirm(''')
    t = rep(t, 'if (status) { unsuccessful(r, status); return; }\n        nc.last_aps = 0;',
        '''if (status && (nc.want_native != 3 || !r->read_step)) {
            unsuccessful(r, status); return;
        }
        nc.last_aps = status;''')
    t = rep(t, 'if (r->fly_gen != nc.generation) {\n            r->state = TX_READY; r->due = nc_port_now(); r->tries = 0; return;\n        }',
        '''if (r->fly_gen != nc.generation) {
            /* An older OFF can complete after the new motion edge. Record a
             * successful delivery before re-observing, never release its slot early. */
            if ((!status || r->read_value == 0) && reversing_pending_off(r) &&
                !(r->flags & NC_REJECTED)) r->prev_off = 2;
            restart_previous(r); r->state = TX_READY; r->due = nc_port_now(); r->tries = 0; return;
        }
        if (nc.want_native == 3 && r->read_step) {
            /* A correlated response can prove delivery in either order. The
             * SDK has finished, so the APS counter is now free for its status. */
            if (r->read_step == PREV_COMMAND && !nc.on && !status &&
                !(r->flags & NC_REJECTED)) r->prev_off = 2;
            r->aps = status;
            r->state = TX_READ_WAIT; r->due -= 27000u;
            previous_wait(r, nc_port_now());
            return;
        }''')
    t = rep(t, 'if (addr->group || !r->caps ||', 'if (previous_read(r) || addr->group || !r->caps ||')
    t = rep(t, 'r->fly_gen != nc.generation || cluster != ((r->flags & NC_FLY_LEVEL) ? 8 : 6) ||',
        'cluster != ((r->flags & NC_FLY_LEVEL) ? 8 : 6) ||')
    t = rep(t, 'nc.last_zcl = status;\n        nc.last_zcl_command',
        '''if (r->fly_gen != nc.generation) {
            /* The old OFF still owns the stack slot. Record its reply only
             * as fade-reversal evidence, never as the new intent's result. */
            if (!flying(r) || !reversing_pending_off(r) ||
                r->read_value != PREV_UNKNOWN || (r->flags & NC_REJECTED) ||
                nc_due(nc_port_now(), r->due - 27000u)) continue;
            r->read_value = status;
            if (status) r->flags |= NC_REJECTED;
            return;
        }
        if (nc.want_native == 3) {
            if (r->read_step != PREV_COMMAND || cluster != 8 ||
                (r->state != TX_FLY && r->state != TX_BLOCKED &&
                 r->state != TX_READ_WAIT && r->state != TX_DONE) ||
                r->read_value != PREV_UNKNOWN || (r->flags & NC_REJECTED) ||
                (r->state == TX_READ_WAIT && r->aps && nc_due(nc_port_now(), r->due))) continue;
            r->read_value = status;
            if (!status && (r->state == TX_READ_WAIT || r->state == TX_DONE)) previous_command_done(r);
        }
        nc.last_zcl = status;
        nc.last_zcl_command''')
    t = rep(t, 'if (status) {\n            r->flags |= NC_REJECTED;',
        '''if (status) {
            if (nc.want_native == 3 && !r->fly_on) r->prev_off = 0;
            r->flags |= NC_REJECTED;''')
    t = rep(t, 'int32_t remaining;\n        if (flying(r)) {', '''int32_t remaining;
        if (r->state == TX_READ_WAIT) {
            if (r->fly_gen != nc.generation) previous_advance(r);
            else previous_wait(r, now);
            continue;
        }
        if (flying(r)) {''')
    t = rep(t, 'level = nc.want_native == 1 && (r->caps & NC_LEVEL);',
        '''if (nc.want_native == 3 && !r->read_step) restart_previous(r);
        if (nc.want_native == 3 && previous_read(r)) {
            /* An observed level is useful only for the immediately following power read. */
            if (r->read_step == PREV_ONOFF && r->state == TX_READY && nc_due(now, r->due)) {
                restart_previous(r); unsuccessful(r, 0xf2); continue;
            }
            uint16_t cluster = r->read_step == PREV_LEVEL ? 8 : 6;
            frame[0] = 0x10; frame[1] = nc_port_sequence();
            frame[2] = frame[3] = frame[4] = 0;
            r->fly_gen = nc.generation; r->fly_on = nc.on; r->zcl = frame[1];
            r->read_value = PREV_UNKNOWN;
            r->flags = (r->flags & ~(NC_FLY_LEVEL | NC_REJECTED)) | (cluster == 8 ? NC_FLY_LEVEL : 0);
            status = nc_port_send(&r->addr, cluster, frame, 5, 1, &aps);
            if (status) unsuccessful(r, status);
            else {
                r->aps = aps; r->state = TX_FLY; r->due = now + 30000u;
                in_flight++;
            }
            continue;
        }
        level = (nc.want_native == 1 || nc.want_native == 3) && (r->caps & NC_LEVEL);''')
    t = rep(t, 'frame[2] = 4; frame[3] = nc.on ? nc.want_level : 0;',
        '''frame[2] = 4; frame[3] = nc.on ? nc.want_level : 0;
            if (nc.want_native == 3) {
                /* Request the application Default Response as well as APS ACK. */
                frame[0] = 0x01;
                if (r->read_step != PREV_COMMAND) { previous_error(r); continue; }
                if (nc_due(now, r->due)) { restart_previous(r); unsuccessful(r, 0xf2); continue; }
                frame[3] = nc.on ? r->read_value : 0;
                if (nc.on && !frame[3]) { previous_error(r); continue; }
                /* First send uses the entire requested fade, after observation.
                 * Retries after uncertain delivery use the remaining deadline. */
                if (nc.on || !r->prev_off) t = nc.on ? nc.fade_in : nc.fade_out;
            }''')
    t = rep(t, 'remaining = (int32_t)(nc.fade_end - now);',
        '''remaining = (int32_t)(nc.fade_end - now);
            if (nc.want_native == 3 && !nc.on && r->prev_off)
                remaining += (int32_t)r->off_started_tenths * 100;''')
    t = rep(t, 'else { r->aps = aps; r->state = TX_FLY; r->due = now + 30000u; in_flight++; }',
        '''else {
            r->aps = aps; r->state = TX_FLY; r->due = now + 30000u; in_flight++;
            if (nc.want_native == 3) {
                /* Do not confuse the outgoing level with a response status. */
                r->read_value = PREV_UNKNOWN;
                nc.last_zcl = 0xff; nc.last_zcl_command = 0x84;
            }
            if (nc.want_native == 3 && !nc.on) {
                if (!r->prev_off) {
                    /* OFF intent expires after 30 minutes: fewer than 18000
                     * tenths from this generation's start. */
                    r->off_started_tenths = (now - nc.born) / 100u;
                    if (nc.phase == NC_RELEASING)
                        nc.grace = now + (uint32_t)nc.fade_out * 100u + 2000u;
                }
                r->prev_off = 1;
            }
        }''')
    t = rep(t, 'nc.dst[i].due = nc.born;', 
        'nc.dst[i].due = nc.born;\n            if (nc.want_native == 3) restart_previous(&nc.dst[i]);')
    t = rep(t, 'if (r->state != TX_FLY && !(r->state == TX_WAIT && available &&',
        'if (r->state != TX_FLY && r->state != TX_READ_WAIT && !(r->state == TX_WAIT && available &&')
    t = rep(t, 'd = nc_due(now, r->due) ? 1 : r->due - now;',
        '''d = nc_due(now, r->due) ? 1 : r->due - now;
        if ((previous_read(r) || (nc.want_native == 3 && r->read_step == PREV_COMMAND)) &&
            r->state == TX_FLY && !nc_due(now, r->due - 27000u) && d > r->due - 27000u - now)
            d = r->due - 27000u - now;''')
    # A read-response is consumed before SDK parsing, only authenticated unicast
    # and only exact peer/endpoint/TSN in the transport state machine.
    rt = rep(rx.read_text(), '    owned = cluster == 10 ||',
        '''    if ((cluster == 6 || cluster == 8) && !(frame[0] & 3) && frame[header - 1] == 1) {
        if ((frame[0] & 0xef) == 8 && profile == 0x0104 && unicast && secured && address)
            nc_previous_response(address, frame[1], cluster, frame + 3, n - 3);
        /* The native client owns these responses. */
        return 1;
    }
    owned = cluster == 10 ||''')
    # Defer new background Time requests while a timed lighting transaction
    # is outstanding, including retry waits, but only within its fast budget.
    tm = root / 'nc_time.c'
    time_text = rep(tm.read_text(), '!nc_port_joined() || nc_tx_inflight())',
        '!nc_port_joined() || nc_tx_inflight() || (nc.config_window_seen & 24))')
    output.update({h: ht, cfg: ct, ctrl: control, tx: t, rx: rt, tm: time_text})
    host = root.parent / 'host/nc_port_host.c'
    if host in output:
        output[host] += """
int host_previous_response(unsigned i, unsigned value, int secured, int unicast,
                          int wrong_peer, int wrong_seq, int wrong_type) {
    host_frame_t *f = &frames[i];
    nc_addr_t a = f->addr;
    uint8_t raw[8] = {0x18, f->frame[1], 1, 0, 0, 0, 0, value};
    raw[6] = f->cluster == 6 ? 0x10 : 0x20;
    if (wrong_type) raw[6] ^= 1;
    if (wrong_peer) a.id[0] ^= 1;
    if (wrong_seq) raw[1]++;
    return nc_receive(123, a.ep, 0x104, unicast, secured, &a,
                      f->cluster, raw, sizeof(raw));
}
int host_previous_default(unsigned i, unsigned status, int secured, int unicast) {
    host_frame_t *f = &frames[i];
    uint8_t raw[5] = {0x18, f->frame[1], 0x0b, f->frame[2], status};
    return nc_receive(123, f->addr.ep, 0x104, unicast, secured,
                      &f->addr, f->cluster, raw, sizeof(raw));
}
"""
    return output
