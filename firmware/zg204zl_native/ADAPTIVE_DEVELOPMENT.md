# v0157 adaptive native control — development only

Tracks [#174](https://github.com/analienx/tuya-zigbee-switch/issues/174) and
[draft PR #175](https://github.com/analienx/tuya-zigbee-switch/pull/175).
v0156 remains the sealed reference. No v0157 image is released or qualified for
deployment. A successful host test is not a successful firmware or hardware test.

## Architecture

```mermaid
flowchart TD
    Z[Zigbee coordinator / converter] --> Q[Bounded per-device request queue]
    Q --> A[Secured configuration or master request]
    A --> P[Budgeted fast poll]
    A --> V[Validate record and fresh battery sample]
    V --> N[Candidate NV write and verified readback]
    N --> C[Commit configuration]
    N --> R[Uncertain state: reconcile by read]
    R --> C
    C --> S[Snapshot on admitted motion cycle]
    T[Time / lux / master gating] --> S
    S --> F[Fixed level and sensor-specified fades]
    S --> B[Experimental target-owned On/Off]
    F --> X[Existing native transport]
    B --> X
    X --> L[Qualified bound lamps / groups]
    N --> D[Versioned config diagnostic]
    P --> D
    C --> H[Normal poll profile]
    H --> P
```

The candidate overlay applies only to the pinned upstream and native
source used by v0156. Existing time/lux conditions, binding transport,
quarantine, occupancy acquisition, startup compiler workaround, OTA client
and reference RF configuration must be retained.

## Protocol and rollback

The manufacturer-specific cluster remains 0xfc70, manufacturer 0x1141.
Configuration is 12 bytes, little-endian:

| Offset | Meaning |
|---|---|
| 0 | Version 1 (legacy) or 2 |
| 1 | Flags: time 1, lux 2, experimental target-owned brightness 4 (v2 only) |
| 2 | Fixed target level, 1–254 |
| 3 | v1 reserved zero; v2 responsiveness profile 0–3 |
| 4–5 | Start local minute |
| 6–7 | End local minute |
| 8–9 | Fade-in, tenths of a second |
| 10–11 | Fade-out, tenths of a second |

The v2 candidate NV item is separate from the original v1 item. Read the
legacy item only when the candidate item is confirmed absent; SDK errors
must not masquerade as an empty item. After a successful write, read back
the exact bytes before committing the in-RAM configuration. A duplicate
does not write. An uncertain outcome is reconciled by read, not blind
rewrite. Without a valid configuration, uncertain persistence blocks new
native motion control.

Rollback to v0156 retains the old v1 snapshot, not later candidate edits.
Export settings before any approved transition. Validate the actual NV
layout, reset and rollback behavior on hardware before promotion.

## Polling and power

| Profile | Normal poll interval |
|---|---|
| legacy (default for migration) | Existing acquisition-linked behavior |
| battery_saver | 20 seconds |
| balanced | 5 seconds |
| responsive | 3 seconds |

These are proposed profiles, not measured battery-life guarantees.
A valid secured coordinator configuration/master request can start a 25 s
fast-poll window at approximately 1 s intervals. Another session cannot
start within 60 s of the first start. The existing timer arbitrates other
fast-poll requests; this budget does not assert that the radio is currently
awake. Initial delivery still depends on parent buffering and normal polling.
No extra battery ADC conversion is forced in the request handler.
A stale sample (>120 s) or voltage below 2200 mV rejects new writes.

## Brightness contract

Fixed mode retains the sensor-specified level and both fade durations.
Experimental previous_target_owned sends only On/Off to eligible On/Off
bindings; it does not guess the level, overwrite target brightness, or send
a Level command to a Level-only destination. The target must actually retain
its prior level and implement its own transitions. Its behavior differs
across lamps. This is explicitly **not** an implementation of independent
sensor-configured fades in previous-brightness mode.

Qualify on actual targets: manual dimming while on, manual off/on, previous
level after a completed native off cycle, retrigger during fade-out, differing
group member levels, unreachable/late targets, and independent requested
fade-in/out. Until the full contract is implemented and qualified, the
previous-brightness requirement is open.

## Diagnostics

Read native_config_status on candidate build 3001-0157 only. It reports a
separate v1, 14-byte diagnostic: stage, status, transaction counter, sampled
mV, uncertainty, configuration session budget, normal polling interval,
profile, sample age (65535 = unknown), experimental mode and last SDK NV
status. Existing native diagnostics remain compatible. The converter limits
queued requests and checks readback; a timeout alone proves neither failure
nor success. An uncertain readback must not trigger repeated writes.

## Multi-PIR design

[test_shared_occupancy.py](test_shared_occupancy.py) is an executable design
model, not deployed firmware. A powered controller owns bounded per-sensor
leases, authenticates sessions, rejects duplicates and out-of-order sequences,
and turns off only when all leases expire or clear. Manual override and
controller reboot semantics need target integration. Do not bind multiple
independent OFF senders to the same target and claim occupancy aggregation.

## Release gates

- GitHub-hosted tests of actual native C and real converter protocol on the
  exact candidate source; unchanged v0156 reproducibility gate.
- TC32 image maximum 130,816 bytes (256 bytes of reserve within 131,072).
  New-state RAM budget 512 bytes, including safety allowance. No relaxing
  either gate and no removing OTA or mandatory transport/security.
- Hardware checks: startup, real polling and awake latency, repeated
  configuration readback, migration/rollback, binding and target fades,
  missed OFF/rejoin recovery, battery current and lifetime, RF and OTA.
  Keep reference +2.61 dBm pending the +3.01 dBm comparative experiment.
- No review request or release promotion until the implementation and
  software gates are complete. Hardware-only evidence must be separately
  recorded; no automatic flash or deployment.
