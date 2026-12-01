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
    S --> B[Qualified target-owned On/Off]
    S --> U[Timed unicast: read level then power]
    U --> K[250 ms bounded lighting polling]
    K --> P
    U --> X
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
| 1 | Flags: time 1, lux 2, previous brightness 4, timed unicast selector 8 (v2 only; 8 requires 4) |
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
Admitted motion and connected-state transitions share a separate 3 s optional window, at most once per 60 s, suppressed by low/stale battery. Essential time/target reads use the existing poll owner; it now compares remaining duration instead of original timer duration.
Timed unicast can request a 250 ms poll during the first 5 s of a lighting
intent, with a fresh sample at or above 2200 mV. Repeated motion within an
active cycle cannot reopen that window. The burst ends on completion, link
loss, expiry or low/stale voltage. An outstanding response outside that
window requests 1 s polling only until its own 3 s response deadline. The
existing owner prioritizes OTA and Poll Control. New background Time
requests defer while lighting requests faster polling. A Time exchange
already owned by the stack runs to completion.
No extra battery ADC conversion is forced in the request handler.
A stale sample (>120 s) or voltage below 2200 mV rejects new writes.

## Brightness contract

Fixed mode retains the sensor-specified level and both fade durations.
Two previous-brightness strategies are explicit, not interchangeable:

- `previous_timed_unicast` (flags 4 + 8): requires On/Off and Level bindings
  to the same qualified unicast endpoint. The sensor asynchronously observes
  current level, then target power. This reduces the healthy path to two reads
  and one timed command; already-on targets are left alone. On absence, read
  actual level then power and send Level with On/Off to zero using the fade.
  A qualified lamp must preserve and expose its previous nonzero CurrentLevel
  while off after that command. Unknown/zero/invalid levels cause deferral,
  never a fabricated default. Motion during the first 8 s of a pending timed
  OFF can resume the cycle before the lamp starts fading. An interrupted,
  still-current native fade can resume from its pre-fade snapshot. Requests use
  bounded response deadlines, peer/endpoint/TSN/cluster/security matching,
  APS-completion ownership and cycle generation checks. Established delivery
  failures retry after 250 ms and 1 s, with fresh observations of both
  attributes. The timed command requests a ZCL Default Response. A matching
  application reply can prove delivery whether it arrives before or after a
  failed APS confirmation. The radio slot remains owned until actual SDK
  completion. After completion, the original 3 s response deadline still
  applies. An APS ACK without a Default Response leaves OFF unresolved for
  later observation. A matching rejection is recorded and leaves OFF
  recoverable. Each lamp's first OFF command starts its full fade. A retry
  within that intent uses the remaining duration at 100 ms resolution.
  Unresolved OFF recovery starts a new intent.
- `previous_target_owned` (flag 4): standard On/Off for qualified individual
  targets, preserving the target's own level where supported. The lamp's
  stored transitions govern timing; these are not per-sensor fade settings.

For multiple independently timed lamps, bind each eligible endpoint
individually. Both previous modes reject group rows; timed mode also rejects
incomplete bindings. Fixed mode continues to support unicast and groups. Never mix a group fallback with duplicate unicast sends.
No standard group read can determine all individual remembered levels.
Neither strategy rewrites target transition attributes at runtime.

Both remain hardware-unqualified. The 250 ms setting, response latency and battery cost must be measured on the TLSR8258; do not claim a particular end-to-end delay from host tests. A future target-side atomic previous-level command could eliminate read traffic and cross-cluster races, but requires corresponding compatible powered-target firmware and is not implemented here. Cross-cluster reads cannot atomically
exclude concurrent manual changes; hardware must demonstrate acceptable
behavior, including manual dimming, actual OFF, remembered level after OFF,
per-sensor fade accuracy and reversal. If a lamp does not expose a valid
remembered level, the timed path is unsuitable; a powered target-side
implementation is an alternative, not a silently substituted behavior.


## Diagnostics

Read native_config_status on candidate build 3001-0157 only. It reports a
separate v1, 14-byte diagnostic: stage, status, transaction counter, sampled
mV, uncertainty, poll request flags (bit 0 config budget, bit 1 lighting 250 ms burst, bit 2 lighting 1 s response fallback), normal polling interval,
profile, sample age (65535 = unknown), selected brightness mode and last SDK NV
status. Existing native diagnostics remain compatible. The converter limits
queued requests, retries reads once and checks readback. Candidate writes
disable herdsman deferred sending and adapter recovery. After a delivery
error, the converter can repeat a configuration command once if fresh
readback confirms the original record and transaction counter. An explicit
ZCL rejection, uncertain persistence or unexpected revision prevents retry.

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
- Functional development uses the reference compiler profile first. The compile step is separate from the final size gate; development evidence uploads logs/maps/listings, not flashable binaries. Optimization follows functional completion.
- TC32 image maximum 130,816 bytes (256 bytes of reserve within 131,072).
  New-state RAM budget 512 bytes, including safety allowance. No relaxing
  either gate and no removing OTA or mandatory transport/security.
- v0157 uses a 16-entry table for the existing Telink CRC32. Hosted tests
  compare its output with the pinned SDK for NV records and incremental
  OTA image checks. Measure OTA and NV timing on the sensor.
- Hardware checks: startup, real polling and awake latency, repeated
  configuration readback, migration/rollback, binding and target fades,
  missed OFF/rejoin recovery, battery current and lifetime, RF and OTA.
  Keep reference +2.61 dBm pending the +3.01 dBm comparative experiment.
- No review request or release promotion until the implementation and
  software gates are complete. Hardware-only evidence must be separately
  recorded; no automatic flash or deployment.
