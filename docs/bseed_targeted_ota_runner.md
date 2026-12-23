# Targeted BSEED OTA runner

`helper_scripts/bseed_targeted_z2m_ota.py` runs **one explicitly identified Zigbee2MQTT device**. It is an experimental maintenance tool, not an automatic fleet rollout. It does not commit OTA images, passwords, Zigbee backups, per-household settings, or runtime logs.

Requires Python 3, `paho-mqtt`, PyYAML, local access to an independently verified firmware file and to a local HTTP image server reachable by Zigbee2MQTT. Use an MQTT configuration file outside this repo and a private scratch `--workdir` for the OTA lock, index-check record and timestamped JSONL logs.

## Process

The runner starts one hidden lease watcher after a transaction-matched completed OTA. After five minutes it retires the shared lease if verification is still pending, the coordinator is online, joining is closed, and no transfer or verification is active. It records the target's live role or its observed offline availability. The watcher stores its log and retirement receipt in the private campaign directory. An archived hold continues to block another OTA to the same IEEE until its own acceptance or reconciliation. A timed-out transfer or an unknown network retains its lease.

1. Save the Zigbee2MQTT configuration, database and coordinator backup privately. Verify the physical relay/load and recovery procedure. Ensure another OTA campaign is not in progress, including outside the local scratch lock.
2. For direct stock conversion, independently check the exact board, stock OTA manufacturer/image type and payload compatibility. Do not assume one successful custom Client on another socket proves stock compatibility.
3. Prepare a **private, one-entry OTA JSON index** matching the stock device's manufacturer, image type and wrapper image, with the correct `fileSize`, `sha512`, URL and version. Serve it alongside the image; do not modify `index_bseed.json` or use a general fleet index for a Client experiment.
4. Run `--mode preflight`, then `--mode check` with `--index-url` pointing at that one-entry JSON index. The read-only check must return `update_available: true` and the exact expected image URL.
5. Only after inspecting the check response, run `--mode flash` with the **same** device, image and SHA-256. The check record expires after 30 minutes. The program refuses identity/role mismatch, unexpected relay state, elevated/missing reported power, offline bridge, open permit-join, bad image/hash, or a conflicting local OTA lock.
6. Keep the image HTTP server and monitoring alive. A success response is only the OTA service result; separately verify the installed firmware build, successful re-interview, Client role, preserved IEEE, endpoint-2 relay, physical power-on behavior, endpoint-1 PM measurements, bindings, zero-load reporting and mesh/parent health. A failed or incomplete OTA must **not** be blindly retried. For a same-role recoverable failure, use `bseed_ota_resume_supervisor.py resume-same-role`: it reconciles the exact source, permits only scoped/coordinator recovery with Join All disabled, refreshes preflight/check, and automatically submits another flash only while each failed real OTA attempt reaches a strictly higher maximum `update.progress` than the previous attempt. The first failure is compared with 0%; equal/lower/missing progress stops automatic retry.

## Arguments and limitations

Run `python helper_scripts/bseed_targeted_z2m_ota.py --help` for options. All device identifiers, expected preflash identity, firmware path, SHA-256, URL, MQTT config path, broker and private workdir are supplied via CLI; no household-specific values are built into the repository script. `--native-image` compares the OTA content from offset 56 to independently verify a stock-facing wrapper contains the intended custom payload.

The runner uses an exact IEEE/friendly-name pairing and a fresh, non-retained relay `/get` response; it never commands a relay change. It accepts a **matching OTA transaction with empty `data`** as a legitimate failure response, and ignores foreign transactions/targets. If an OTA was interrupted, check live device state and the Zigbee2MQTT logs before reconciling a stale lock. The primitive local lock cannot detect operations started by other software. Do not initiate ad hoc simultaneous primitive campaigns; use the dedicated coordinator-gated parallel workflow in [the autopilot guide](bseed_ota_autopilot.md) for multiple same-role devices. A 0 W reading alone does not identify the physically connected appliance or guarantee safe power interruption.

**Per-block timeout policy (PM and non-PM):** Do not impose 180,000 ms
fleet-wide. Bedroom's historically successful retry retained 1,800,000 ms
after a five-minute failure; Hifi's unproven 180,000 ms experiment has been
reverted pending block-level evidence. See
[the evidence-based timing policy](bseed_ota_timeout_evidence_policy_20261010.md)
and the read-only activity report helper. A percentage plateau is not proof
of zero OTA imageBlockRequest traffic or an authorization to retry.

**Conservative OTA transfer size:** The runner explicitly sets `default_maximum_data_size` **per flash request**, defaulting to **50 bytes** instead of inheriting a potentially higher Zigbee2MQTT global value (the KitchenLeft bridge was configured for 100 bytes). Override with `--max-block-bytes N` only for a justified diagnostic within Zigbee2MQTT's 10–100-byte limits. The 50-byte default is a risk reduction based on Zigbee2MQTT's documented device compatibility; it is **not evidence that block size caused KitchenSocketLeft's ABORT**. No OTA settings are modified globally by the runner.

## PM preflash without live power metering (physically unloaded only)

For the custom PM TS011F-BS-PM board, **live activePower is not universally
required before OTA** when the operator has independently verified that **no
appliance is plugged into the socket**. In its private single-target campaign
profile, set `"pm_preflash_load_proof": "physically_unloaded"` while retaining
`"require_pm": true`. The default remains `"meter"`, requiring a new
device-originated ZCL activePower sample. The physical route never invents a
0-W measurement; read-only preflight/check records the pending attestation,
and the flash itself requires `--confirm-load-unplugged` with exact IEEE.

The physical route does **not** disable the PM Zigbee2MQTT converter's
pre-OTA telemetry-quarantine lifecycle; if the converter is not installed,
that remains an independent firmware/HA consistency gate. Metering, ZCL
reporting, calibration, cumulative energy and controlled load-to-zero
still require **postflash** verification. The physical confirmation is NOT
automatically inferred from MQTT relay state, cached 0 W, Hifi's name,
or user preference not to measure. Unknown/attached load fails closed.

The policy is checked again in the primitive OTA runner and supervised retry,
and applies only to the exact custom PM board, never stock PM wrappers,
other boards or the non-PM recovery gate. This is a new software-side
alternative for the preflash load-safety proof, **not a hardware acceptance
waiver**.

## One-command same-role canary (preferred)

`helper_scripts/bseed_canary.py` wraps the gated campaign below so a canary
needs one private site file and one command per socket. It derives the whole
campaign profile from the sealed release candidate, refuses bytes that differ
from the identity registry, serves the image and single-target index on the LAN
only while it runs, and calls the campaign modes in the right order for the
board: `prepare` → `preflight` → `check` (PM) or `qualify` (non-PM), then,
only with `--flash` and the exact IEEE, `flash` (which re-interviews, provisions
PM and runs the postflash checks) and `status`. It stops at the first failing
stage and never retries; the network-wide OTA lock still applies.

For the reviewed PM incident recorder, use the finalization artifact for the sealed PR head. Its `CANDIDATE_PACKAGE.json` identifies the source commit and hashes. The canary checks both OTA digests and the sealed registry identity. The package also carries `pm-role-matrix.json` and three files under `zigbee2mqtt/`. Keep these out of the OTA index.

- `switch_custom.js` is the external converter. `converter-release.json` records its commit, checksum and capabilities. The deployed-converter check still requires the PM metering contract. An `INCIDENT_SUMMARY_UNAVAILABLE` warning means the deployed file lacks the new summary markers.
- `bseed_incident.js` is an optional external extension for [journal collection](bseed_pm_incident_recorder.md). Firmware transfer does not require the extension. Installing either component or restarting Zigbee2MQTT is a separate live-service action.

Copy `docs/bseed_canary_site.example.json` to a private path and list each
socket once (IEEE, board `pm`/`nonpm`, current role and build, expected relay
state; PM Routers need a settings baseline from `--mode audit-pm`, non-PM
sockets their relay physical mode). Download the sealed candidate package from
its finalization run, e.g. `gh run download RUN -n bseed-flash-candidates-SHA`.

```bash
# Read-only: write the private profile and run every gate short of OTA.
python helper_scripts/bseed_canary.py run --site /private/site.json \
    --device KitchenSocketLeft --artifacts /private/bseed-flash-candidates-SHA
# After reviewing that output and the physical load: the same command, flashing.
python helper_scripts/bseed_canary.py run --site /private/site.json \
    --device KitchenSocketLeft --artifacts /private/bseed-flash-candidates-SHA \
    --flash --confirm-ieee 0xEXACT_TARGET_IEEE   # non-PM also: --confirm-load-unplugged
```

Serving uses the site `publish` block when present: the image and index are
uploaded to this run's own folder in the Home Assistant `www` directory over
the SSH alias (served at `/local/...` with a hash cache-buster) and that folder
is removed when the run ends, pass or fail. Without `publish`, a temporary
local server on `serve_host:serve_port` is used instead.

`discover` is read-only and needs no artifacts. For every roster socket (or
`--device`) it prints the live Zigbee2MQTT identity (IEEE, role, installed
Basic build, interview state) read over the site's `ha_ssh_alias`, the release
candidate it would get, every earlier campaign lock found by IEEE under
`campaign_root` and `lock_search_roots`, and whether it is eligible. `plan` and
`run` use the same discovery: the installed build fills `preflash_build`, and a
roster value, role or board that disagrees with the live socket refuses.
Terminal lock phases (`postflash_accepted`, `installed_image_reconciled`,
`source_unchanged_abandoned`, `postflash_candidate`) do not block; anything else
needs a deliberate reconcile or abandon first.

The canary contacts LAN devices, so it is the one repository tool that runs on
the operator's Windows host as an authorized live-device action. Never run it,
or any repository build/test, in WSL; all repository validation stays on
GitHub-hosted runners. Cross-role conversions
still use `--mode transition` directly. A passing run prints the remaining
physical acceptance checklist; it is a software gate, not hardware acceptance.

## Profile-driven campaign (individual stages)

Read `skills/bseed-zigbee-ota/SKILL.md` first. Copy `docs/bseed_ota_profile.example.json` to a **private location outside this repository**, replace every placeholder with independently verified values and use a unique `workdir` for each campaign. Ensure `index_output` is inside the private LAN image-server root, not in git. The image file and index must be reachable by Zigbee2MQTT at their exact HTTP URLs; a profile alone does not start the HTTP server or back up a device.

```bash
python helper_scripts/bseed_ota_campaign.py --profile /private/target.json --mode prepare
python helper_scripts/bseed_ota_campaign.py --profile /private/target.json --mode preflight
python helper_scripts/bseed_ota_campaign.py --profile /private/target.json --mode check
# ONLY after explicit target authorization and a successful read-only check:
python helper_scripts/bseed_ota_campaign.py --profile /private/target.json --mode flash --confirm-ieee 0xEXACT_TARGET_IEEE
# The successful same-role flash already performs a target re-interview then postflash verification.
# If the transfer succeeded but re-interview did not confirm its build, resume WITHOUT reflashing:
python helper_scripts/bseed_ota_campaign.py --profile /private/target.json --mode reinterview --confirm-ieee 0xEXACT_TARGET_IEEE
python helper_scripts/bseed_ota_campaign.py --profile /private/target.json --mode postflash
python helper_scripts/bseed_ota_campaign.py --profile /private/target.json --mode status
```

**Mandatory same-role post-OTA re-interview:** `flash` now runs exactly one target-only Zigbee2MQTT `device/interview` **after successful OTA transfer and before any PM provisioning/audit or postflash checker**. `helper_scripts/bseed_z2m_postota_reinterview.py` checks the exact device IEEE/name/manufacturer/model, unchanged role and NWK address, interview success and freshly refreshed expected `software_build_id`. It writes an immutable private evidence JSON. If that build still disagrees, it exits nonzero and the lock remains `ota_transfer_ok_postflash_unverified`; **do not reflash automatically**. A successful OTA header/date alone is insufficient. `--mode reinterview --confirm-ieee EXACT` retries *only the interview*, never the firmware update, after independent device assessment. It is not a replacement for postflash, physical relay/load, binding or PM tests. The cross-role `transition` still uses scoped rejoin and its own metadata workflow.

`prepare` verifies image bytes, SHA-256, stock-facing OTA header/tuple, native payload identity (when supplied), the exact single matching template entry and HTTP image integrity before writing a private single-entry index. It refuses to overwrite a different existing private index. `preflight`/`check`/`flash` delegate to `bseed_targeted_z2m_ota.py` without reimplementing its safety logic. `flash` requires a second explicit exact IEEE. `postflash` independently uses a read-only, bounded MQTT observation, writes an immutable private JSON snapshot and returns nonzero if role/build/interview/live state cannot be verified. It **does not** restart, re-interview, pair, toggle or flash the device. MQTT state events and cached metadata alone cannot establish physical relay safety; independent hardware and functional checks are mandatory.

**Lease versus acceptance diagnostics:** `--mode status` prints
`NETWORK_LOCK_DIAGNOSIS`, separately identifying exclusive network ownership,
transport outcome and hardware acceptance. For `ota_transfer_ok_postflash_unverified`,
transport is **complete** but acceptance is **unverified** and the network
lock remains held. This is never an implicit hardware pass or authorization to
release ownership. The reviewed terminalization and immutable failed-acceptance
ledger design is tracked in [issue #72](https://github.com/analienx/tuya-zigbee-switch/issues/72).
A remote host/tool rejection before `RDC_SLRUNNER_START` must not be
misdiagnosed as a local runner policy error or retried through another transport.

**Lock semantics:** A successful Zigbee2MQTT OTA response now yields `ota_transfer_ok_postflash_unverified` rather than `update_ok`; this remains a blocking state until a separately verified acceptance is explicitly recorded. Legacy `update_ok` locks also block new campaigns. A separate workdir is not a way to circumvent an unresolved previous OTA: inspect other campaign locks and live Zigbee2MQTT OTA activity before beginning anything. `status` only reads the current workdir's local lock and last check.

## Automated cross-role migration and metadata reconciliation (2026-09-20)

For equal-version Router/Client acceptance testing on an already-custom BSEED socket, read `docs/bseed_force_test_transition.md`. The private profile may set `force_test_transition=true` only with an exact sealed `native_image` plus `native_sha256`; the served wrapper must advertise the source role image type at outer version `0xFFFFFFFF` while preserving every payload byte after the 56-byte header. This is a private test transport, never a release identity or fleet index entry. Normal custom OTA remains strictly monotonic.

Use `--mode transition --confirm-ieee 0xEXACT` for a *new* authorized Router/Client role change, after profile `prepare`, `preflight`, read-only `check`, private backups and the network-wide OTA gate. The PRIVATE profile sets `join_mode` (`"network-wide"`, the owner default since 2026-11-19, or `"scoped"` with a verified neighbouring Router in `join_via`) and `join_seconds` (30–180); a profile with `join_via` but no `join_mode` is refused before any flash. Never use the normal same-role `flash` action for a role transition. The cross-role command submits one OTA, records transport completion, opens a bounded permit-join window (network-wide: coordinator and every Router, closed at once on a foreign join), observes the same IEEE returning with the expected build, and closes the window. Then it conditionally refreshes Zigbee2MQTT's cached role by issuing **one targeted `device/interview`** if a fresh node descriptor disagrees with cached inventory. It finishes with independent read-only postflash checks; it does not mark physical or metering acceptance automatically.

A `--mode rejoin --confirm-ieee 0xEXACT` resumes the join/metadata/postflash sequence after a separately completed transfer. `--mode metadata --confirm-ieee 0xEXACT` runs the non-destructive metadata check/conditional targeted interview on an already rejoined device. Evidence and locks remain private outside git. An interview which succeeds and updates `type` does **not** require Zigbee2MQTT device removal, factory reset or another physical pairing: that is what happened on KitchenSocketLeft at 16:00–16:05 Prague time. The live ZDO node descriptor is authoritative for current role, while the Zigbee2MQTT inventory must agree before treating metadata repair as complete.

If the rejoin fails, do not automatically delete/force-remove the device: the firmware may require a physical pairing gesture, and removal can erase the coordinator's record while leaving the device on the old network. Stop with private evidence and an explicit `manual_pairing_required`/`unconfirmed` recovery status; do not continue with another OTA. If targeted interview still leaves a stale role, retain the device record and investigate controlled `remove`/`keep_config`/`clear_cache` semantics and a verified physical recovery path separately. Recreate Zigbee bindings and reporting after a real Zigbee network reset only after comparing them to preflash backup; do not assume cached binds were preserved on the device.

## PM metering readiness after a cross-role OTA

For BSEED PM socket profiles set `"require_pm": true`. The runner reports verified firmware identity after the build, interview and live role checks, then keeps observing metering without operator input. A PM candidate requires endpoint 1 `haElectricalMeasurement.activePower` reporting at min<=10 s/max<=60 s/change<=5 W and a non-retained publication with a new converter power sample stamp and plausible standard PM values. Zero watts is valid. A Router uses one observation window for this check and the role audit (85 seconds by default), with the role audit recorded inside the same private postflash JSON. The targeted state refresh follows the observation and can supply a second distinct sample for the Router audit. If metering remains unconfirmed, the evidence still records the firmware identity separately and the campaign lock stays held. Use `postflash` to recheck the original campaign without a new flash.

Converter stamps prove fresh device power readings. Raw `attributeReport` provenance, physical load changes, calibration and hardware continuity still require the independent release-canary procedure in [BSEED PM socket acceptance](bseed_pm_e2e_acceptance.md).

KitchenSocketLeft illustrates why: after stock Router→Client conversion, the per-device PM multiplier/divisor cache and `activePower` reporting were absent. Fresh readings such as `voltage=24065`, `current=218` were displayed without scaling. A single target-only reporting configuration and subsequent `device/configure` both timed out, so **the live device is still uncorrected**. Do not fix these symptoms by copying another socket's binary/config, editing Zigbee2MQTT's live `database.db`, globally changing metering options, or repeating failed commands unattended. First restore reliable target-specific ZCL responses; then verify its actual scale attributes, configure endpoint-1 reporting and capture unsolicited corrected PM states.

## Fresh same-role interview and retained-state gate (2026-09-21)

An OTA `status: ok` first produces `ota_transfer_ok_postflash_unverified`.
The profile-driven same-role `flash` checks the exact target/image SHA-256 and
transaction-linked OTA lock, then performs **one** target-only interview. It
requires a successful interview event and fresh non-retained `bridge/devices`
message after the request, unchanged IEEE/NWK/role and exact expected build.
For stock-to-custom same-role conversions with a changed manufacturer or
model, set `postflash_manufacturer` and `postflash_model` to the target's
independently verified Zigbee identifiers in the PRIVATE profile; the original
`manufacturer`/`model` remain the preflash identity.

At preflight, the updater saves the selected relay state, energy and physical
relay policy in its private campaign lock. For a same-role postflash check,
this baseline and exact image hash are mandatory. The selected relay property
must remain unchanged, any recorded physical relay policy must agree, and PM
cumulative energy must not unexpectedly decrease. Missing historical baseline
means **unconfirmed**, not an automatic permission to reconstruct it from a
later state, rerun OTA or clear the lock. Independent physical load, retained
bindings, device-originated metering and network-parent acceptance are still
required before deploying the image elsewhere.

## Non-PM Client live reachability (2026-09-21)

For the explicit non-PM `TS011F-BS` EndDevice profile only, pin `preflash_build`, `preflash_relay_physical_mode`, `non_pm=true` and `require_pm=false`. The profile runner now supports `--mode link-gate`: three spaced read-only target GETs, requiring fresh matching client build/relay/policy/IEEE. The gate records private immutable evidence and invalidates any earlier pass on initiation or failure. The normal `--mode check` requires a recent passing gate; it archives the old `LAST_CHECK.json` before a new attempt so a failed check cannot leave an older flash permission. The subsequent `--mode flash --confirm-ieee EXACT` requires **another** fresh passing gate begun after the successful check. Evidence expires after 10 minutes; the underlying OTA check still expires after 30 minutes. All PM Router/Client power and role gates remain mandatory and unchanged.

This link gate establishes only a short run of MQTT communication, not ZCL request provenance, a confirmed parent relationship or long-term radio stability. Do not infer a firmware fix from the gate or assume that an OTA query failure is necessarily parent loss. For the physical recovery ladder and `cli5-rc1` canary evidence, consult `docs/bseed_nonpm_cli5_keepalive_canary.md`.

Use `--mode qualify` with an independently verified private image server to run link-gate → read-only OTA check → new link-gate in one serial, fail-closed command; no flashing or re-pairing is performed. Each stage must return success before the next is invoked, and any previous OTA check is archived at sequence start. The individual `link-gate` and `check` modes remain available for diagnostics.
