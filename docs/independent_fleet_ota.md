# Independent fleet OTA admission

Use a private site profile (never commit household addresses, credentials or firmware):

```json
{
  "parallel_ota_policy": "independent",
  "parallel_ota_max": 3
}
```

This policy applies to newly planned same-role campaigns using the shared
coordinator authority. The capacity is three unless the site explicitly
selects four or five; per-transfer response pacing is enforced. A device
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
  separately; another target's failure cannot stop it. A site with three
  slots starts up to three workers simultaneously. Use `--replan` only for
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
