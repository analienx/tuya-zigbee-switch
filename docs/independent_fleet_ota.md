# Independent fleet OTA admission

Use a private site profile (never commit household addresses, credentials or firmware):

```json
{
  "parallel_ota_policy": "independent",
  "parallel_ota_max": 3
}
```

This policy applies to newly planned same-role campaigns using the shared
coordinator authority. Three is the default when omitted under independent policy:
on 2026-12-13 four parallel transfers overloaded the coordinator (399 dataRequest
timeouts, dozens of devices unavailable for up to two hours). Raise it per site
only with evidence that the mesh copes.
Explicit zero means no configured concurrency ceiling. A positive integer of at least
three is an operator limit; the lowest positive limit among
active independent owners applies. The legacy explicit 1–5-slot contracts
are unchanged. Per-request response pacing is enforced. A device
does not need to be named in another device's static peer list. Every
campaign keeps its own IEEE, exact image SHA, work directory, token,
transaction and verification evidence. No relay-OFF fallback is introduced.

* An unknown or stalled radio transfer still consumes one slot; it does not
  consume every slot. Do not cancel, release or mark it accepted merely to
  admit a peer.
* A conclusively finished transport may retain its acceptance lease without
  consuming airtime capacity; it still excludes another flash of that IEEE.
* An unowned active OTA is not automatically admitted. Legacy singleton or
  explicit-peer campaigns retain their admission contract. Finish or
  reconcile them before adopting this policy; never rewrite an active lock.
* Shared role recovery (including stock Router conversion) and parent/child
  topology constraints retain their existing specialized gates. Mixed
  policies are not treated as compatible.
* Launch multiple same-role devices with the socket migration queue command
  and `--to same` (or exact `--target NAME=same` entries). In independent
  mode each worker plans, publishes, qualifies, transfers, and verifies
  separately; another target's failure cannot stop it. A site with a positive limit
  bounds simultaneous workers; an unlimited site launches every target. Use `--replan` only for
  unflashed plans; saved legacy plans do not silently change authority.
* The direct autopilot `run-many` starts all eligible workers without a
  mandatory launch stagger. Optional explicit staggering remains available.
* A transport success is not a verified boot or hardware acceptance.

The shared authority API is device-family neutral. Each other device-family
runner must adopt it, use transaction-matched radio observations, enforce
exact firmware identity, and retain its hardware-specific acceptance gates.
The ZG-204ZL experimental runner lives on its firmware development branch
and requires its own integration with this policy. No firmware image bytes
or global Zigbee2MQTT settings are changed by this patch.


## Pacing and migration

Unlimited ownership does not imply infinite radio bandwidth. Each newly
admitted independent transfer uses at least 1800 ms per block, rising by
600 ms per admitted active target, capped at 4500 ms: the custom-firmware
client re-requests a block after 5 s, so slower pacing answers every block
twice (measured 12 s/block at 6000 ms, 2026-12-13). This is admission-time pacing,
not live radio feedback: existing requests cannot be retuned mid-transfer.
For heavily loaded meshes set a positive operator limit or explicit stagger.
No new lease may silently downgrade the safety contract of a running
explicit/legacy owner. Finish or reconcile those owners before migrating.

New ten-slot profiles no longer get a pool-size pacing floor (it was 6000 ms,
which exceeded the client's 5 s block wait). Saved profiles keep their value,
but the 4500 ms cap applies when a transfer is admitted.
