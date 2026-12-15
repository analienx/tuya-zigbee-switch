# One-command BSEED socket migration

`helper_scripts/bseed_socket_migrate.py` turns a socket migration into four
commands. It writes nothing into the repository: profiles, images, logs and
locks live under the private `site.json` paths.

## Site configuration (private)

`BSEED_SITE` (or `--site`) points to the private `site.json` the canary
tooling already uses. The migration flow additionally reads:

| key | meaning |
|---|---|
| `candidate_package` | directory holding a sealed `CANDIDATE_PACKAGE.json` and `<variant>/firmware.ota` (pm-client, pm-router, nonpm-router, nonpm-client) |
| `campaign_root`, `serve_root` | private workdirs and served images |
| `publish` | `ssh_alias`, `remote_dir`, `url_base` of the HA `www` folder |
| `mutation_broker` | `script` and `policy` used by `release` |
| `devices.<name>.pm_settings_baseline`, `pm_router_matrix_evidence` | only for same-role PM Router flashes |
| `devices.<name>.parallel_ota_max`, `concurrent_ota_ieees`, `response_delay_ms` | opt-in coordinator slots, exact peers and pacing for a same-role plan |

## Commands

1. `plan --device NAME --to client|router|same` reads the Zigbee2MQTT
   inventory and, for a role change, the target's Mgmt_Lqi neighbour table
   (one read-only ZDO request). Role changes rejoin network-wide
   (`join_mode`), never through one chosen parent Router. It chooses the route and candidate, refuses
   unsupported cases with a reason, writes `profile.json`, the image (native,
   or a header-only wrapper whose only changed bytes are 12–17), the template
   index and `MIGRATION.json`, and runs the campaign's own `load_profile`,
   version policy, relay-preservation validation and, for non-PM sockets,
   the recovery gate. `CHILDREN_WILL_REPARENT` names end devices that use the
   socket as their parent when it becomes a Client.
2. `publish --device NAME` verifies the served image and prepared index hashes
   and reuses matching files. SSH and SCP use an eight-second connection
   timeout, keepalives, a 60-second command deadline, and up to three attempts
   per step.
3. `run --device NAME` waits for the shared network lease (one OTA at a
   time), then runs `transition` for a role change or `flash` otherwise,
   with a durable log. The runner never commands the relay OFF; it preserves the fresh baseline and
   verifies the installed build and role before any ON-only restoration. When the transfer stops
   (`update_error`, timeout) it runs `reconcile-source` and retries only while
   the attempt's maximum OTA progress strictly increases, at most
   `--max-resumes` (default 3). Any other stop prints the phase and the log.
4. `release --device NAME --authority "<owner's words>"` retires the
   `postflash_candidate` lease through the mutation broker once the relay has
   been restored. `status --device NAME` shows plan, lock, relay record and
   leases.

`queue --device A --device B --to client` chains plan, publish and run per
device. Without `--release-authority` it stops after the first candidate,
because the next OTA cannot start while that lease is held.

## Automatic stock conversion recovery

A completed stock Tuya PM conversion can leave the firmware build cached as
the stock value even when the new firmware is responding. This hides
build-gated controls (for example LED brightness). Both supported stock
routes now read the exact live Basic manufacturer/model/build, request a
targeted interview, and require fresh inventory, the final live ZDO role,
and the controls applicable to the installed build. Transient failures get
up to three additional attempts after 30, 120 and 300 seconds; each attempt
has separate private evidence. An identity mismatch is not repaired by
inventing metadata. No relay switching, reset or device removal is used by
metadata repair.

For a stock Router conversion, only if every Basic probe returns a
target-specific timeout does the existing bounded network-wide rejoin
workflow run automatically. It requires the exact successful transfer,
sealed image and exclusive recovery authority; it never opens joining
while peer transfers are active. A responsive device with stale metadata
does not need re-pairing. Stock Client role changes retain their existing
rejoin workflow and can repair stale metadata after a verified closed
window even when the window did not establish the build. Foreign joins or
unconfirmed closing still stop the campaign. Failed verification retains
the campaign lease; no new firmware transfer is started by this repair.

## Mixed Router and Client queue

```bash
python helper_scripts/bseed_socket_migrate.py --site PRIVATE.json queue \
  --target SOCKET_A=router --target SOCKET_B=client --target SOCKET_C=same
```

The mixed queue validates every target plan before publishing any image.
Planning and publication use up to three workers. A saved `CURRENT` plan must
match its requested device and destination role. Use `--replan` to replace
unflashed plans or select the correct private site before running.
Within a batch, Zigbee inventory, neighbor and relay requests run one at a
time. Removing a Router role requires the full neighbor table. The reader
checks each page's index against the requested offset and stops on an
incomplete or changing table.

Same-role transfers can start as soon as their own publication verifies and a
compatible slot is available. The queue uses the
[parallel autopilot](bseed_ota_autopilot.md) for opted-in profiles and considers
existing leases and queued workers together. The smallest participant slot
limit, reciprocal peer permission, and a fresh topology check all apply.
A Router and its child use separate slots at separate times. The campaign
still claims its slot through the coordinator's atomic lease check.

An exclusive role change keeps its position in the target list. A queue
explicitly configured for split role transitions keeps its existing transfer
and rejoin barrier. A failed publication is reported per device, and a queue
with any failed publications returns a failure status.

Use `--release-authority` to release each verified candidate through the
existing broker workflow. Otherwise, an existing candidate lease pauses new
starts and the queue reports the device to review. Unfinished campaigns retain
their leases for reconciliation.

## Routes

| source | `--to` | route |
|---|---|---|
| stock `_TZ3000_b28wrpvx` / `TS011F` Router | `router` or `same` | stock wrapper 54179 / 0xFFFFFFFF → sealed PM Router, preserves live ON/OFF |
| stock `_TZ3000_b28wrpvx` / `TS011F` Router | `client` | stock wrapper 54179 / 0xFFFFFFFF → `cli` Client, existing exact preserve-ON authorization |
| custom `b28wrpvx` / `TS011F-BS-PM` | `same` | native image, meter proof |
| custom PM Client ↔ Router | `router` / `client` | FORCE wrapper on the source query type, network-wide rejoin |
| custom `o1jzcxou` / `TS011F-BS` | `same` | native image; runs only where the non-PM recovery gate admits it |

Refused: unsupported stock boards, non-PM role changes, other boards. All transfers use 48-byte blocks with 1200 ms response pacing.

## Stock PM Router migration

The generic Router route is not tied to a household name, IEEE or a fixed
firmware revision. The planner discovers one exact live device, reads its
relay baseline, selects the sealed PM Router artifact from the candidate
package and validates the registry hash, role and six-byte-only wrapper.
A cached stock power value is not independent metering evidence and does
not gate admission. No forced unloading or OFF command is allowed.
Stock and custom relay keys are different; the postflash verifier compares
the original stock state to the custom state_relay. Group snapshot,
target-only interview, reporting configuration, PM readiness and energy
retention checks remain required. Reboot continuity is not guaranteed.

If the socket is reachable after a successful transfer but the first metadata
refresh failed, use the original profile with `--mode reinterview --confirm-ieee EXACT_IEEE`.
The campaign matches the original OTA response and refreshes the exact target
even when Zigbee2MQTT still caches the stock manufacturer and model.

If the stock device loses its association after a successful transfer, use
the original profile with the canonical campaign command:
`--mode rejoin --confirm-ieee EXACT_IEEE`. It verifies the original transfer,
holds the recovery lease and closes the bounded join window. It does not
submit a new OTA. The usual custom same-role updates cannot use this route.

## When the socket does not rejoin

`run` ends with a network-wide rejoin window bounded by one deadline (at most
35 minutes; role changes only). If the
target still never announces (both LEDs flashing together), follow "A
converted socket that never comes back" in the skill: owner network reset (10
quick presses), then one more `bseed_z2m_rejoin_window.py --network-wide`
window, then `metadata`, `restore-state`, `provision-pm` and `postflash`.

### Extended same-role OTA capacity

For new private profiles, `parallel_ota_max` may be set to 10 with reciprocal
exact-device peer allowlists and `response_delay_ms` of at least 6000. The
rolling queue still respects the smallest capacity accepted by a current owner,
including a different firmware family. Ten is a configurable ceiling, not a
promise of measured mesh throughput. Do not edit active lease records to raise
capacity; existing campaigns must finish or reconcile under their original contract.
