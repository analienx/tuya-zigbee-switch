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

## v0159 parent selection during recovery

Build `3001-0159` uses OTA file version `0x01593001`. It applies a separate overlay
over v0158. The v0158 native SHA-256 remains
`6047d8bff6f3d817a62b10df626e1c9aadb943b998c7048c9a26b82d3b404bb3`.

### Pinned SDK findings

The source paths below refer to [SDK_z.zip at c249d8a7](https://github.com/pvvx/ZigbeeTLc/blob/c249d8a7caddb5012d06aba580d4a53d1957f9c1/tools/SDK_z.zip).
The addresses are from the linked end-device SDK in the
[hosted TC32 listing](https://github.com/analienx/tuya-zigbee-switch/actions/runs/47396820738)
for the v0157 baseline at the same SDK pin.

1. Both controls are writable. `zigbee/common/zb_config.c:71,140` defines
   `NWK_NEIGHBORTBL_ADD_LQITHRESHOLD` and `PRE_PARENT_FIRST_WHEN_REJOIN`.
   The linked `tl_zbNwkParentChoose` loads those bytes at `0x14e54` and
   `0x14ec6`. The rejoin scan confirm calls `nwk_rejoinReq` at `0x15504`,
   and that routine calls parent selection at `0x15192`.
2. The SDK provides `nwk_neTblGetByShortAddr` and the neighbor's `lqi` and
   `outgoingCost` fields in `zigbee/nwk/includes/nwk_neighbor.h:84–86,168`.
   `zigbee/zbapi/zb_api.h:209` declares `zb_getParentShortAddr`. The cost
   function is at `zigbee/mac/mac_phy.c:403`.
3. `zigbee/aps/aps_api.h:254–268` carries the immediate MAC sender, LQI and RSSI.
   The ZCL address wrapper only contains logical addressing and security metadata
   (`zigbee/zcl/zcl.h:434–444`). The normal end-device data path into
   `nwkNldeDataInd` has no normal neighbor LQI update, and the MAC ACK/sync
   confirm dispatch exposes only status. The linked table writes show updates in
   discovery and join paths. v0159 samples APS indications at the SDK's AF
   receive boundary when the immediate sender is the current parent. Hosted
   image verification checks the linked receive hook. Local binding loopback
   provides neither a receive timestamp nor LQI and is left out of the average.
4. `zigbee/zdo/zdo_api.h:150,163` exposes the sync-confirm callback. The
   linked `zdo_nlme_sync_confirm` calls the optional entry at `0x1b962`
   and continues its normal confirm processing. The upstream entry is null.
   [Upstream callback registration](https://github.com/pvvx/ZigbeeTLc/blob/c249d8a7caddb5012d06aba580d4a53d1957f9c1/src/app_main.c#L84-L96)
5. `zb_rejoinReq` forwards to `zdo_nwkRejoinStart` at `0x1e78a`. The
   latter checks stack rejoin state and network information before posting an
   asynchronous request. It clears the same joined bit at `0x1bcda` that
   `zb_isDeviceJoinedNwk` reads at `0x1e6d8`; a started rejoin disrupts the
   joined state. The explicit rejoin failure flows via `zdo_nlme_join_confirm`
   and `zdo_startDeviceCnf`; the app sets `linkDown` on
   `BDB_COMMISSION_STA_REJOIN_FAILURE`. A hardware probe is still needed to
   measure recovery after an unsuccessful joined-state attempt.
   [Upstream BDB callbacks](https://github.com/pvvx/ZigbeeTLc/blob/c249d8a7caddb5012d06aba580d4a53d1957f9c1/src/zb_appCb.c#L367-L481)
6. `tl_zbNwkNlmeJoinRequestHandler` copies the requested channel mask and
   scan duration into the scan request and posts it at `0x15a8a`. Parent
   selection reads the previous-parent flag after scan confirmation. The flag
   therefore leaves the initial scan mask and airtime unchanged. Candidate
   choice can affect the outcome and the number of later recovery attempts.

The first two accepted recovery requests use LQI floors of 118 and 94 when the
previous parent's measured cost is unknown, above 2, or rescan mode is active.
Later requests use 69. A good previous parent and a button-initiated request
use the SDK defaults. Three parent losses in an hour enable rescan mode, which
ends after six hours without a loss. The sensor restores SDK defaults after
terminal events, a refusal, or a watchdog at 15 seconds. An accepted rejoin
holds its settings if the scheduler finds that its scan is still running.
When a retry starts after a missed terminal callback, it replaces the previous
watchdog. If the timer pool cannot reserve one, the request uses the defaults.

The new deadline cap applies to v0159. If the RTC moves backward while a retry
is waiting for a timer slot, the remaining delay cannot exceed the original
delay or five minutes. A motion-shortened deadline retains its 100 ms cap.

Zigbee2MQTT can read `parent_link` on endpoint 1. Attribute 3 of manufacturer
cluster `0xfc70` returns the 16-byte version 1 record without reporting. Poll
and first-hop lighting failure counts saturate and use windows beginning at
the first failure. The firmware adds no scans, polling or battery samples
for diagnostics. Active migration remains a separate future change, subject
to Phase 1 hardware observations and a joined-rejoin probe.

The hosted workflow packages the native bench binary and release note after two
builds agree on the native and OTA hashes and patched-source hashes. The note
records the source SHA, flash and linked application RAM. On hardware, compare
far and near parents of both router types, verify
recovery and parent identity, and measure lighting latency and CR2450 current
including a partly discharged cell. Confirm SWire boot, deadline retention
across suspend and deep retention, RF and OTA on this image.

## v0160 group control and illuminance rules

The ZG-204ZL-3.0 development identity is `3001-0160`, OTA manufacturer
`0x1141`, image type `0x0232`, file version `0x01603001`. The stage applies
after the v0159 parent overlay. The PIR-only board keeps its v0159 firmware.

- `previous_target_owned` sends explicit On and Off to bound On/Off groups
  and unicasts. Lamps apply their own stored brightness and transitions.
  A successful group first hop cannot verify receipt at each lamp.
- `condition_mode: all` retains legacy AND behavior. `any` allows one
  enabled condition to qualify independently. The time window includes
  its start and excludes its end. Darkness in `any` mode requires
  `lux_qualified: true`, a configured threshold and a usable acquisition.
  A satisfied time condition skips the motion-triggered ADC read. An invalid
  or below-range result cannot trigger lighting through the darkness branch.
- Configure `lux_qualified` only after a controlled light stimulus on that
  device. The build preserves the stored calibration. Supply or coefficient
  zero and ambiguous ADC rail readings are reported as unknown
  (`measuredValue = 0xFFFF`, level status unknown). A completed below-range
  reading retains the standard zero value and is excluded from admission.
- Read-only manufacturer attribute 4 exposes an eight-byte lux diagnostic
  record. It contains schema, last attempt status, 16-bit supply and light
  ADC values, and 16-bit age in seconds. ADC values follow the existing
  driver scaling. Age `0xFFFF` means unobserved or saturated. A read returns
  the last acquisition rather than scheduling an extra sample.
- The 12-byte configuration record still accepts v1 and v2 as legacy
  records. Version 3 adds flags for OR and qualified lux. An installation
  that writes v3 must have a recoverable configuration baseline before a
  firmware downgrade. Older firmware cannot parse the v3 record.

The stored calibration and passive readings do not establish optical accuracy
or the cause of the observed zeros. Hardware qualification requires controlled
dark, ambient and bright samples against a reference, plus actual group lamp
response, remembered brightness, absence OFF, and reboot and battery checks.
The development kit is produced by a single hosted TC32 candidate build
after the software and size gates. It does not authorize hardware deployment.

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

## v0161 degraded-parent recovery candidate

In v0159/v0160 the poor-link predicate was diagnostic only: rejoin policy
ran after SDK parent loss, so a joined sensor could accumulate failures for
hours with no reselection. v0161 (OTA 0x1141 / 0x0232 / 0x01613001) adds an
app-pass recovery trigger: six failed polls in the current hour and fresh
parent LQI below 69, or four consecutive no-ACK polls. Other statuses clear the
streak; channel-access failures do not count as parent failures.
Recovery requires the joined state, a fresh battery sample >=2600 mV,
idle SDK, unoccupied/idle native lighting, no pending/in-flight lighting
or Time exchange, and idle OTA status. It never resets pairing, opens joining, or restarts another
device. An accepted secure rejoin uses the existing owned backoff path,
first on the remembered channel with floor 118. If that request fails
or ends without a join callback, the next request prefers the old parent
with a temporary floor of zero and secure mode. The fallback is protected
by the existing watchdog; later requests restore the default policy. A
refusal that already cleared the SDK joined bit is treated as an outage. Rejected requests restore SDK
settings and retain the joined state. Proactive attempts cool down for six
hours (five minutes after a rejected request that leaves the device joined), and a successful join clears
the old poll evidence. A move is not proof of improved RF performance.
The existing diagnostic bytes 10/11 count proactive attempts and indicate
moved, same parent, refused, recovery underway, fallback or disconnected.
Attempt history survives disconnect in RAM, not a cold boot. v0160 and
earlier remain unchanged. No additional polling timer is introduced.

Do not deploy until the exact hosted C tests, compiled image, flash reserve,
RAM budget and artifact identity pass. Qualify on one poor-parent sensor:
observe parent change or a bounded same-parent outcome, fresh motion,
independent On/Off behavior, recovery after the overnight coordinator
shutdown, config/OTA continuity, and actual battery current. A green build
alone does not qualify RF improvement or battery life.

Review evidence: the exact v0160 hosted listing at 0x14e0c
(tl_zbNwkParentChoose) loads each candidate LQI at offset 25 and compares
it against NWK_NEIGHBORTBL_ADD_LQITHRESHOLD (map address 0x842218).
The branch at 0x14e48 skips values below the floor. Previous-parent
preference is a later branch using PRE_PARENT_FIRST_WHEN_REJOIN
(0x842209). The floor is therefore a selection gate, not merely an
insertion gate; it cannot guarantee a stronger available alternative.
The MAC poll-confirm handler reports NO_ACK through NWK status, and
zdo_nlme_sync_confirm forwards status to the application. An exact
SDK parent-loss threshold is not established by these routines.
The reference compiler profile is retained for direct comparison.

Round 3 SDK evidence (v0160 listing from 47633969981):
- zdo_nlme_sync_confirm 0x1b94e copies status byte unchanged before invoking
  the app callback; 0xe9 is also compared directly at 0x1b95c.
- zdo_nlme_status_indication 0x1c018 increments the link retry counter on
  NWK status 9 and calls the threshold getter; zdo_af_get_link_retry_threshold
  reads offset 8 of zdo_cfg_attributes. zdo_init copies 24 initial bytes
  from 0x1f884; offset 8 is 5. This establishes the initial value, not a
  guarantee about runtime writes or callback scheduling.
- zdo_nwkRejoinStart 0x1bcca clears joined before zdo_nwkRejoinReqSend;
  the latter returns 0x8a if allocation at 0x1b776 fails. The harness
  now models both refusal outcomes and requires owned recovery if detached.
- v0161 reports NO_ACK only under poll_failures_60m and adds the explicit
  poll_no_ack_60m alias; v0160's field retains its original meaning.

### Final size pass (review #164)

The reference-profile v0161 image at 39e9df38 measured 130836 bytes,
20 bytes above the 130816-byte limit (236 bytes physically free).
The compact OTA wire implementation reduced the linked image by 464
bytes versus b6d1a453. Keep the 256-byte reserve and previous sealed
variants unchanged. The final pass removes duplicate joined/unknown-parent
guards, schedules only positive scheduler delays and initializes fallback
once in the ordinary retry callback. The harness models the real joined
predicate and verifies a detached refusal owns a retry before fallback
starts. No cooldown or packed SDK structure layout changes are included.
The exact hosted image is the authoritative size measurement.
## v0162 liveness candidate

Build `3001-0162`, OTA `0x1141 / 0x0232 / 0x01623001`. The app requests
the coordinator's ZDO Node Descriptor after an hour without secured inbound
coordinator traffic. Each request owns a five-second receive window through
the existing fast-poll scheduler. After retries at two and ten minutes, the
sensor checks the current parent. A responding parent keeps the sensor joined.
A missing parent response enters the existing outage scheduler, which tries
floors 118, 94, 69 and 0, then alternates 69 and 0. Floor 0 prefers the old
parent. A directly attached coordinator and parent share one address, so SDK
parent loss still drives recovery in that topology.

After both initial retries, the coordinator path is checked every 80 minutes.
Each failed check revalidates the parent. This sets an eight-hour bound of eight
coordinator probes and six parent probes, with zero rejoin attempts during the first eight hours while the
parent answers. After eight hours without coordinator contact, a responding
parent permits one route-repair recovery episode per six hours. This is a
conservative interpretation of the prolonged route-outage exception in #164:
normal overnight shutdown does not trigger a scan. A fresh coordinator frame
cancels a pending route repair; successful rejoin does not clear the cooldown. The shorter interval protects the 90-minute recovery target
for silent restoration. The six-probe budget in #164 would require a slower
detection target or an independent restoration signal.

The last-resort reset requires at least 24 hours of uptime, six hours without
coordinator contact and two hours of continuous scheduler recovery. OTA blocks
it. The reset reason and count use a TLSR8258 retained analog register. The
watchdog uses a two-second awake timeout. On hardware, verify that it survives
normal sleep and OTA/NV writes, then confirm a deliberate awake stall after a
retention wake produces a watchdog reset. The parent-link converter reads the
v0162 diagnostic record alongside older firmware records.

## Faster recovery in v0163

Build `3001-0163`, OTA `0x1141 / 0x0232 / 0x01633001`. The higher OTA
version lets sensors running v0162 take this update through the normal forward
path. The diagnostics format is compatible with v0162.

The sensor checks the coordinator after five minutes without secured inbound
coordinator traffic. Two retries follow at 30 and 60 seconds. If all three
checks miss, two parent probes confirm loss before starting the rejoin
scheduler. In the host harness, a quiet child whose polls still receive ACKs
starts a rejoin just over seven minutes after the last coordinator contact.

The first four rejoin attempts try floors 118, 94, 69 and 0 in quick succession
on the saved channel. Subsequent waits grow through 1, 2, 4 and 8 minutes.
Once the network channel is known, two attempts out of every eight scan the
full channel mask, one in each security mode. An unknown channel uses the
full mask.

A responding parent keeps the sensor joined. Coordinator retries are spaced
2, 4, 8, 15 and then 30 minutes apart. Eight hours of silence with a responsive
parent uses 21 coordinator probes and 19 parent probes in the host harness.
This exceeds the original six-probe budget. A fresh coordinator response
resets the cadence. The eight-hour route-repair threshold and six-hour
cooldown apply to the responsive-parent case.

Hardware acceptance targets recovery within ten minutes of a usable path
returning after a parent power cycle or dropped child link. Test without a
button press or motion. A quiet coordinator return with a responsive parent
can take up to 30 minutes to reach the next scheduled check. Measure charge
per successful probe, failed probe and rejoin scan, and verify watchdog
behavior through sleep, OTA and NV writes.

## v0164 recovery candidate

Build `3001-0164`, OTA `0x1141 / 0x0232 / 0x01643001`. The app checks
the SDK join state at the next due probe when the stack is idle. If a
non-factory-new sensor has lost its network without a loss callback, the app
starts the existing retry scheduler. A link-down state with no retry owner
also gets a timer or a pending allocation. An existing retry keeps its
deadline and security mode. Tracking starts once per outage, including a
failed restored-network startup, so the existing last-resort reset can
evaluate the elapsed outage.

After the opening 118, 94 and 69 LQI thresholds, each eight-request cycle
uses 0, 69, 0, 0, 69, 0, 69 and 69. The previous two-entry alternation
paired every relaxed attempt with the same security mode. The new cycle
permits weak parents with either mode on both masks, including secured
rejoins on the saved channel. The request times and scan count are unchanged.
Direct coordinator children and devices missing a parent address now use
the same eight-hour route repair threshold and six-hour cooldown as devices
with a responding router.

On hardware, capture fresh parentLink v2, coordinator contact and outbound
sensor reports before and after a parent outage and overnight coordinator
shutdown. Check recovery without motion, with the old parent absent, and
with only a weak parent accepting secured rejoins. Measure current and
verify native OFF delivery, retention wake and OTA behavior. A cached
occupancy event after bridge restart cannot establish device recovery.

## v0165 Time window and PIR-only recovery

Build `3001-0165`: ZG-204ZL `0x1141 / 0x0232 / 0x01653001` and PIR-only
ZG-204Z `0x1141 / 0x0240 / 0x01653001`, both hardware-unqualified.

A Time reply is accepted for 10 seconds instead of 3, with a matching
fast-poll window. One APS retry or a busy coordinator could exceed 3 seconds,
and time-based motion rules then waited 30 seconds or longer for the next
request. Lighting now waits only for the Time request's APS confirmation, so
the longer window does not delay a lamp.

The PIR-only build previously stopped at v0159. It now takes the same v0160
and liveness sources, including the coordinator probes, rejoin scheduling and
last-resort reset. It has no light sensor: lux conditions stay refused and
the lux diagnostics attribute reports no sample. The wired launcher still
carries only v0159, so v0165 for the ZG-204Z is an OTA or bench image.

On hardware, repeat the v0164 outage checks on a ZG-204Z, and confirm that
motion during a Time request lights the lamp at once.
