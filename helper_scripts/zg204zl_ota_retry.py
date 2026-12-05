"""Bounded, wake-aware qualification for sleepy ZG-204ZL devices.

This module only retries read-only OTA CHECK and Basic read operations.
It never sends FLASH, changes configuration, or interprets a stale report
as proof of identity. The caller still verifies the exact candidate offer.
"""
import json
import random
import time

CHECK = 'device/ota_update/check'
ACTIVITY_FIELDS = frozenset(('occupancy', 'battery', 'voltage', 'illuminance',
                             'illuminance_lux', 'temperature', 'last_seen'))


def wait_activity(bridge, target, seconds, *, clock=time.monotonic):
    deadline = clock() + seconds
    while clock() < deadline:
        try:
            topic, body, retained = bridge.next_message(deadline)
        except TimeoutError:
            return False
        if (topic == 'device/' + target and not retained and isinstance(body, dict)
                and ACTIVITY_FIELDS.intersection(body)):
            return True  # hint only, not verified radio identity
    return False


def transient_nonresponse(reply):
    return (reply.get('status') == 'error' and
            "device didn't respond to ota request" in str(reply.get('error', '')).lower())


def qualify(bridge, *, target, ieee, index_url, token, save, probe,
            attempts=12, budget_seconds=1800, clock=time.monotonic,
            jitter=random.uniform, report=print):
    """Retry explicit nonresponse only, with distinct transaction tokens.

    Start immediately. After a definitive Z2M query error, look for a fresh
    target report instead of blindly resending on a fixed cadence. If no
    report arrives, perform a bounded read-only Basic identity probe; a
    successful probe is followed immediately by the query. A failed probe
    is not a permanent veto: the next OTA request may reach a later poll.
    Exceptions from request_ota (including uncertain acknowledgement)
    propagate; never overlap requests whose outcome is unknown.
    """
    if type(attempts) is not int or not 1 <= attempts <= 20:
        raise ValueError('OTA check attempts must be 1..20')
    if not 95 <= budget_seconds <= 3600:
        raise ValueError('OTA check budget must be 95..3600 seconds')
    deadline = clock() + budget_seconds
    last = None
    for attempt in range(attempts):
        if deadline - clock() < 95:
            break
        if attempt:
            window = min(jitter(18, min(85, 30 + attempt * 8)),
                         max(0, deadline - clock() - 115))
            hinted = wait_activity(bridge, target, window, clock=clock)
            report(f'{target}: retry {attempt+1}/{attempts}, activity_hint={hinted}', flush=True)
            if not hinted and deadline - clock() >= 115:
                verified = probe()
                report(f'{target}: live Basic identity probe={verified}', flush=True)
        if deadline - clock() < 95:
            break
        request_token = token + '-check-' + str(attempt)
        reply = bridge.request_ota(CHECK, {'id': ieee, 'url': index_url}, request_token, 95)
        save(attempt, reply)
        last = reply
        report(f'{target}: OTA check {attempt+1}/{attempts}: {reply.get("status")} '
               f'{reply.get("error", "")}', flush=True)
        if not transient_nonresponse(reply):
            return reply
    if last is None:
        raise TimeoutError('No OTA qualification request fit within the retry budget')
    return last


def await_offer_state(bridge, target, url, source, destination, *, seconds=20,
                      clock=time.monotonic):
    """The check response can precede the device's update-state publication.

    The publisher URL is unique to this attempt. Never use another offer's
    installed-version state or accept a retained status for a different URL.
    """
    deadline = clock() + seconds
    while True:
        state = bridge.updates.get(target) or {}
        if state.get('latest_source') == url:
            if (state.get('installed_version'), state.get('latest_version'),
                    state.get('state')) == (source, destination, 'available'):
                return True
            if (state.get('installed_version') not in (None, source) or
                    state.get('latest_version') not in (None, destination)):
                raise ValueError('OTA offer state contradicts pinned version')
        if clock() >= deadline:
            return False
        try:
            bridge.next_message(deadline)
        except TimeoutError:
            return False
