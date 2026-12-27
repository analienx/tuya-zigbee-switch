---
name: bseed-zigbee-ota
description: Build, verify and seal BSEED firmware candidates and conduct single-device Zigbee2MQTT OTA campaigns with hardware acceptance gates.
---

# BSEED Zigbee OTA maintenance

## Start here: migrate a socket with one command (2026-11-18)

For an ordinary socket migration use `helper_scripts/bseed_socket_migrate.py` ([docs](../../docs/bseed_socket_migrate.md)) instead of hand-writing profiles, wrappers and publish commands. It drives the canonical campaign below and keeps every gate in this file.

```
set BSEED_SITE=<private site.json>
python helper_scripts/bseed_socket_migrate.py plan    --device NAME --to client|router|same   # read-only; writes the private workdir
python helper_scripts/bseed_socket_migrate.py publish --device NAME                            # image + index to HA, served hash checked
python helper_scripts/bseed_socket_migrate.py run     --device NAME                            # waits for the lease, flashes and checks postflash state
python helper_scripts/bseed_socket_migrate.py release --device NAME --authority "<owner's words>"
python helper_scripts/bseed_socket_migrate.py queue   --device A --device B --to client [--release-authority "<standing acceptance>"]
```

`plan` discovers the live identity, picks the route and the sealed candidate from the site's `candidate_package`, builds the stock or FORCE wrapper when needed, and reads any required neighbour table. It validates the profile, version policy, relay-preservation policy and applicable recovery gate. `run` resumes a stopped transfer only through `reconcile-source` and only while OTA progress strictly increases (at most `--max-resumes`). Routes include compatible stock PM Router → BSEED PM Router, the separately authorized stock PM Router → PM Client route, custom PM same-role and FORCE transitions, and custom non-PM same-role updates that the recovery gate admits. Stock PM Router → BSEED PM Router requires a fresh stock relay read during preflight and again before the OTA request. The `migrate run` entry point is serial; this does **not** mean the coordinator can update only one socket. For same-role parallel updates use `bseed_ota_autopilot.py run-many` for a fresh group, or `run` to add a new peer to an existing group. Each OTA reconciles failures independently under a per-IEEE coordinator lease, without bypassing exact device, load, hash or acceptance gates. See `docs/bseed_ota_autopilot.md`.

### A converted socket that never comes back (2026-11-18)

**Owner rule (2026-11-19): rejoin network-wide, never scoped to one parent Router.** "I don't like when you specify its parent, it usually doesn't work anyway ... gets resolved when you allow to join all." Role-change profiles therefore default to `join_mode: "network-wide"`: the campaign's rejoin step opens joining on the coordinator and every Router, `join_seconds` at a time, until one monotonic deadline (at most 2100 s: boot plus both steering rescues) fixed as the first request is sent; the last window is shortened to what remains and nothing opens past the deadline. A foreign join is closed from the MQTT callback and the deadline by a timer, so closing never waits on a blocking device check. A remainder under 30 s is never opened, and a target announce arriving just after closing is still checked. Network-wide joining exists only for role migrations that need a fresh association: the tool requires `--from-role` different from `--expect-role`, the cached inventory type must be one of the two, and a same-role profile may not set `join_mode`. A network-wide profile's `join_total_seconds` defaults to and may not exceed 2100. Joining counts as closed only when Zigbee2MQTT acknowledges the close and its bridge info reports `permit_join` false; an open answered after the close triggers another close. A profile with `join_via` but no `join_mode` (the old contract) is refused before any flash until `join_mode` is set explicitly (other modes still load it); new plans set it. A foreign device that joins is reported with its removal command; the tool never removes devices itself. `join_mode: "scoped"` plus `join_via` remains an explicit opt-in. This is separate from `allow_join_all_fallback` (the resume supervisor's source-recovery fallback), which stays false.

A stock → `cli` Client normally rejoins by itself within about 90 s (RightR). Scoped windows failed twice: WindowLeft spent 70 minutes in them plus a power cycle, CabinetL 15 minutes; CabinetL then joined about 2 minutes into a network-wide window without any reset. If even the network-wide window ends unconfirmed (both LEDs flashing together means the firmware is running and searching, not bricked):

1. The owner presses the button 10 times quickly (multi-press network reset: Zigbee pairing only; firmware, configuration and calibration stay).
2. One more window: `bseed_z2m_rejoin_window.py --network-wide --from-role <profile preflash_role> --expect-role <profile postflash_role> --seconds 120 --total-seconds 300 ...` (for stock → Client: `--from-role Router --expect-role EndDevice`; WindowLeft joined 16 s in).
3. Continue with `metadata`, `restore-state`, `provision-pm`, `postflash`. The reset brings the relay up ON, so a loaded socket needs `pm_expected_idle: false`; the idle gate is a no-load proof and must not be weakened otherwise.

## PR #114 software acceptance — owner instruction 2026-11-07

The owner has no noncritical hardware and requested that software checks
determine PR readiness. Hardware validation will come from production
deployment. Follow `docs/RECOVERY_PR114_SOFTWARE_ACCEPTANCE.md`.
Earlier documents requiring physical trials before source review or merge
are superseded for this PR. Record hardware results as unmeasured until
observed. Exact-device live campaign checks and incident locks still apply.

## Wired SWire recovery (2026-11-10)

For a device that no longer starts, follow `docs/flashing/swire_recovery.md`
and use `helper_scripts/telink_swire_recovery.py` with the
`bseed-pm-wired-kit-<sha>` or `bseed-nonpm-wired-kit-<sha>` artifact of the
role matrix run at the chosen commit. The TS0726 3-gang uses
`prepare --device bseed-ts0726` (released image from `index_bseed.json`). It rewrites the selected slot and keeps NVM,
IEEE address and calibration. Never use "Erase All Flash" on a paired device.
Flash the kit's `image.bin` (the finalized image inside `forward.ota`), not
`forward.bin`. The method is TX-only: the receipts record bytes sent, not
bytes written, so acceptance is the device's own fresh Zigbee evidence. Optional
read/inspect/verify commands establish flash contents. In-place recovery uses
the matched full baseline, exact reference images and --slot A or B with
--full-slot; B is refused unless the baseline proves A is disabled. Use --hold
to defer restart until readback verification. Supplying a baseline selects a
verified session: stage -> read -> verify -> activate -> read -> verify. Agent
JSON writes require a private --session, --operation-id and confirmed --target-id.
Use status/reconcile for uncertain operations; never retry a write with a new ID
or change work directories to bypass it. Incident OTA locks remain unchanged.

## Standing operator authorization — BSEED fleet (2026-11-03)

The current BSEED network operator has **already explicitly accepted the possibility of permanently losing a device during experimental firmware OTA**, and has instructed that this risk sentence **never be requested again** for this operator's BSEED device fleet. This acknowledgement covers all devices and subsequent updates managed under the same operator's deployment, not only a particular bedroom socket. **Do not ask for it again** during a new canary, resume, or follow-up. See [the visible repository-wide risk policy](../../docs/bseed_ota_operator_authorization.md) and the [OTA update guide](../../docs/updating.md).

This is **risk awareness**, not a technical bypass: continue to confirm the selected IEEE/board/role, real physical load status, sealed image hash, known network ownership, fresh Zigbee link, update/progress correlation, coordinator-admitted per-device OTA scheduling (including reviewed multi-slot operation) and final postflash evidence. Device/candidate-specific hash acceptance is a separate engineering gate; obtain that evidence or update the exact-image policy without asking the already-answered irreversible-loss sentence. Other repository users must independently opt in; this operator's acknowledgement is **not** consent on their behalf.


## Same-role canary entry point (2026-10-31)

For a same-role canary of a sealed candidate, use `helper_scripts/bseed_canary.py run`
with a private site file (see "One-command same-role canary" in
`docs/bseed_targeted_ota_runner.md`) instead of hand-writing a campaign profile.
It only orders the existing gated modes; every rule below still applies, `--flash`
still needs this session's exact-device identity and physical-safety verification (the operator's standing loss-risk consent is already recorded), and its checklist output
is not hardware acceptance. Cross-role work stays on `--mode transition`.

## PM physically unloaded preflash route (2026-10-10)

An offline PM sensor is **not itself a reason to block firmware OTA** if the
custom PM TS011F-BS-PM socket is independently verified physically unloaded.
Explicitly set `pm_preflash_load_proof=physically_unloaded` in its PRIVATE
profile and supply `--confirm-load-unplugged` with exact IEEE for every new
flash/transition attempt. `require_pm=true` stays mandatory. Read-only
preflight/check can proceed without a new activePower sample on that route.
The default `meter` route still demands a genuinely new raw ZCL report;
cached 0 W never counts. Do not infer unloaded status from the target's name
or a relay MQTT state. OTA hash, source firmware, image server, network
ownership and converter telemetry quarantine still gate flashing.
Postflash PM metering and physical load-to-zero acceptance remain mandatory.
See docs/bseed_targeted_ota_runner.md.

## 2026-10-10 four-variant timing correction

Read docs/bseed_ota_timeout_evidence_policy_20261010.md before recommending a
per-image-block timeout or resuming any PM/non-PM Router/Client OTA. The prior
three-minute KitchenLeft PM Client setting is a **device-specific** acceptance
parameter, not a fleet standard. A non-PM Bedroom Client previously timed out
with 300,000 ms while still alive and later completed with 1,800,000 ms, and
Hifi's own earlier 150/600 s attempts failed at different offsets. A gap
between MQTT percentage messages is NOT proof of no device block requests.
Hifi's experimental 180,000 ms profile was reverted to 1,800,000 ms until a
transaction-matched raw block trace supports safer tuning. New read-only
helper_scripts/bseed_ota_activity_report.py and supervisor status surface
progress timing without claiming timeout safety or authorizing another OTA.
Both hardware boards and both firmware roles keep their independent sealed
payload hashes and hardware acceptance gates. Use **GitHub-hosted CI only** for
repo verification; inspect/edit locally without running repository test/build.

Use this skill for BSEED firmware builds, release tooling, OTA flashes, transfer failures, role transitions, rejoin diagnostics and handoffs. Read `docs/bseed_targeted_ota_runner.md` and the target's latest evidence before any firmware write. Do not substitute conversational recollection for current hardware identity.

## Current build workflow (2026-09-28)

For consolidated PM candidates, read [build-and-verify.md](references/build-and-verify.md).
It supersedes historical build-version recommendations below, not incident evidence.
`helper_scripts/bseed_pm_release.py` defines the current native Client/Router pair;
the identity registry seals those bytes. Cross-role canary interchange uses only
the private FORCE transport in `docs/bseed_force_test_transition.md`. Run required
verification on public GitHub CI at the exact SHA, download its artifacts, and use
`bseed_pm_seal.py` to verify and seal them. Offline build/tooling work authorized
by the user does not require separate flashing permission. A green build does not
establish hardware acceptance.

PR #56 contains the four-variant source/tooling remediation and exact-head CI
workflow. Read `docs/bseed_issue55_finalization.md` and the independent-review
triage for the findings/history. PM and non-PM Router/Client identities remain
separate; no current candidate is hardware- or fleet-approved until its own
physical/radio/retention/soak gates pass. The version policy also covers TS0726
as Router-only sealed updates; FORCE is limited to the two TS011F socket boards.

Basic `swBuildId` must fit 16 ASCII bytes. A fresh wire read can show that a
longer string was rejected by Herdsman while its cache remains stale. Preserve
the actual command and response: Read Reporting Configuration status 139 is
NOT_FOUND, not an unsupported Read Attributes response (134). An OTA Query
Next Image's image type is a transport identity, not a ZDO role descriptor.
Confirm each independently. Do not infer missed code changes from stale cache
or confuse a Client-header Router payload with a Client firmware release.

## Project identity and current Router canary

Call these BSEED-specific builds **Analienx BSEED firmware (based on Romasku)**. Attribute the underlying Romasku switch framework and preserve its license, links and generic device identity. The upstream-derived Z2M converter helper named `romasku` is not evidence that every build is an unmodified upstream release.

2026-09-20 KitchenSocketRight: one 32-byte `v8u5-rc1` Router OTA retry returned transport `status: ok` after a previous 50-byte-ceiling `ABORT`. The first postflash verifier ran **before** a target re-interview; its build was stale. One targeted re-interview subsequently returned `ok`, but Zigbee2MQTT still reported `v8u4`, with `state_relay: OFF` versus preflash ON and energy 0 versus 11.72 kWh. Its device identity and NWK/Router role remained intact. Therefore **hardware is unconfirmed**, the retry campaign lock remains `ota_transfer_ok_postflash_unverified`, and no new OTA, relay command, reset or provisioning is permitted as a consequence of transfer completion alone.

## Invariant: OTA transport is not firmware acceptance

OTA `status: ok`, 100% transfer and stock-facing outer `file_version` establish transfer completion only. Acceptance additionally requires actual installed firmware build, completed re-interview, correct Zigbee role, live endpoint reporting, relay/load safety, bindings, metrology and network stability. An old Router row in Zigbee2MQTT's database does not prove the stock firmware is running after a role change.

## Procedure

1. Confirm exact IEEE, model, manufacturer, board and stock OTA tuple; verify firmware provenance/hash and recovery path. Independently establish what the attached load is and whether power interruption is safe. Privately back up Zigbee2MQTT database, configuration and coordinator. Inspect **all** live OTA campaigns; a per-workdir lock is not network-wide.
2. Copy `docs/bseed_ota_profile.example.json` to a **private path outside git**. Populate exact target, image, SHA-256, native payload, stock-facing tuple, expected build/role, MQTT settings, workdir and one-entry index locations. Never commit credentials, private logs, images or backups.
3. Run `python helper_scripts/bseed_ota_campaign.py --profile PRIVATE.json --mode prepare` to build a private single-target index. Serve the index and image on the LAN, keeping the fleet OTA index unchanged. Run `--mode preflight`, then `--mode check`; inspect the response URL, identity, relay and target-specific lock.
4. Only with explicit authorization for the exact device, run `--mode flash --confirm-ieee 0xEXACTIEEE` for same-role updates or `--mode transition --confirm-ieee 0xEXACTIEEE` for cross-role OTA (network-wide rejoin by default; `join_mode: "scoped"` needs a verified `join_via` Router). The primitive campaign command never retries a failed OTA itself. For a **same-role** `ABORT`/timeout, automatic resume is allowed only through `bseed_ota_resume_supervisor.py resume-same-role`: canonical source reconciliation must succeed, recovery remains scoped/coordinator only (no Join All), and the failed iteration's maximum reported OTA progress must be **strictly greater** than the preceding iteration. The first failed transfer is compared with a 0% baseline. Equal, lower or missing progress is a hard stop. Failed preflight, identity/hash mismatch, active `ota_running`, successful transport with failed postflash verification, or unrecoverable link recovery never auto-retry firmware. Capture transaction-matched responses and block-level debug logs. Do not restart Zigbee2MQTT, coordinator, HA or MQTT during the transfer.

   **Progress/lifecycle rule:** the canonical campaign runner must stay responsible for the OTA transaction even when the assistant stops polling. Do not replace it with an ad-hoc MQTT "start-only" sender and then disconnect the only observer. `request_timeout_ms` is the **per-image-block-request inactivity ceiling**, not the whole-transfer timeout. For the current hardened PM Client canary use the explicitly reviewed private-profile value (Kitchen cli12 acceptance: 180000 ms / 3 min). `bseed_canary.py` defaults to 300000 ms (5 min) since 2026-11-01 so a stalled client fails fast and the next campaign resumes from its retained partial image; see `docs/bseed_ota_timeout_evidence_policy_20261010.md`. Keep `monitor_seconds` as a separate generous deadman only. The runner writes `LIVE_STATUS.json`; `--mode status` shows it with the campaign/network locks. If the user wants to watch progress without assistant chatter, run the canonical command in a visible terminal and stop assistant polling, not the transaction monitor.
   
   If a runner/observer is lost and the work lock remains `ota_running`, **do not retry**. First run `--mode reconcile-source --confirm-ieee 0xEXACTIEEE`. It may release stale ownership only after fresh proof that the exact preflash build/role is still installed, no active OTA is observed during a bounded quiet window, and the exact candidate remains offered by a transaction-matched OTA check. Its result `source_unchanged_reconciled` explicitly means transport success=false and hardware acceptance=false.
5. For **every same-role OTA**, after exact transaction-matched transfer OK, automatically run one target-only `device/interview` via `helper_scripts/bseed_z2m_postota_reinterview.py` before provisioning, postflash PM audit, or acceptance. Require the exact IEEE/name/manufacturer/model, Router/Client role, completed interview, and **fresh matching software build** after the response. The profile-driven `flash` now runs this step by default. If Zigbee2MQTT refuses that request only because its own interview of the target is already running (the post-OTA reboot announce starts one), the helper waits for that interview to end and sends exactly one fresh request; the in-flight interview is never used as evidence. PM telemetry quarantine is released only after that fresh interview confirms the expected build and role. If interview succeeds but the build still differs, stop with private evidence and leave the campaign unverified; never interpret the date code, header version or OTA `status: ok` as a substitute for the build. A separately authorized `--mode reinterview --confirm-ieee EXACT` can resume the metadata step without reflashing; it never auto-retries the OTA. Do not perform repeated interviews indefinitely.
6. For a role change, automatically use a bounded network-wide permit-join window (or the scoped opt-in) and verify the device rejoined by the same IEEE. Check live ZDO role versus Zigbee2MQTT cached type; if stale, send one target-only `device/interview` and verify it updated. Do not remove/force-remove, factory reset or power-cycle for stale metadata. `--mode rejoin` and `--mode metadata` resume those phases without reflashing. Then run `--mode postflash` and review its private JSON evidence. Its `postflash_candidate` is not final acceptance: independently validate live relay behavior, client parent/rejoin, expected endpoint and PM reporting, existing bindings, physical connected load and long-term stability. Do not mark a campaign `postflash_accepted` merely because its OTA transport was successful.
   The window is re-opened `join_seconds` at a time until the target rejoins or `join_total_seconds` pass (default 2100 for both; network-wide at most 2100, scoped at most 2700), because a role-changed socket retries on its own schedule (60-90 s after a clean failure, or only after its orphaned-steering rescue reboot). A device new to the network joining meanwhile aborts the run and closes joining immediately.
7. **Preserve group membership and reporting** with `"preserve_device_state": true` in the private profile (2026-11-17: five converted sockets were found silently out of every Zigbee2MQTT group). A stock-to-custom image moves the relay and its Groups cluster from endpoint 1 to endpoint 2, and a role change erases the socket's group table and reporting setup, while Zigbee2MQTT keeps listing the old membership and treats the device as configured. With the flag, `flash` and `transition` run a read-only `helper_scripts/bseed_z2m_device_state.py snapshot` before any firmware write (a failed snapshot blocks the write; a resumed campaign keeps its first snapshot) and `restore` after the rejoin/interview, before postflash: one target-only `device/configure` when the role changes to Router (`post_ota_configure` overrides; PM Clients keep `bseed_pm_provision`), then the new relay endpoint is added back to each snapshotted group and verified by asking the device. Restore never removes membership or sends On/Off or group commands; any group it cannot verify stops the campaign before `postflash_candidate`. `--mode snapshot-state` and `--mode restore-state --confirm-ieee EXACT` run the steps alone. Socket defaults are endpoint 1 for stock `_TZ3000_`/`_TZ3002_` firmware and 2 for custom; other boards must set `preflash_relay_endpoint` / `postflash_relay_endpoint`. Zigbee2MQTT cannot drop a stale endpoint-1 entry (the custom firmware rejects Groups commands there); it is harmless.
8. **Stock PM socket → custom PM Client in one OTA** (`"stock_client_conversion": true`, `--mode transition`). The stock converter never produces the fresh, stamped PM sample the default meter preflight needs, so this route requires `pm_preflash_load_proof: "physically_unloaded"` and a fresh `--confirm-load-unplugged` at flash time. `load_profile` accepts it only for exact stock `_TZ3000_b28wrpvx` / `TS011F`, Router → EndDevice, `require_pm: true`, `native_image` + `native_sha256`, no `preflash_build` and no FORCE. `require_increasing` proves the native image is the sealed Client build and that the stock wrapper (`54179` / `0xffffffff`) differs from it only in the OTA header's image type and file version. The stock converter has no telemetry-quarantine option: the guard records that, never toggles an option, and releases only on campaign-matched metadata evidence for the new Client; PM provisioning after the update stays mandatory. This generalizes the unmerged, DoorR-pinned 2026-11-15 route.
9. **The deployed converter must recognise the PM target build (mandatory, automatic).** For every `require_pm` campaign, `preflight`, `check`, `flash`, `transition`, `provision-pm` and `postflash` (never the `rejoin` recovery) first read the live `/config/zigbee2mqtt/external_converters/switch_custom.js` over the profile's `pm_ssh_host`/`pm_ssh_key` (`z2m_converter_path` overrides the path) and stop with exit 4, before any write, unless it applies the fixed PM scales to `postflash_build`. A private copy and its hash are kept in the workdir (`DEPLOYED_CONVERTER.js/.json`) and passed to the postflash verifier. 2026-11-18: WRSocketWindowRightR reached `cli26` while HA still ran a converter listing builds only up to `cli25`/`r22`; its metering decoded unstamped and PM provisioning could not pass. Converters built from the family rule (`1.2.5-bseed(r|cli)N`; deployed 2026-11-18 from `main` 3e63f172) accept every future build, so redeploy only when the PM scale contract changes. To deploy: download the `z2m-converter-canary-<sha>` artifact of the `test` workflow on `main`, verify `SHA256SUMS`, diff it against the live file, back up the live file as `switch_custom.js.pre-<reason>-<UTC>`, install it, restart the Zigbee2MQTT app (the whole network pauses about a minute) and confirm a fresh `bseed_pm_sample_time_ms` from a PM socket.
10. **Automatic relay OFF instead of "nothing plugged in"** (`"auto_relay_off": true`, custom PM firmware, meter route, `expect_relay: "OFF"`). `flash`/`transition` record the relay's pre-flash state once (`RELAY_AUTO_OFF.json`), switch it OFF and verify OFF by a fresh read, then run a fresh OTA check so the runner's meter preflight proves the outlet is unpowered (fresh stamped power ≤ `max_reported_watts`) before the snapshot and the flash. After a role change the relay is re-asserted OFF once the device has rejoined; it is switched back ON only after `postflash_candidate`. A failed or unverified update leaves it OFF. The firmware already boots with the relay OFF when no relay state is saved (`relay_init(..., 0)` before the startup policy); 2026-11-18 HA history showed WRSocketWindowRightR booting OFF and switching ON 11 minutes later with no HA service call (most likely its local button). Stock PM sources (`physically_unloaded` route) and non-PM sockets have no meter proof: for them the fresh verified-OFF record (`verified_off_at`, at most 15 minutes old, same IEEE) replaces `--confirm-load-unplugged`; the campaign passes it as `--relay-off-record`, the runner accepts only this campaign's record and still reads the relay OFF itself before the flash. Auto-OFF runs after the non-PM recovery gate's shape check and before its load check. Relay reads take the last answer in a 3 s settle window after the GET; switching retries up to three times and never accepts an unverified state. A human `--confirm-load-unplugged` remains valid.

## KitchenSocketLeft 2026-09-20 evidence (not accepted)

Stock-facing PM Client `cli6` with 100-byte maximum aborted at 0%. A 50-byte run stalled at offset 41150 and returned device-side `ABORT`. A 32-byte run resumed from the partial image, passed that offset and reported 100% with an OTA `status: ok` at 15:32:47 Europe/Prague. The **postflash active-endpoints interview failed at 15:34:57**, and an OnOff read timed out at 15:36:08. Zigbee2MQTT retained stale stock Router metadata with `interview_completed: false`. **Historical at this stage:** the subsequent scoped join succeeded, the custom Client build booted, a live ZDO node descriptor reported `EndDevice`, and a targeted interview updated Zigbee2MQTT cached `Router` to `EndDevice`. Full relay/meter/binding/stability hardware acceptance remains open.

Do not automatically power-cycle, factory reset, force-remove or send another OTA while the device's actual boot and network state is unknown. Permit-join is allowed only by a bounded role-transition recovery step (network-wide by default, with foreign-join abort), with the joining window closed and logged afterwards. First capture passive Zigbee2MQTT events and verify whether the same IEEE ever reannounces/rejoins. Any physical recovery must be based on the attached appliance and board-specific recovery route, not an assumption that the relay will stay ON.

## Diagnosing future failures

Inspect *device-side* `Upgrade End` status, the coordinator's effective block-request wait, monitor deadline, actual request offsets, source block size, repeated offsets and remote send failures. A coordinator-side 10-minute timeout cannot extend a stock firmware client's own ~20-second repeated-block abort. A smaller block size can help a transfer but cannot prove payload compatibility or boot success. Preserve debug logs, rollback temporary log verbosity, and document hypotheses separately from observed facts.

At the start of each future session read the latest `main`, this skill, the device-specific investigation, private `ACTIVE_LOCK.json` and the most recent postflash evidence. Commit reusable tools, tests and nonprivate diagnostics; keep private IPs, credentials, firmware binaries and local backups out of git.

## Standard post-update state refresh

Zigbee2MQTT republishes its cached values with every message, so after a wired flash or OTA it can show pre-update relay, power and energy numbers for hours: an idle socket has no reportable change. Table Left after its wired r22 restore (2026-11-13) still showed 2 W with no load, from a 2026-11-06 sample. `bseed_z2m_postflash_verify.py` (and therefore `--mode postflash`) now runs `helper_scripts/bseed_z2m_state_refresh.py` by default after its identity checks. It:

- reads the relay key and `relay_physical_mode`, plus power/current/voltage/energy with `--require-pm`, straight from the device and records cached → fresh per field. Power is fresh only when the converter's `bseed_pm_sample_time_ms` stamp advances past the pre-request baseline;
- with `--converter <copy of the deployed switch_custom.js>` (profile `deployed_converter`), fails if the deployed converter does not list the installed build: an unknown build gets generic scaling and is never stamped;
- with `--ota-version-check` (profile `ota_version_check`), asks Zigbee2MQTT for a transaction-matched OTA *version check* so its update panel shows the installed file version. It never sends `ota_update/update`.

Zigbee2MQTT republishes its whole cached state with every message, so a field being present proves nothing: only the power reading has a freshness proof (the converter's sample stamp advancing past the pre-request baseline, with a minute of clock-skew tolerance); every other field is recorded with `freshnessProof: none`. A missing field or a missing power stamp makes the refresh result `incomplete` (the standalone tool exits 2, and the postflash verifier then reports `unconfirmed`). After a wired flash run the same tool directly. `--skip-state-refresh` exists only for diagnosis. Fresh values are not physical acceptance.

## Mandatory metering gate for BSEED PM sockets

A PM Client rejoin and successful interview do **not** establish working metering. For the private PM socket profile set `require_pm=true` and run `--mode postflash` with the strict PM gate. Verify endpoint-1 `activePower` min<=10 s/max<=60 s/change<=5 W, actual endpoint-1 coordinator binding, the target's read multiplier/divisor values, plausible fresh standard `power/current/voltage/energy` and a genuine device-originated unsolicited report. The `postflash_candidate` result is still not full hardware acceptance; use the independent loaded-to-zero test described in `docs/bseed_pm_e2e_acceptance.md`.

If standard readings are obviously unscaled or reporting configuration fails, preserve the exact response and mark the target `unconfirmed`. A live ZDO reply does not imply ZCL meter commands work. Do not repeatedly invoke `device/configure` on an intermittently reachable socket, change relay state, manually edit Zigbee2MQTT's live database, or silently copy another socket's scale attributes. Restore reliable communication and verify the target's own cluster response before attempting one bounded targeted PM configuration.

## PM Client deployment automation (implemented after cli6 KitchenLeft canary)

Read `docs/bseed_pm_client_deployment.md` before a PM socket rollout. `helper_scripts/bseed_pm_provision.py` audits a single pinned custom PM device without changing its state by default; the `--apply --confirm-ieee EXACT` mode configures missing endpoint-1 metering reports one at a time, records private before/after evidence, and fails closed on errors. It checks live ZDO role, pinned model/build, bridge availability, device-specific cached scale constants, and coordinator bindings. Target-only `device/configure` for missing scale/binds requires the separate `--allow-configure` flag; repeated or unlimited configure retries are forbidden. Its result is only a PM configuration *candidate*, never proof of accurate physical metering, relay safety or stable parent connectivity.

The campaign offers `--mode provision-pm --confirm-ieee EXACT` for independently resumable PM setup on already-flashed devices; an authorized cross-role `transition`/`rejoin` now runs provisioning after metadata refresh and before the postflash checker. Populate PM SSH host/key, bounds and optional known-idle flag in the PRIVATE profile. `--expect-idle` fails if either power or current remains nonzero; do not clamp unverified noise or reset cumulative energy. Use the independent controlled-load-to-zero fixture and HA state checks in `docs/bseed_pm_e2e_acceptance.md` before promoting any image to another socket.

KitchenSocketLeft live 2026-09-20: all four endpoint-1 report rules were installed successfully with target-only reporting/configure; `activePower` was independently read back at 10/60/5. The strict no-load check **still failed** and a relay endpoint-2 read timed out after a reconnect. Its campaign lock remains `ota_transfer_ok_postflash_unverified`; do NOT infer that flashing and broad deployment are approved. Preserve private canary evidence and require independently fresh raw report, true loaded-to-zero transition and stable networking before another PM candidate.

KitchenSocketLeft later read-only observation (2026-09-20): three fresh non-retained zero/zero power/current MQTT samples were seen over 85 s, then an 85 s `--require-pm` verifier returned `postflash_candidate` with a fresh live ZDO descriptor. Distinguish this *candidate* gate from physical load-to-zero and long-term parent/relay acceptance. An idle socket reports only on change, so `--expect-idle` provisioning and the PM role audit read the meter twice, 10 s apart (`active_idle_reads`), instead of waiting out a 300 s reporting window: only replies published after each read count, voltage must be 180-260 V and match the raw cache, power and current must be 0, and a failed read fails the gate. No test load is needed; never accept cached or retained values as fresh.

## Router/Client PM verification and settings persistence

Before authorizing a PM Router or mains Client release, consult `docs/bseed_pm_role_verification.md` and run `--mode audit-pm` with an exact per-device, private campaign profile. Audit and compare the original settings snapshot after each intended image update, role transition, rejoin, and controlled test-power recovery; no prechange snapshot means persistence is **not verified**. This audit does not reconfigure devices or command their relays.

Router `v8u4` has legacy cached voltage/energy scale conventions and 3600-second reporting intervals; **never run the Client-only provisioner on a Router** or copy Client calibration/scales to it. Existing Router `audit-pm` failures require diagnosis and a validated Router-specific fix, not a Client profile or bypass of `require_pm`. Preserve Router child-parenting, route/rejoin functionality and appliance settings. A firmware or metadata match never supersedes fixture-controlled load-to-zero and sustained network gates.

## Serial multi-device PM verification (Client and Router)

For verification of a documented set of PM sockets, use `docs/bseed_pm_fleet_verification.md` and `helper_scripts/bseed_pm_fleet_audit.py` with a PRIVATE roster outside git. The runner audits targets serially and fails the aggregate result if even one device lacks fresh telemetry, a matching settings baseline, correct role/build or bounded reporting. It has no mutation mode. Preserve historical evidence, never substitute a passing Client check for Router acceptance, and never treat an all-candidate read-only result as approval for broad OTA rollout.

For PM Routers, a live scale/energy read on the verified Router canary returned `UNSUPPORTED_ATTRIBUTE`, including separate attempts for `seMetering.multiplier` and `currentSummDelivered`. Treat the legacy Router firmware's supported ZCL read contract as unresolved. Do not enable Client provisioning on a Router, edit its persisted divisors or repeatedly probe the production Router. A verified fixture load cycle and device-originated raw report/scale corroboration remain separate hardware gates.

## Shared PM core regression gate (Router and mains Client)

Before changing or distributing PM firmware, read `docs/bseed_pm_variant_matrix.md` and run `make bseed/pm-matrix` on the public GitHub Actions Linux runner. This runs common PM/ZCL/scaling/NVM tests, role-specific suites and builds both role images at one source SHA with separate OTA identities. The published Router v8u4 predates the Telink PM attribute registration fix; do not rebuild or relabel it as an updated release. Use only a separately versioned, verified Router candidate and a target-only canary before any promotion. Never apply Client-only reporting or cached scales to a Router automatically.

## Failed PM Router OTA: mandatory offline diagnostics (2026-09-20)

KitchenSocketRight v8u4 -> v8u5-rc1 OTA ended in device `ABORT` at 1.86%; its
PRIVATE campaign lock is `update_error`. Read
`docs/bseed_pm_router_v8u5_ota_abort_20260920.md` and
`docs/bseed_ota_abort_forensics.md` first. Use
`helper_scripts/bseed_ota_abort_forensics.py` offline with the original
single-transaction JSONL and actual installed Telink SDK constants. The
50-byte server ceiling is not the device's actual requested block size;
this SDK requests at most 48 bytes. An info-level progress stall cannot prove
a failed image offset, radio defect, firmware write failure or root cause.

The Client post-abort OTA timer recovery is now shared with PM Router source
in **a separately versioned rc2 candidate**, but only affects behavior *after*
an abort and cannot repair v8u4's ongoing download. Do not claim rc2 resolves
the initial ABORT. No follow-up flash, unlock, retry, relay change or restart
is authorized solely by a clean offline build; require independent raw
block-level/APS evidence, a new device/network eligibility decision and
exact single-target authorization. Keep rc1's validated hash immutable.

## Same-role retention and interview-freshness hardening (2026-09-21)

For a same-role OTA, the target-only post-OTA interview now verifies the original
campaign's target name/IEEE, OTA image SHA-256, transaction token, terminal
`status: ok` and reported response ID. A valid interview must produce both a
`successful` target interview event and a fresh, non-retained bridge/device
inventory observation after its request. Old retained inventory and a matching
old cached build do not suffice. `postflash_manufacturer` and
`postflash_model` in a PRIVATE profile may differ from the stock preflash
identity, but must match the actual postflash Zigbee identity exactly. No
second OTA or repeated interview is implicit on failure.

The same-role flash runner records a fresh preflash relay/energy snapshot
inside its private transaction lock. The postflash checker compares the
**designated** relay property (`state_relay` for BSEED PM Router) and physical
relay policy, and requires cumulative PM energy not to regress unexpectedly.
Missing baseline data, changed relay policy, a different relay state or an
energy reset leave the campaign `unconfirmed` pending independent evaluation.
A passing check still does not prove physical relay safety, meter calibration,
retained bindings or stable sleepy-child parenting. Historical campaign locks
predating baseline capture do not qualify for this new retention gate.

## Non-PM mains Client parent-loss/OTA eligibility gate (2026-09-21)

For `TS011F-BS` mains EndDevice canaries, read `docs/bseed_nonpm_cli5_keepalive_canary.md` before running an OTA. A retained Zigbee2MQTT `online` flag, one fresh relay state or a recent `last_seen` value is **not** a sustained-response gate. Use the exact private non-PM profile (`non_pm=true`, `require_pm=false`, `preflash_build` and `preflash_relay_physical_mode` pinned). Run `--mode link-gate`, then only after a PASS run read-only `--mode check`; a newly completed link gate **after** the successful check is required for an explicitly authorized same-role flash. Every failed/aborted probe invalidates previous pass evidence; a new/failed OTA check archives and invalidates the old check. Never use a different workdir to evade those gates.

If link probing fails, stop before OTA and inspect passive parent/neighbor evidence, live target errors and physical LED/circuit safely. If three link probes pass but OTA eligibility fails, distinguish a firmware OTA-query-service issue from general link loss; do not conclude that keepalive or any parent is the root cause. No automatic OTA retry, relay command, factory reset, power-cycle, re-pair, coordinator restart or global permit-join. Preserve the unchanged candidate image SHA, private canary evidence and independent physical safety review.

After independently verifying the private server/index and image hash, prefer `python helper_scripts/bseed_ota_campaign.py --profile PRIVATE.json --mode qualify` for a single serial **read-only** link → OTA-check → link qualification. It never submits a flash request and aborts on the first failed stage. Follow the documented exact-device physical/load and rollback review separately; a green qualification expires and cannot be converted into unattended OTA authorization.

BedroomSocketCabinetRight later on 2026-09-21: the separate first link gate, targeted OTA check (`update_available: true` for exact private `cli5-rc1`) and **new** second link gate all passed without flash. The earlier failed OTA request and relay GETs remain real intermittent-failure evidence; this temporary recovery does not prove the parent/root cause or `cli5-rc1` on hardware. The private candidate server was stopped and readiness timestamps expire; review the latest canary doc and private evidence before any new live operation. No same-role OTA transfer has been performed on this socket.

## Non-PM `cli5-rc1` preflash code review (2026-09-21)

Read `docs/bseed_nonpm_cli5_preflash_review_20260921.md` before resuming BedroomSocketCabinetRight. The same-role non-PM OTA runner and index `prepare` now reject a wrong embedded Telink startup flag, image version/length, type-0 sub-element length and native CRC, even if the configured SHA-256 matches. This is **packaging validation, not proof of safe boot**. The saved golden non-PM Router has a different OTA type and is NOT a validated over-the-air rollback if a Client does not boot/rejoin. A clip reportedly available for a distinct dead PM board is not proof of a working TLSR8258 SWire recovery path on this non-PM socket. Keep flashing blocked until its physical load and exact-board isolation/programmer/readback/recovery path are independently established; do not use `qualify` alone as authorization. Do not perform a reset or power cycle during code review.

### Non-PM hardware recovery gate is now executable

**Standing rule 2026-12-16 (owner: "Relax the gates").** A same-role non-PM OTA
(Router→Router or Client→Client) needs no per-device grant and no SWire
readback when the served image is exactly a sealed `bseed_identity.json` entry
on the `o1jzcxou` line for that role and target build. The owner accepts the
socket's loss. It still needs the load gate, no PM, no FORCE and 32/48-byte
blocks. Since 2026-12-27 (owner: "remove the rule") it may run in parallel under
the usual coordinator-slot rules. Role changes keep the readback route below.

For non-PM Client flashing, read `docs/bseed_nonpm_cli5_hardening_20260921.md` and `docs/bseed_nonpm_recovery_evidence.example.json`. The general recovery route requires an external, exact-IEEE record, two matching independently captured complete flash readbacks, the expected Telink boot/config/build markers, 32-byte transfer limit and current explicit `--confirm-load-unplugged`. The narrowly pinned Bedroom candidate route below is an alternative to the readbacks; it keeps the other gates. Offline package checks and read-only `qualify` are allowed without hardware evidence. Never copy a PM board's dump or accept a generic clip as evidence for this non-PM board. Never run flash mode to test the gate against a live device; test it with mocked subprocesses instead.

### 2026-09-21 supersession: reasonable non-invasive non-PM canary

The earlier **mandatory disassembly/full-flash-readback** gate has a deliberately narrow exact-device alternative for `BedroomSocketCabinetRight` (IEEE `0xa4c13824a7005afb`). Historical `cli4`→`cli5-rc1/rc2` exceptions remain pinned to their original hashes. For the consolidated PR #56 canary, the no-disassembly path also covers exact `cli4`→`1.1.3-bseedc7` and FORCE `1.1.3-bseedc7`↔`1.1.3-bseedr10`, but only with the sealed native destination SHA, 32-byte OTA payloads, non-PM `o1jzcxou / TS011F-BS`, `state_relay`, `follow_state`, fresh `qualify`, separate exact-IEEE confirmation and explicit physical appliance-unplugged confirmation. The FORCE runner must independently prove the private wrapper payload is byte-identical to the sealed native image. Stronger SWire/readback evidence remains an alternative. Never apply this exception to another IEEE, board, build pair, PM socket, or fleet release. For this exact Bedroom FORCE role canary, profile loading also enforces 32-byte blocks, at least 1200 ms response pacing, at least 1,800,000 ms per-request timeout and at least 14,400 s overall monitoring. This was tightened after the 2026-09-29 c7→r10 run reached 49.74% and then hit the former 180,000 ms quiet-request timeout while c7 remained healthy. TLSR8258 alternating OTA slots are not proof of automatic rollback after a crash or parent loss.

### Bedroom same-role Client continuation (2026-10-04)

The owner explicitly authorized exact `BedroomSocketCabinetRight`
(`0xa4c13824a7005afb`) `1.1.3-bseedc7` → `1.1.3-bseedc9` without disassembly,
with recovery if boot fails not guaranteed. The native destination SHA-256 is
`e52701b83ea7528ed0e9b26cb9e4da0679d125c259c8141e62207c6460738fff`.
This same-role pair is now included in the exact-device recovery gate; preserve
32-byte blocks, physical-load confirmation, sealed identity, monotonic version,
fresh qualification and campaign/network ownership checks.

The owner's broader standing authorization applies to all four TS011F variants:
PM/non-PM, Router/Client. Once functioning firmware has been demonstrated for
the relevant board/role, continue authorized newer sealed updates without a
repeated risk/permission question merely because the version or selected socket
changes. Preserve this instruction across sessions and apply it to the current
owner-requested rollout. Maintain exact candidate pins through reviewed tooling
when another version is selected; a pin update is not grounds to ask again.
Do not repeat an already supplied physical-load confirmation while it still
applies. Continue exact board/role/hash/version checks, live qualification,
appropriate role-transition/rejoin handling, network-wide exclusion and failed-
campaign reconciliation. Do not invent physical-load, recovery or acceptance
evidence. Prior firmware functioning supports this authorization; it does not
prove the new bytes' boot, retention, metering or stability, and the runner must
still keep hardware acceptance separate from transport completion.

See `docs/bseed_bedroom_c9_canary_20261004.md` for the timing correction and
deployment boundaries. No firmware bytes or sealed identities change here.

## Paced server profile for sleepy EndDevice clients (2026-09-24 live evidence)

BedroomSocketCabinetRight (`_TZ3000_o1jzcxou`, sleepy EndDevice, NWK 24188) stalled twice on unpaced transfers: 32-byte blocks died at offset 24112 (~15%) and 48-byte blocks died at offset 47088 (~30%). Block size was not the variable. Log forensics showed perfect uplink (LQI 120-141, every request arriving) with a lost downlink `imageBlockResponse`: the Telink client waits ~5 s, retries once, then aborts quietly with no `upgradeEnd`, staying alive and publishing telemetry. Only a fresh notify cycle restarts it. Contributing server-side cause: full-speed responses (~6-10/s) colliding with Tuya `defaultRsp` traffic drove coordinator `MAC_BAD_STATE` (0x19) transmit refusals inside both stall windows.

A per-request paced profile (`image_block_response_delay: 1200`, `default_maximum_data_size: 48`, `image_block_request_timeout: 300000`) resumed from the partial image at offset 47136 and reached 90.4% (offset 143376) with zero `MAC_BAD_STATE`, surviving 30 s retry storms. A third quiet abort there (same signature: answered response, no further requests) coincided with a server-side `image_block_request_timeout` of only 300000 ms firing at 22:51:35; the device was alive and querying again by 22:52:11. A relaunch with identical pacing and `image_block_request_timeout: 1800000` resumed at 143376 and completed 100% at 23:04:43 with `upgradeEnd`, device announce at 23:04:53 (`285356047` → `285356048`), and a successful re-interview at 23:05:19. Lesson: size the request timeout for the paced transfer duration plus retry-storm margin (60000..3600000 ms supported); a longer timeout does not rescue an aborted client, it only avoids funeraling a slow-but-alive one — the resume always comes from relaunch, and the device keeps its partial image across sessions. Postflash follow-up 2026-09-25 resolved the stale build string as packaging, not boot failure: the device's own spontaneous queries report `fileVersion=285356048` (new code live), while `swBuildId` still reads `1.1.2-bseedcli4` (compile-time `VERSION_STR`, proven not NVM-backed in `basic_cluster.c`). The served image now carries `1.1.2-bseedcli5-rc1` at the same size and `FILEVER` — so two different binaries share OTA identity `285356048`. Treat any rebuild-under-same-identity as a hygiene violation: keep `rc1`'s validated hash immutable, and require `FILEVER`, `VERSION_STR` and build date to move together in every future candidate. Enforced mechanically by `helper_scripts/bseed_ota_identity.py` (`gate`, `suggest-next`, `emit-make-vars`, `check-index`) against `zigbee2mqtt/ota/bseed_identity.json`, wired as `make bseed/identity-gate` and at the end of all three `make_scripts/build_bseed_*.sh` flows: take release versions from `emit-make-vars` output, never by hand, and no image ships without a gate pass. This is byte-level enforcement; it complements the profile-level `bseed_socket_version_policy` map (campaign claims), it does not replace it. Both enforce the same board-wide rule: file versions rise across both roles of a board, and stock `0xFFFFFFFF` wrappers are transport identities, never release numbers. Transition wrappers (`from-router.ota`) stay unregistered by design. A normal same-role re-flash no-ops on version comparison (`...048` == `...048`) and must not bypass the monotonic release policy. The sole FORCE exception is the private, exact-device cross-role acceptance path in `docs/bseed_force_test_transition.md`: an already-sealed native Router/Client payload may be wrapped at outer `0xFFFFFFFF` with the source role query type, with `force_test_transition=true`, exact native SHA-256 and every byte after the OTA header unchanged. FORCE wrappers are never release identities, never registered/published fleet artifacts and never authorize an automatic retry. Z2M exposes pacing only per MQTT update request, not per device in configuration.yaml; a global `ota.image_block_response_delay` would slow the whole fleet, so keep pacing in the campaign profile, never in global config. `helper_scripts/bseed_targeted_z2m_ota.py --response-delay-ms` and profile key `response_delay_ms` (passed through by `bseed_ota_campaign.py`) implement it; both are covered by offline tests. This run used 48-byte blocks, deviating from the then 32-byte non-invasive-canary prescription; pacing, not block size, was the evidenced fix. **Owner decision 2026-11-17** (`helper_scripts/bseed_ota_block_policy.py`, `docs/bseed_ota_transfer_speed_20261117.md`): 48-byte blocks are allowed whenever `response_delay_ms` is at least 1200, and are the canary default. Zigbee2MQTT never sends more than the device requests: custom firmware requests exactly 48, and stock b28wrpvx firmware requested 64 and took 823 consecutive 50-byte blocks before an unpaced single-offset stall. Every recorded ~48–50-byte failure predates response pacing; a stalled transfer resumes from its partial image, at 32 bytes if needed. Exact historical authorizations (Bedroom, Balcony, Entrance) stay pinned at 32.

### Terminal abandonment of a failed campaign

If a failed campaign's exact source build/role/IEEE is freshly proven unchanged but
the old candidate itself cannot complete a fresh OTA availability check (for example
the target's OTA cluster no longer answers), do **not** keep unrelated fleet work
blocked indefinitely and do not fabricate reconciliation success. Use canonical
`bseed_ota_campaign.py --mode abandon-source` with the exact IEEE and exact failed
candidate SHA-256. The helper first performs source-only reconciliation with a quiet
window and no active OTA, then records `source_unchanged_abandoned`, restores PM
telemetry only for that proven source when applicable, and releases the network-wide
lease. It leaves `hardware_acceptance=false`, `candidate_retry_authorized=false`
and keeps the old workdir terminal; `new_campaign_allowed` must continue to reject
that workdir. Any later attempt for that candidate requires a **new campaign and fresh
preflight**. Abandonment is never transport success, postflash acceptance, or
permission to reuse stale OTA-check evidence.

### Resume/retry supervisor is mandatory for recoverable long-running OTA

**For same-role updates (one socket, or each socket of a two-/three-slot pair) use `helper_scripts/bseed_ota_autopilot.py run --profile P --confirm-ieee 0xEXACT`** ([docs](../../docs/bseed_ota_autopilot.md)). It reconciles, retries dropped preflights, resumes interrupted transfers while progress keeps rising, re-runs an unconfirmed post-flash check and records why every attempt ended. **Owner rule (2026-12-14): auto-accept same-role PM OTAs** — a verified build/role plus one fresh in-range report (~240 V, idle 0 W is fine) is acceptance; pass `--site` and `--release-authority "<owner's standing words>"` so the autopilot retires the lease itself. Do not rebuild a new workdir by hand for each retry. Use `helper_scripts/bseed_ota_resume_supervisor.py`, documented in `docs/bseed_ota_resume_supervisor.md`, for cross-role retry/resume and for progress-gated same-role retry. Do not hand-launch a long OTA child with `stdout=PIPE` or capture stdout/stderr without a continuously draining reader. The supervisor reconciles eligible failed/orphaned campaigns. If the latest canonical `reconcile-source` failure is specifically `Fresh target GET response missing`, it may run `bseed_source_rejoin_recovery.py`. Cross-role mode retains the generic `none/scoped/coordinator/all/auto` policy. Same-role `resume-same-role` is stricter: it always uses `auto` with **Join All disabled**, so recovery is scoped `join_via` first and coordinator-only second. Every opened window is closed unconditionally, and recovery succeeds only when a fresh read reports the exact target IEEE; unrelated joins never count. Identity/hash/lock/candidate failures never trigger permit-join.

For same-role failure, the supervisor parses only JSONL files that contain an actual `ota_request_sent` event; read-only OTA checks do not count as attempts. It records each real attempt's maximum reported `update.progress`. The first failed attempt is compared to 0%. A new automatic retry is permitted only when the just-failed attempt's maximum progress is **strictly greater** than the previous attempt. Equal, lower or absent progress stops with `progress_not_improved`. This prevents an unattended loop that repeatedly dies at the same offset while still allowing protocol-level retained-image resume such as 16% → 46% → completion.

Cross-role resume keeps strict reconciliation: exact source role/build, no active OTA, and exact candidate availability. Same-role resume uses a faster 15-second source-only reconciliation (exact source identity, fresh target GET, no active OTA) and deliberately defers candidate availability to the subsequent fresh `check`. For PM, quarantine is restored only for the separately proven unchanged **preflash** firmware while the original shared network OTA lock remains held. A new **device-originated ZCL activePower** sample is required for preflight; cached MQTT zero is never an idle proof. The exact candidate check then finalizes reconciliation and releases old ownership before a newly locked single flash. `OTA_SUPERVISOR.json` persists progress history and the current retry gate. The supervisor never auto-kills or relaunches merely because observer output is stale: Zigbee2MQTT OTA transport can continue independently of the local observer, so stale JSONL/stdout is not proof of transport failure. Successful transport followed by an interview/postflash failure is not eligible for firmware retry. For non-PM, the load-unplugged confirmation remains mandatory; the supervisor does not weaken recovery or identity gates.

Firmware-side follow-ups for a later release train (none of these repair an in-flight transfer): send an honest nonzero `minimumBlockPeriod` in block requests so every server paces automatically; extend the block-response wait/retry budget and always emit `upgradeEnd(ABORT)` instead of wedging silently; keep polling aggressively during OTA so parent indirect frames never expire. Paced server OTA is the delivery vehicle for that fixed image; after the fleet carries it, pacing becomes a fallback. Do not flip mains sockets to Router role casually to dodge parenting: that is a topology decision with routing-load and rejoin consequences, use the existing role-transition machinery if it is ever proposed.


## PM telemetry quarantine left behind by a campaign that a wired install replaced (2026-11-13)

A PM campaign sets `bseed_pm_telemetry_quarantine` before the OTA, and Zigbee2MQTT then discards the socket's power, current, voltage and energy until the campaign releases it. Every release route expects the campaign's own build to be installed. When the OTA never started and a **verified SWire install** replaced it (Table Left: r21 did not start, r22 written by wire), none applies and the quarantine hides every reading indefinitely: the socket showed a 2 W sample from before the OTA with no load.

Use the supported route, never a hand-set option:

```text
python helper_scripts/bseed_z2m_metadata_refresh.py ...            # one fresh interview of the target -> evidence JSON
python helper_scripts/bseed_pm_telemetry_guard.py release-superseded \
  --workdir <campaign workdir> --device NAME --ieee 0x... --confirm-ieee 0x... \
  --mqtt-config <private yaml> --broker HOST --evidence <that evidence> \
  --wired-install-session <SWire session.json> --superseding-build BUILD --superseding-image-sha256 <SHA-256 of the written image> --role Router --reason "<why>"
```

It releases only when all of these hold, and stops before any change otherwise:

- the guard is an `enabled` guard for this IEEE, and the campaign lock is an unresolved update (`ota_transfer_ok_postflash_unverified`, `update_timeout_or_unconfirmed`, or `ota_transfer_complete_recovery_deferred`, the owner-cancelled campaign that keeps the quarantine), not an accepted or abandoned phase;
- the installed build differs from the campaign build (otherwise the normal release applies);
- the identity evidence is one successful, transaction-matched target interview with fresh inventory and a live role, newer than the guard, newer than the wired install, not dated in the future and at most one hour old (re-checked right before the change), showing exactly the superseding IEEE, build and role;
- the SWire session was recorded for this IEEE (`targetId` must contain the full IEEE as its own token), is at a finished phase, and its last completed write is the image whose SHA-256 you state with `--superseding-image-sha256`;
- a written reason of at least 30 characters, and the exact IEEE (`0x` plus 16 lowercase hex digits) twice.

**Owner-deferred campaign whose own build runs** (`ota_transfer_complete_recovery_deferred`, installed build = campaign build): the normal route needs an unverified-transfer lock and `release-superseded` needs a different build, so use `bseed_pm_telemetry_guard.py release-deferred-installed --workdir W --device NAME --ieee 0x.. --confirm-ieee 0x.. --mqtt-config C --broker B --evidence <fresh bseed_z2m_metadata_refresh.py output> --reason "<why>"`. It needs the enabled guard, that campaign's deferred lock, a fresh interview showing the campaign build and live role, and a reason. It disables only the quarantine; the deferred lock stays.

It disables only this device's quarantine, checks the live identity once more first, archives the guard as `PM_TELEMETRY_RELEASED_SUPERSEDED_<token>.json` (refusing to overwrite an existing record, and before the live change) with the evidence, session, image hash and reason, and leaves the campaign and network locks untouched: retiring those stays a separate owner decision through the mutation broker. It does not imply hardware acceptance; run the post-update state refresh afterwards.
