# Diligent implementation handoff — AVATTO ZWSM16-1/2 (#169)

Status: PLAN ONLY. Owner: analienx/tuya-zigbee-switch. Branch: feat/169-avatto-hardened-firmware. Task/control ledger: #169. Baseline at branch creation: a6baea605204792ffd3bf3cbdc3ca50731d2e7f5 (verify actual ancestry before changes). No device mutation or release publication is authorized by this plan. Do not close #169 on a green build.

## 1. Outcome and scope

Produce four independently identifiable Telink firmware candidates for AVATTO ZWSM16-1/2, using the current Romasku-derived shared stack, with same-role migration from existing custom Router firmware. A mains Client is Rx-on, not a battery sleepy device. No physical dimming driver, PM metering, dry contact, no-neutral, stock conversion or new board family in the initial deliverable. Stock conversion can be a follow-up after exact hardware/OTA verification. Preserve upstream compatibility where possible.

EXECUTOR_PROFILE: AUTONOMOUS; AUTONOMY_SCOPE: WORKSPACE_IMPLEMENTATION only when implementation is explicitly delegated. GitHub-hosted Actions only for build/test/verification. Read current AGENTS.md, .supervisor/project.yaml, canonical supervisor-executor/SKILL.md, CAPABILITY_PROFILES.md, FIRMWARE_FAST_PATH.md, and issue #169 before execution. Use an isolated branch; never overwrite unrelated work or bypass checks. No household data in this public repo.

## 2. Verified baseline and invariants

| Item | One gang | Two gang |
|---|---|---|
| board key | MODULE_AVATTO_A_TS0001 | MODULE_AVATTO_A_TS0002 |
| stock manufacturer/model | _TZ3000_4rbqgcuv / TS0001 | _TZ3000_mtnpt6ws / TS0002 |
| custom manufacturer/model | 4rbqgcuv / TS0001-AVB | mtnpt6ws / TS0002-AVB |
| MCU / module | TLSR8258 / ZTU | TLSR8258 / ZTU |
| stock / legacy custom OTA type | 54179 / 43527 | 54179 / 43528 |
| legacy manufacturer code | 4417 | 4417 |
| config string | 4rbqgcuv;TS0001-AVB;BC2u;LD2i;SD3u;RC0; | mtnpt6ws;TS0002-AVB;BC2u;LD2i;SD3u;RC0;SD7u;RD4; |
| controller endpoints | 1 | 1, 2 |
| relay endpoints | 2 | 3, 4 |

Installed examples report Router, 1.1.2-8542fc05 / 20260612. Do not assume their current OTA version or flash layout from build ID: collect sanitized exact query tuple and recovery layout proof privately before any future canary. EP1/2 controller behavior includes outbound standard OnOff (0x0006), Level Control (0x0008), button events (0x0012 reporting); relay endpoints accept OnOff/Level/Groups. EP1 hosts Basic/OTA client. Snapshot all descriptors, per-endpoint mode, config string, existing binds/group memberships/reporting and relay state before migration. No additional endpoints or accidental relay actuation. Preserve original pin polarities and boot defaults; no PM GPIO or protection code.

Known hazards: legacy 43527 is shared with dry-contact _TZ3000_gzggw2ia; legacy upstream fileVersion may not advance across builds. Never assume imageType alone is board identity. No FORCE/global index as shortcut. Legacy conversion identity is F2 per firmware fast path; separate explicit authorization before execution.

## 3. Ordered implementation steps

### A. Audit shared core before touching code
1. Inspect device_db.yaml and schema, src/telink/Makefile (DEVICE_TYPE, OTA_VERSION, OTA_IMAGE_TYPE, BSEED_LINK_POLICY, DEVICE_CONFIG_GUARD, LED_DIMMING, BSEED_PM_B28WRPVX), src/telink/hal/zigbee_network.c, src/hal/link_policy.h, router_health.c, router_recovery_budget.c, zigbee_ota.c, src/device_config/{config_nv,device_params_nv,config_parser,nvm_migrations,device_migration,pm_legacy_migration}.c and relevant application/cluster code.
2. Inspect docs/bseed_link_policy.md, docs/bseed_recovery_pr_a_design.md, existing tests/test_bseed_link_policy_runtime.py, tests/test_telink_router_recovery.py, tests/test_bseed_router_pair_contract.py; locate registry via helper_scripts/bseed_ota_identity.py, build orchestration via make_scripts and generated converters/OTA indexes. Resolve exact definitions with git grep before editing; record file/symbol/role/guard/test map in issue or plan appendix.
3. BSEED_LINK_POLICY is already default-on for Telink. Leave stable shared code alone where functional; only generalize a guard if a test proves missing AVATTO behavior. Do not rename macros for cosmetic reasons or change any sealed build input. Verify Rx-on mains Client behavior from real native macros/descriptors and power management, not merely DEVICE_TYPE=end_device.
4. Checkpoint: document what already works versus what requires changes. If role or board guard is uncertain, obtain expert review before editing that path.

### B. Design build identity and migration before compiling
1. Inventory every stock/custom image type and version across device_db, checked-in indexes, identity registry, release manifests and upstream profiles. Reserve four unused, distinct native types in the appropriate registry; no numbers invented here. Never change any existing sealed tuple/hash. Allocate explicit build IDs and monotonically increasing numeric fileVersions per native line. Use native manufacturer code 4417 only after verifying compatibility.
2. Matrix: AVATTO 1G Router, 1G mains Client, 2G Router, 2G mains Client. Each variant binds board key, exact custom/stock identifiers, GPIO/config signature, role, imageType, fileVersion, build ID, source SHA and artifact hash. Keep upstream generic definitions and stock support unmodified unless necessary; use explicit profiles instead of cloning ambiguous fingerprints.
3. Design legacy-to-native same-role transition: validate header matches exact reported legacy tuple and exact target board; verify how persisted custom image type/config migrates to native type and next OTA query advertises it. Reuse proven migration pattern only after checking config/NVM compatibility. Bridge artifact distinct from native forward artifact; if wrapping identical payload, assert byte-for-byte payload equality after parsed header length. Reject dry-contact or wrong-gang targets even if legacy header matches. If legacy version cannot advance safely, stop and document alternate recovery rather than silently FORCE.
4. Recovery: require known-good exact-board rollback route, valid monotonic OTA rollback wrapper or wired recovery backup and procedure. Never promise a downgrade will work merely because binary exists. Maintain IEEE/network/security continuity. If safe OTA identity or migration not established, block release/canary rather than weaken guards.

### C. Implement minimal profiles and build path
1. Add declarative AVATTO variant manifest (proposed new helper_scripts/avatto_variants.py or data file; follow existing naming conventions discovered in A) and dedicated build wrapper in make_scripts; reuse board/build or Telink build backend and existing sealed-identity patterns. Keep original config strings and custom Basic manufacturer/model stable unless converter migration explicitly proven. Avoid PM-specific guards or incompatible LED dimming.
2. Add explicit make avatto/matrix target (use plain ASCII avatto without zero-width characters: avatto/matrix) and hosted .github/workflows/avatto-matrix.yml. Each matrix leg uses isolated clean checkout at candidate SHA, pinned SDK/toolchain via make -C src/telink -f tools.mk sdk toolchain, native ELF/map/macros and manifests. Capture native recovery path evidence, actual board config, role, flash sizes/layout, embedded IDs, image headers, SHA256, wrapper/native payload relationship.
3. Adapt Zigbee2MQTT converter and targeted OTA runner via exact board/role profile allowlists rather than BSEED aliasing. Maintain legacy fingerprints and endpoint names/IDs; do not add any AVATTO artifact to public OTA indexes yet. If converter relies on manufacturer+model only, prove it does not confuse roles or variants.
4. Preserve relay behavior (local, detached, power-on policy), standard binding command routing, hold/release, group reporting and restart recovery. LED enable/brightness only if existing driver and polarity support it; unsupported feature remains unavailable. Lighting enhancements (transition/hold speed/new LED controls) are follow-up issues, not blockers for migration parity.
5. Commit small isolated changes per phase and attach checkpoint evidence. No changes to production HA, mesh, OTA or hardware during software implementation.

### D. Tests and acceptance — exact candidate SHA, GitHub-hosted
Add tests/test_avatto_variant_contract.py (proposed) and relevant runtime tests. Each failure must identify board/role/tuple, not just generic failure.

| Test | Pass condition |
|---|---|
| Four native builds | all complete with correct macros, ELF symbols, embedded Basic IDs, GPIO config and role; mains Client Rx-on verified |
| Router recovery | shared link policy enabled, route refresh/rejoin/recovery budget and OTA exclusion reachable; no rejoin/reset storm |
| Client recovery | sticky parent policy, loss thresholds, bounded floor restoration, Rx-on and no routing |
| Relay safety | boot/OTA migration does not pulse or flip relay, correct pin polarities; independent local/remote behavior |
| Endpoints | one-gang 1→2, two-gang 1/2→3/4; correct inbound/outbound clusters, no endpoint renumbering |
| Bindings/persistence | old config, modes, groups, binding and NVM migration fixtures round-trip; no false factory reset |
| Identity | unique four native types; legacy wrapper exact-match; reject dry-contact/wrong board, wrong role, downgrade, reused tuple with changed bytes, invalid hash |
| OTA recovery | interrupted transfer, resume and next native query; rollback plan and header checked; no global forced index |
| Regression | existing test workflow, PM and non-PM matrices, paired-router-contract plus TC32 Router legs all green; relevant TS0726 checks if shared code affected |
| Sealed releases | no changes to existing immutable tuple/hash records; new manifest links exact SHA, hosted run and hashes |

Run make tests, make bseed/pm-matrix, make bseed/router-pair, make bseed/identity-gate and new avatto/matrix via hosted workflows, not workstation. Inspect actual available workflow names at HEAD and add missing gates. Require exact head source, not merge-base CI or stale prior green. Record all artifact URLs/hashes and native logs; binary artifacts belong in hosted CI/release assets, not git. If shared change affects released BSEED bytes, use fresh release identities per AGENTS.md; do not silently regenerate old ones.

### E. Hardware acceptance plan (future, separate authority)
- Same-role first: single-gang Router; then two-gang Router with extensive direct and group bindings; then remaining single-gang. Client acceptance on a separate approved target; role migration not part of first canary. No assumption that CI implies hardware acceptance.
- Preflight: exact IEEE and board identity privately, query tuple, current role, availability, active OTA lock/mesh health, current relay state, bind snapshot, known-good recovery artifact/hash. No deliberate relay OFF command as part of normal migration; no guarantee of uninterrupted physical state until verified. If relay state cannot be preserved or recovery path unavailable, stop before flash.
- Transfer: single target, approved immutable artifact, observed block progress and finish, then confirmed boot with expected build ID/date/role/native OTA identity; refresh Z2M interview if needed without destructive re-pair. Verify previous binds/groups and restore from approved snapshot if required. Manual control and standard bound OnOff/Level work with HA offline; hold/release and relay independence verified.
- Soak: proposed 24h per first board type, including HA shutdown/restart and normal traffic; compare counters before/after with matched observation windows, no unexplained resets/rejoin loops, no stuck dimming, no relay state change. Router child/routing health and OTA liveness verified. Escalate any failed check, keep evidence, use only pre-authorized exact rollback. No multi-device rollout until first board-specific canary accepted.
- If a future Client changes identity/role, treat as separately scoped F2, assess child migration and parent topology, then validate role, Rx-on, direct bindings and recovery.

## 4. Deliverable and reporting format
Return baseline SHA; changed paths/symbols; audit findings; variant matrix (role, image type, fileVersion, build ID, SHA256); migration and recovery evidence; exact-SHA workflow links/status; regressions; remaining hardware gates; draft PR and issue updates. Mark each milestone PASS/FAIL/BLOCKED/NOT RUN. Request review of exact artifacts and separate live authorization. Public docs must label candidate/accepted/published separately. Do not close #169 until completion criteria are met.

## 5. Non-goals / stop conditions
No unnecessary platform rewrite, no BSEED regressions, no unsupported board claims, no unrelated upstream rebase, no unbounded OTA retries, no secrets or household names, no stock conversion in initial scope, no production config writes. Stop at identity collision, unproven recovery, unverified GPIO/flash layout, failing native matrix, or unapproved runtime mutation. Fix routine tooling failures within authorized software scope and re-run hosted checks.
