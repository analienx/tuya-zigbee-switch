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
    A --> P[Bounded 500 ms fast poll]
    A --> V[Validate record and fresh battery sample]
    V --> N[Candidate NV write and verified readback]
    N --> C[Commit configuration]
    N --> R[Uncertain state: reconcile by read]
    R --> C
    C --> S[Snapshot on admitted motion cycle]
    T[Time / lux / master gating] --> S
    S --> F[Fixed level and sensor-specified fades]
    S --> B[Qualified target-owned On/Off]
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
and single-attempt discovery scan are retained.

## Protocol and rollback

The manufacturer-specific cluster remains 0xfc70, manufacturer 0x1141.
Configuration is 12 bytes, little-endian:

| Offset | Meaning |
|---|---|
| 0 | Version 1 (legacy) or 2 |
| 1 | Flags: time 1, lux 2, `previous_target_owned` 4 (v2 only) |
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

## Polling, RF signal and power

| Profile | Normal poll interval |
|---|---|
| legacy (default for migration) | Existing acquisition-linked behavior |
| battery_saver | 20 seconds |
| balanced | 5 seconds |
| responsive | 3 seconds |

These are proposed profiles, not measured battery-life guarantees.

- **Bounded 500 ms fast-poll window:** A valid secured coordinator
  configuration or master On/Off request starts a 20 s fast-poll session at
  500 ms (60 s minimum start spacing), halving coordinator read/write/readback
  latency while returning to normal polling sooner. Essential Time sync reads
  share the same 500 ms poll owner for 3 s. The existing poll owner compares
  remaining window duration (wrap-safe) and keeps OTA (`QUEUE_POLL_RATE`) and
  Poll Control fast-poll above it.
- **No motion-triggered fast-poll wakeups:** Motion and join events do not
  trigger extra radio polling bursts, conserving CR2450 battery in active rooms.
- **Faster dropped-frame lighting retry (v2):** Healthy motion/absence sends
  still complete in a single Zigbee frame with zero extra traffic. When a hop
  fails APS confirmation under a v2 configuration, retries fire at 500 ms and
  2 s instead of 2 s and 10 s (v1 retains 2 s / 10 s for baseline compatibility).
- **RF TX power (+3.01 dBm VANT):** v0157 raises `ZB_TX_POWER_IDX_DEF` from
  `RF_POWER_INDEX_P2p61dBm` (+2.61 dBm) to `RF_POWER_INDEX_P3p01dBm` (+3.01 dBm),
  the highest VANT-rail index on TLSR8258, keeping the low-current VANT supply
  mode and single-attempt discovery scan (`ZDO_NWK_SCAN_ATTEMPTS = 1`). Real
  CR2450 brownout and range testing remain required before release.
- No extra battery ADC conversion is forced in the request handler. A stale
  sample (>120 s) or voltage below 2200 mV rejects new NV writes.

## Brightness contract

- `fixed` (flag 4 clear): retains the sensor-specified target level and both
  fade-in and fade-out durations in a single Zigbee command. Supports both
  unicast and group bindings.
- `previous_target_owned` (flag 4 set, v2 only): sends a single standard ZCL
  On/Off command to qualified unicast On/Off targets (excluding groups),
  preserving each lamp's remembered brightness and target-stored transition
  times (`OnTransitionTime` / `OffTransitionTime`) with zero attribute reads
  and zero extra polling bursts.

Sensor-timed read-before-write previous brightness (`previous_timed_unicast`,
flag 8) was deliberately removed from v0157 because its two attribute reads,
Default Response wait, and 250 ms polling burst consumed ~3.5 KB of flash,
48 B of RAM, extra latency, and significant CR2450 coin-cell radio traffic.

## Diagnostics

Read `native_config_status` on candidate build `3001-0157` only. It reports a
separate v1, 14-byte diagnostic: stage, status, transaction counter, sampled
mV, uncertainty, poll request flags (bit 0 config budget), normal polling
interval, profile, sample age (65535 = unknown), selected brightness mode
(0 = `fixed`, 1 = `previous_target_owned`) and last SDK NV status. Existing
native diagnostics remain compatible. The converter limits queued requests,
retries reads once and checks readback. Candidate writes disable herdsman
deferred sending and adapter recovery. After a delivery error, the converter
can repeat a configuration command once if fresh readback confirms the original
record and transaction counter. An explicit ZCL rejection, uncertain persistence
or unexpected revision prevents retry.

## Multi-PIR design

[test_shared_occupancy.py](test_shared_occupancy.py) is an executable design
model, not deployed firmware. A powered controller owns bounded per-sensor
leases, authenticates sessions, rejects duplicates and out-of-order sequences,
and turns off only when all leases expire or clear. Manual override and
controller reboot semantics need target integration. Do not bind multiple
independent OFF senders to the same target and claim occupancy aggregation.

## v0158 networking and recovery candidate

Build `3001-0158` uses OTA file version `0x01583001`. The native workflow keeps
its image manifest, hashes of the patched native and SDK files, and linker-map
measurements as development evidence. Wired acceptance must use the exact hosted
binary after its identity and hash are pinned.

- The sensor scans all 12 binding rows and coalesces them into at most six
  unique destinations. Overflow blocks a new lighting cycle and marks
  `binding_capacity_exceeded` in `native_diagnostics`. If the room is still
  occupied after the binding rescan clears overflow, the sensor evaluates time
  and light conditions again and can start a fresh cycle. Overflow cancels a
  fade resume and allows the existing fade to finish. Earlier OFF operations
  continue, and new OFFs target only destinations where the stack accepted an
  ON or where an earlier OFF remains unresolved.
- After parent loss, a retry waiting for an SDK timer slot keeps its original
  deadline. Once a slot is free, recovery waits only for the remaining time. A
  motion event can bring that deadline forward once per five-minute cooldown
  while the pool is full. This consumes the motion retry as soon as the pending
  deadline is updated, before the Zigbee stack accepts a rejoin request.
- A group ON that expired before submission can be rearmed by fresh motion
  after the link recovers. Rejoin alone leaves expired commands dormant.
  An ON already submitted to the stack still follows the group's normal
  first-hop and repeat rules.
- The optimized SDK builds both forms of attribute discovery and shares reply
  addressing. Signed 24-bit values use two's-complement ordering, and signed
  32-bit reporting uses the full mathematical difference across both extremes.
  Hosted regressions exercise the SDK through ZCL framing and the APS send
  boundary. Physical delivery and battery draw require sensor measurements.

## Release gates

- GitHub-hosted tests of actual native C and real converter protocol on the
  exact candidate source; unchanged v0156 reproducibility gate.
- TC32 image maximum 130,816 bytes (256 bytes of reserve within 131,072).
  The 512-byte limit covers native state and its port allowance. The hosted
  comparison reports the rejoin scheduler's application `.bss` separately for
  v0157 and v0158.
- v0157 uses a 16-entry table for the existing Telink CRC32. Hosted tests
  compare its output with the pinned SDK for NV records and incremental
  OTA image checks. Measure OTA and NV timing on the sensor.
- Hardware checks: startup, real polling and awake latency, repeated
  configuration readback, migration/rollback, binding and target fades,
  missed OFF/rejoin recovery, battery current and lifetime, +3.01 dBm VANT RF
  margin on a CR2450, and OTA.
- Confirm the pending rejoin deadline keeps elapsed time across suspend and
  deep retention on the sensor, including timer allocation after wake.
- No review request or release promotion until the implementation and
  software gates are complete. Hardware-only evidence must be separately
  recorded; no automatic flash or deployment.
