# BSEED firmware availability

**Status reviewed: 2026-11-14** · [Project README](../README.md) · [Candidate release notes](releases/2026-11-02-link-policy-candidates.md) · [Release process](contribute/release.md)

> [!IMPORTANT]
> **Only firmware explicitly listed in the [public BSEED OTA index](../zigbee2mqtt/ota/index_bseed.json) is published for normal Zigbee2MQTT discovery.** A newer candidate may be sealed and independently reproducible without being hardware-accepted or offered as a public update. Do not infer a fleet release from one successful canary.

## What the states mean

| State | Evidence required | Suitable for |
| --- | --- | --- |
| **Published Router** | Accepted identity, reviewed OTA index and hardware release history | Exact supported board/role following the [update guide](updating.md) |
| **Sealed candidate** | Immutable native bytes and identity, exact-source GitHub-hosted CI | Separate authorized **one-device** canary only |
| **OTA transferred** | Transaction-matched Zigbee2MQTT outcome | Not yet sufficient to claim the firmware is running |
| **Postflash verified** | Fresh Zigbee build/role/interview and targeted functionality | Single-device evidence, not automatically a release |
| **Hardware accepted** | Full relay, metering (where fitted), persistence, recovery and mesh/soak gates | Review for promotion; publication is still a separate action |

## Published BSEED Router images

These are the **unchanged public** custom Router builds. Exact stock-to-custom wrappers are also present in the index; they are not general-purpose rollback images.

| Board | Exact custom Zigbee identity | Published Router build | Native FILEVER | Image type |
| --- | --- | --- | --- | ---: |
| TS011F-BS-PM (PM) | `b28wrpvx / TS011F-BS-PM` | `1.2.5-bseedv8u4` | `0x12053007` | 43556 |
| TS011F-BS (non-PM) | `o1jzcxou / TS011F-BS` | `1.1.3-bseedv8` | `0x11023001` | 43555 |
| TS0726-3-BS | `iedhxgyi / TS0726-3-BS` | `1.1.8-bseedv8` | `0x1102300a` | 45577 |

The six index entries consist of **three accepted custom Router images and their three exact stock-conversion wrappers**. No TS011F Client image or Router↔Client role transition is published there. A GitHub *draft* release is not a public OTA image.

## Weekly relay schedule candidates

**2026-12-02 field verification:** the sealed PM Router r25 and mains Client cli28
both returned the schedule and clock attributes over Zigbee2MQTT after installation
of the matching CI converter. The Router returned a saved daily ON entry and a
valid clock holdover; the Client returned an empty list and `waiting_for_sync`.
Both retained their ON relay state. This is device-level read-back evidence, not
proof that a scheduled transition executed or full hardware acceptance.

**Converter prerequisite:** use the scheduling-capable CI converter, not merely
one that recognises the PM build family. Follow [converter deployment](z2m_converter_updates.md)
before starting these campaigns. In Zigbee2MQTT open the socket's **Exposes**
tab, find **Relay schedule** (configuration) and **Relay schedule clock**
(diagnostic), then read back the current values. Home Assistant MQTT discovery
does not necessarily create entities for a nested list or diagnostic text;
use Zigbee2MQTT or a validated HA MQTT editor. A clock waiting for sync is
not ready for timed relay actions. Do not overwrite an existing schedule to test visibility.

Each outlet can store up to eight ON or OFF entries. After a successful clock sync, the outlet can run them locally for up to 18 hours. Times use the Zigbee2MQTT host's timezone. A reset uses the outlet's configured power-on behavior and requires another sync before scheduled actions resume.

After an OTA upgrade, re-interview the socket so Zigbee2MQTT discovers the Time client on endpoint 2. Read the Relay schedule clock diagnostic to see whether it is waiting for sync, how many seconds of holdover remain, or whether the clock has expired. Router and mains Client network recovery checkpoints wait while a valid upcoming schedule would otherwise be lost. Power loss and watchdog resets can still clear the clock. Read the schedule back after any raw Zigbee write to verify that the socket accepted and saved it.

Send the complete schedule to `zigbee2mqtt/<device>/set`. This example turns the outlet on at 06:00 on weekdays.

```json
{"relay_schedule":[{"days":["mon","tue","wed","thu","fri"],"time":"06:00","action":"ON"}]}
```

Send `{"relay_schedule":[]}` to disable scheduling. Each entry must have a unique time for every weekday it covers. The socket skips a scheduled time in the spring clock gap and uses the first occurrence of a repeated autumn time.

<!-- current-candidate-matrix:start -->
| Board | Role | Current candidate | Native FILEVER | OTA image type | Publication / acceptance |
| --- | --- | --- | --- | ---: | --- |
| PM TS011F-BS-PM | Router | `1.2.5-bseedr30` | `0x1205302C` | 43556 | Allocated 2026-12-15 for the NC switch boot-polarity fix, superseding sealed r29 · unsealed · not public · hardware acceptance pending |
| PM TS011F-BS-PM | mains Client | `1.2.5-bseedcli33` | `0x1205302C` | 65024 | Allocated 2026-12-15 for the NC switch boot-polarity fix, superseding sealed cli32 · unsealed · not public · hardware acceptance pending |
| non-PM TS011F-BS | Router | `1.1.3-bseedr24` | `0x11023023` | 43555 | Allocated 2026-12-15 for the NC switch boot-polarity fix and the OTA abort requery, superseding sealed r23 · unsealed · not public · hardware acceptance pending |
| non-PM TS011F-BS | mains Client | `1.1.3-bseedc22` | `0x11023023` | 65026 | Allocated 2026-12-15 for the NC switch boot-polarity fix, superseding sealed c21 · unsealed · not public · hardware acceptance pending |
<!-- current-candidate-matrix:end -->

## Protection and shared-hardening fixes — 2026-12-22

Unsealed, for r30/cli33 (PM), r24/c22 (non-PM) and TS0726 `1.1.9-bseedrv6` / `1.1.8-bseedcli8` (`0x11023017`, replacing sealed rv5 and the never-sealed cli7):

- PM: OFF, by command or schedule, during an overload reconnect countdown now keeps the socket OFF. A later ON withdraws it.
- PM: writing 0 to Electrical Measurement `0xFF36` clears a trip or lockout and leaves the relay state OFF.
- PM: a counter-storage fault opens the relay before the firmware stops, because overload protection stops with it.
- All: unsupported button, relay, binding and power-on settings are corrected when written, not only after a restart.
- All: the first coordinator check comes 30 s (plus stagger) after boot or a rejoin, so held meter reports resume sooner.
- Every build restarts OTA queries from its own timer after an aborted update; previously only the BSEED builds did.

## Sealed dimmer-audit candidates — 2026-12-15

PM `1.2.5-bseedr29` / `1.2.5-bseedcli32` (`0x1205302B`) and non-PM `1.1.3-bseedr23` / `1.1.3-bseedc21` (`0x11023022`) carry the shared dimmer-audit fixes (PR #197); the PM images also carry the incident-journal fixes. Sealed from run 49559635045 at `14b06e51`. Not public; same-role canaries in progress, hardware acceptance pending. Sockets use normally-open buttons, so the NC boot-polarity fix in r30/cli33/r24/c22 does not change their behaviour.

TS0726-3-BS dimmer Router `1.1.9-bseedrv5` (`0x11023016`, type 45577) is sealed as a canary from TS0726 Router recovery run 49617977569 at `019081e3`, which includes the dimmer-audit fixes and the NC boot-polarity fix. Not public; it has never booted on a dimmer, so its first OTA needs wired recovery at hand.

## Sealed shared-recovery TS011F candidates — 2026-11-14

These fresh identities are defined in `helper_scripts/bseed_pm_release.py` and `helper_scripts/bseed_nonpm_release.py`. Their shared-recovery implementation was completed and merged in PR #114 on 2026-11-10 and the images are built from that source. They were sealed on 2026-11-13 from exact-SHA CI at `720aa6b8` (sealing fixes the bytes, it is not hardware acceptance), they are not public, and they go only to single-device canary campaigns. The PM Router r22 was written by wire to Table Left on 2026-11-13 and started ([record](bseed_tableleft_r21_r22_recovery_20261113.md)). **The PM mains Client cli25 was installed over the air on KitchenSocketLeft on 2026-11-14 and is operator-confirmed working as expected for the current use case** ([canary evidence](bseed_kitchenleft_cli25_canary_20261114.md)); this is one-device operational confirmation, not general hardware acceptance or publication. The earlier 2026-11-02 train remains documented in the [dated release notes](releases/2026-11-02-link-policy-candidates.md).

The r24/cli27 and r21/c19 candidates (2026-11-19) add the pairing/rejoin-only
join blink and LED dimming (Basic `0xFF03`, BSEED default 50 %). The non-PM
Router moves to the compact `-Os -fno-jump-tables` flags to fit its OTA slot.
They were sealed on 2026-11-19 from exact-SHA CI at `0e82e3bb` (sealing fixes
the bytes, it is not hardware acceptance).

The Zigbee2MQTT converter shows each socket's uplink from the Basic `0xFF13`
link snapshot that every link-policy build (PM r19/cli22, non-PM r18/c16 and
later) already carries: the Client's parent or the Router's next hop, its LQI
and cost as the socket measures them, and link failures in the last hour. It is
read every 5 minutes; no firmware change is involved.
The sealed r23/cli26 and r20/c18 set (`2a5b0d08`) stays deployable and is
never relabelled.

The set above, sealed on 2026-11-17 from exact-SHA CI at `2a5b0d08` (PR #134; sealing fixes the bytes, it is not hardware acceptance), cuts the orphaned factory-new steering rescue to 5 minutes plus at most 2 minutes of stagger (was 45/90 minutes plus up to 15), records the Router role marker only after the role-change reset has run, and flashes the relay indicator LED in phase with the status LED while not joined. The previous sealed set stays deployable under its own identities: PM `1.2.5-bseedr22` / `1.2.5-bseedcli25` (`0x12053024`) and non-PM `1.1.3-bseedr19` / `1.1.3-bseedc17` (`0x1102301E`), sealed from `720aa6b8`. r22 was started by wire on Table Left on 2026-11-13 ([record](bseed_tableleft_r21_r22_recovery_20261113.md)); cli25 is [operator-confirmed on KitchenSocketLeft](bseed_kitchenleft_cli25_canary_20261114.md).

The PM Router and Client deliberately share one board-wide version counter but have distinct OTA image types. The same principle applies to the non-PM pair. **Never cross-flash**, change Zigbee roles using the ordinary index, rebuild under a previously sealed identity or use a GitHub build alone as deployment approval.

### Earlier sealed train

The 2026-11-02 train contained PM `r19` / `cli22` and non-PM `r18` / `c16`. The following notes describe that earlier train, not completed features of the draft above.

- **Mains Clients:** parent rescan after a measured parent-loss pattern; retain a stable parent when healthy.
- **Routers:** measured coordinator route quality and bounded route refresh, with existing recovery protections.
- **Diagnostics:** Basic `0xFF13` live policy snapshot alongside earlier `0xFF10`/`0xFF12`.
- **Safety:** reject new link-policy actions while OTA or SDK-owned network recovery is active. Keep PM sampling and relay controls board-specific.

[Read the policy thresholds and evidence](bseed_link_policy.md) · [Release notes and hashes](releases/2026-11-02-link-policy-candidates.md)

### Remaining release gates

The draft requires completed implementation, exact-source hosted verification and sealing before hardware acceptance. Each candidate then needs a fresh single-device preflight, correct installed build and role after OTA, relay and configuration retention, PM power/energy validation on PM boards, relevant parent/child routing behavior and sustained soak. Coordinate firmware or Zigbee2MQTT maintenance separately: do not run overlapping hardware operations.

For the full historical gate sequence, see [promotion gates](#promotion-gates-in-order), [PM E2E acceptance](bseed_pm_e2e_acceptance.md) and [the targeted OTA guide](bseed_targeted_ota_runner.md).

---

## Historical status snapshots (superseded, preserved as evidence)

Everything below records **what was believed or verified on the date shown**. Older sections may say “current”, “golden candidate” or “unreleased” in their original context. They are not the November 2026 candidate matrix and must not be used to select a new image.


### Candidate snapshot — 2026-10-31 (superseded)

Sealed from exact-SHA public CI at `8636ee47` and merged on `main` (#89, #90).
None is published in the public OTA index and none has hardware acceptance.

| Board | Role | Candidate | Version | Status |
|---|---|---|---|---|
| TS011F-BS-PM (`b28wrpvx`) | Router | `1.2.5-bseedr17` | `0x1205301F` (type 43556) | sealed, canary pending |
| TS011F-BS-PM | Client | `1.2.5-bseedcli20` | `0x1205301F` (type 65024) | sealed, canary pending |
| TS011F-BS non-PM (`o1jzcxou`) | Router | `1.1.3-bseedr16` | `0x1102301B` (type 43555) | sealed, canary pending |
| TS011F-BS non-PM | Client | `1.1.3-bseedc14` | `0x1102301B` (type 65026) | sealed, canary pending |

Canary order: KitchenSocketRight as PM Router (`r17`), then KitchenSocketLeft as
PM Client (`cli20`), each as a same-role single-device canary through
`helper_scripts/bseed_canary.py` (see `docs/bseed_targeted_ota_runner.md`). The
canary tool refuses while an earlier campaign for the same socket still holds an
unresolved lock (for example `update_error`), so a lock from an older workdir
cannot be bypassed by starting a new build workdir.

Live identity observed read-only on 2026-10-31 (Zigbee2MQTT database and
configuration, before any canary): KitchenSocketRight `0xa4c138075cd16ed4`
interviewed as PM Router, date code `20261011`; KitchenSocketLeft
`0xa4c138241e3de538` interviewed as PM EndDevice, date code `20260928`. The
installed Basic build of each still has to be confirmed by the campaign's
preflight before any flash; the database date codes are not build proof.

### Public-index and Client snapshot — 2026-10-13 (historical)

The public BSEED OTA index contains the accepted Router releases and their
matching stock-to-custom wrappers. It does not contain Client firmware or
cross-role transitions. Client builds have nevertheless been deployed and
exercised on individual PM and non-PM canaries; that evidence is version- and
device-specific and does not qualify the newer parent-recovery candidates.

| Board | Published Router | Earlier Client canary evidence | Parent-recovery candidate |
|---|---|---|---|
| TS011F-BS-PM (`b28wrpvx`) | `1.2.5-bseedv8u4` / `0x12053007` / type `43556` | `cli6` reported running on HifiLeft; `cli12` exercised in live metering and role-transition tests on KitchenSocketLeft | `1.2.5-bseedcli19` / `0x1205301e` / type `65024`; offline checks passed, hardware acceptance pending, not published |
| TS011F-BS non-PM (`o1jzcxou`) | `1.1.3-bseedv8` / `0x11023001` / type `43555` | `c9` OTA, reboot, and rejoin verified on BedroomSocketCabinetRight; broader release acceptance remains pending | `1.1.3-bseedc13` / `0x1102301a` / type `65026`; offline checks passed, hardware acceptance pending, not published |
| TS0726-3-BS (`iedhxgyi`) | `1.1.8-bseedv8` / `0x1102300a` / type `45577` | No Client canary evidence listed here | No parent-recovery candidate listed |

The PM/non-PM Client candidates include parent-recovery changes and passed
exact-source tests and builds. CI does not establish on-device recovery,
connectivity, relay, or metering acceptance. Keep those new candidates out of
routine OTA rollout until their board-specific hardware gates pass. See the
[Client recovery review](bseed_client_parent_recovery_20261013.md) for
implementation and verification evidence.

The dated sections below preserve earlier evidence. The November 2026 summary at the top of this page supersedes their candidate recommendations.


### OTA tooling finalization — 2026-10-10

The four sealed candidate identities below are unchanged. PM/non-PM Router
and mains-Client OTA recovery now share exact-source and candidate authority,
progress-gated retries, and per-device time diagnostics. Fresh ZCL power idle
proof applies only to PM hardware; non-PM uses its own physical-unloaded and
link-evidence gates. **Three minutes is not a validated default:** documented
Bedroom non-PM recovery required a longer request wait, while Kitchen PM and
Hifi experienced other failure modes. See
[bseed_ota_timeout_evidence_policy_20261010.md](bseed_ota_timeout_evidence_policy_20261010.md).
Firmware binaries are still sealed offline candidates; individual physical
role/relay/meter/routing acceptance must not be inferred from CI or OTA status.

### Historical sealed-set status — 2026-10-04 (superseded)

The September table below is retained as historical rollout context. The current sealed four-variant hardening set is newer:

| Socket board | Router candidate | Client candidate | Current hardware evidence |
|---|---|---|---|
| TS011F-BS-PM (`b28wrpvx`) | `1.2.5-bseedr12` / `0x12053019` / type `43556` | `1.2.5-bseedcli14` / `0x12053019` / type `65024` | Sealed/reproducible; broad per-device acceptance still required |
| TS011F-BS non-PM (`o1jzcxou`) | `1.1.3-bseedr12` / `0x11023016` / type `43555` | `1.1.3-bseedc9` / `0x11023016` / type `65026` | c9 live install/rejoin proven on `BedroomSocketCabinetRight`; full acceptance bookkeeping still pending |

The c8/c9 generation includes shared Telink clock, scheduler, network-recovery and diagnostics hardening. Client keepalive enforcement now stops overriding SDK disconnected recovery polling; rejoin/backoff is kept distinct from fresh steering; rejected starts are paced. Read-only Basic diagnostics `0xFF10` and `0xFF12` expose parent/rejoin, polling, stack latency, flash-service, frame-counter and radio evidence.

The c9 canary also showed that interrupted OTA state is retained across retries: transfers resumed from approximately 16% and 46% before the final successful apply. This does **not** mean c9 added a new direct OTA-abort algorithm: relevant deferred re-query logic predates c9. Treat the improvement as evidence for the broader timing/scheduler/network-recovery hardening, not as proof that every OTA abort root cause is eliminated.

After the successful c9 transfer, the socket reported `1.1.3-bseedc9`, live `EndDevice` ZDO role, fresh MQTT state and healthy connectivity without a power cycle. The earlier power-cycle requirement occurred while recovering the old c7 firmware from interrupted/stuck OTA/network state.

#### Fleet rollout policy from this point

Custom BSEED sockets may be advanced serially to the latest sealed firmware for their **existing board and role**, one OTA at a time. Each device must preserve exact IEEE/board/role/image identity, pass fresh link and relay/load preflight, own the network OTA lock exclusively, and complete post-flash build/role/connectivity checks before the next socket starts. Stock TS011F devices are not part of this same-role custom-firmware rollout. Cross-role Router↔Client conversion remains a separate operation with rejoin/binding implications.


Status updated on 2026-09-25. **Router goldens are released; Mains Client remains a canary and must not be advertised as a normal OTA update.** The word *golden* here means an exact, retained, hardware-accepted image for a specific board and role—not a guarantee of perfect reliability.

| Socket board | Released Router | Router OTA image type | Client candidate | Client OTA image type | Client hardware status |
|---|---|---:|---|---:|---|
| TS011F-BS-PM (`b28wrpvx`) | `1.2.5-bseedv8u4`, `0x12053007` | `43556` | `1.2.5-bseedcli8`, `0x12053010` | `65024` | **Golden candidate, built 2026-09-25 (PM matrix, clean tree)**; shares board-wide FILEVER with Router rc3 `0x12053010`; spare-canary hardware acceptance pending |
| TS011F-BS non-PM (`o1jzcxou`) | `1.1.3-bseedv8`, `0x11023001` | `43555` | `1.1.2-bseedcli5-rc2`, `0x11023012` | `65026` | **Canary passed 2026-09-25 on BedroomSocketCabinetRight** (100% paced OTA, upgradeEnd, running fileVersion + swBuildId verified on the wire); release acceptance pending owner |

The PM Router `v8u4` hardware canary passed a real IKEA RODRET child join/interview, sleepy-wake action and topology test; see [router reliability](router_reliability.md). The non-PM Router release was hardware accepted and merged in PR #27. PR #31 (Client OTA-abort recovery) and PR #28 (byte-identical non-PM Client→golden-Router recovery image) were merged on 2026-09-19. Their merge does **not** constitute a passing Client hardware acceptance test.

### Non-PM Client canary evidence (historical)

`BedroomSocketCabinetRight` has reported `1.1.2-bseedcli4`, role `EndDevice`, the canonical non-PM configuration, and relay `OFF` after the Router→Client OTA. A read-only Zigbee2MQTT/MQTT probe on 2026-09-19 succeeded on 19 of 20 relay reads: one seven-second timeout, then one approximately 2.94-second read; other successful replies were generally under 160 ms. This **fails the repeatability gate** despite successful installation and ON/OFF checks in the earlier transition campaign. Keep the existing canary under observation and do not convert additional sockets based on this run.

### Promotion gates, in order

1. Keep both exact Router goldens and their stock→Router wrappers available in `index_bseed.json`; verify file hashes and OTA headers against the checked-in binary artifacts. Never substitute a freshly rebuilt rollback payload for the hardware-proven Router image.
2. Diagnose the non-PM Client timeout with simultaneous Zigbee2MQTT/coordinator logs and a device-specific read probe. Separate MQTT-message loss, route failure, commissioning/rejoin activity and device application stalls; do not assign a cause from one timeout alone.
3. Repeat functional and recovery tests in a quiet network window, including canonical configuration, relay ON/OFF with a known safe load, consecutive relay reads, normal same-role OTA, interrupted OTA recovery, controlled disconnect/rejoin and preservation of IEEE/NVM. Record counts, timeouts, coordinator logs, build ID and role after the device has settled. **Any unexplained failure keeps the candidate unpromoted.**
4. Run the PM Client campaign on a *designated spare PM canary*, not the only working routing/measurement reference. Verify real BL0937 voltage/current/power/energy behavior with a safe known load and at no load, protections, relay, role, recovery and Client→golden-Router rollback. Also verify no regression in the remaining Router PM canary's sleepy-child behavior.
5. Publish native Client images in the normal index **only after both board-specific canaries pass**, with distinct Client image types and same-role updates. Publish Router→Client and Client→Router transitions in separate temporary indexes. The standard index must not advertise cross-role transitions.
6. Convert only a documented subset of sockets after confirming that the remaining Routers still provide adequate mesh coverage, sleepy-child parenting and redundancy. Record IEEE, board variant, intended role, installed build, rollback artifact hash and post-transition interview/bindings for each selected socket.

### Rollout safeguards

The Mains Client is an always-awake, mains-powered EndDevice; it is **not** a sleepy battery profile. Zigbee role is a compile-time stack choice, not a Zigbee2MQTT toggle. A role change resets Zigbee network state and bindings; reopen permit-join for the selected device, verify the rejoin and restore any direct bindings. Never leave a temporary cross-role OTA index active for routine updates. Keep a Router device in each area needed for coverage, and avoid concurrent OTAs, coordinator changes and Zigbee2MQTT restarts during a hardware canary. See [role-change procedure](bseed_roles.md).

`tests/test_bseed_golden_role_distribution.py` enforces the current fail-closed release index and checks that the published Router OTA files match their SHA-512, header identities and stock-conversion payloads. Revise this gate only alongside documented hardware acceptance evidence when Clients are promoted.

### Zigbee2MQTT reconnect relay read correction (integration candidate)

Zigbee2MQTT 2.14.0 `lib/extension/availability.ts` invokes the `state` converter on `device.endpoint()` after an announce; for BSEED TS011F sockets this defaults to switch endpoint 1, which exposes an **output** `genOnOff` cluster, not the relay's readable `onOff` attribute. The relay's input `genOnOff` lives on endpoint 2. The resulting `UNSUPPORTED_ATTRIBUTE` is not evidence that the relay failed to switch.

The generated PM and non-PM converter definitions now use a board-scoped wrapper around `onOff({endpointNames: ["relay"]})` that routes `convertGet` to endpoint 2 using the Zigbee2MQTT-provided `meta.device`. Normal `convertSet`, reports, exposure names and unrelated devices stay unchanged. The fix must be deployed to the live Zigbee2MQTT converter and checked against actual device-announcement logs before claiming this particular error resolved. It does **not** establish that the intermittent multi-second read delays or dropped reads have been fixed; those require separate mesh/firmware comparison and repeated canary acceptance.
