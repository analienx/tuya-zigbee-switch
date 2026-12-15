# BSEED group discovery

One command from a dedicated Windows deployment checkout:

    bseed discover --group living-room

Add --json for the complete structured evidence. Discovery never sends an OTA
check, update, interview, relay command, permit-join request, restart, or lock
mutation. PREPARE means the report found no known discovery blocker; it does
not mean flash eligible or hardware accepted.

## One-time private setup

Use a separate clean clone of this repository, on main, rather than a developer
worktree. Add its root to the current shell PATH (bseed.cmd invokes Python).
Set BSEED_DEPLOYMENT_CHECKOUT to that exact clone if automatic fast-forward
updates are wanted; otherwise the launcher never modifies the checkout.
The launcher refuses dirty, non-main, or unexpected-origin checkouts in
auto-sync mode and never resets, stashes, or force-checks out files.

Set BSEED_SITE to one permanent private JSON file outside Git; alternatively
pass --site. Start from the site's existing working network configuration
(see bseed_canary_site.example.json). Retain the actual MQTT and SSH settings,
coordinator identity, shared lock authority and all historical campaign roots.
The new fields are:

    "groups": {
      "living-room": ["Socket A", "Socket B"]
    },
    "devices": {
      "Socket A": {"ieee": "0x0000000000000001"},
      "Socket B": {"ieee": "0x0000000000000002"}
    }

These are documentation placeholders, not hardware identities. Pin the actual
IEEE addresses using existing private evidence. Discovery does not require
cached firmware, role, relay state, package path, or previous campaign
authorization in the roster. A discovery-only site is not a flash profile.
Preserve separate deployment requirements in the canonical migration tooling.

Requires Python and the existing BSEED dependencies, authenticated gh CLI,
GitHub access, and read-only access to the already configured Zigbee2MQTT
installation. Follow the canonical HA read-only skill and BSEED OTA skill
before live access. No household paths or secrets belong in Git.

## Evidence and limits

- The launcher compares its clean checkout tree with the current remote main
  tree. With opt-in auto-sync it fast-forwards only the dedicated checkout.
- Successful candidate finalization runs are inspected newest-first (bounded
  to 90 runs); PR heads must be the merged PR's exact head and the merge
  commit must be in main. Non-PR heads must be ancestors of main.
  Each selected board/role must match current release definitions, the
  sealed registry, header, SHA-256/SHA-512 and packaged role-matrix evidence.
  Required companion hashes are verified. Downloaded files are temporary.
  Missing or expired matching bundles are reported; no older release identity
  is substituted.
- The canonical migration inventory verifies the coordinator and matches each
  name and IEEE uniquely. Role and board are derived from that inventory, not
  previous campaign profiles. Retained inventory is not fresh wire proof;
  last_seen may be unavailable.
- The deployed PM converter is read without writing to HA; fixed-scale support
  and incident-summary markers are reported separately. Non-PM converter
  qualification remains unchecked and blocks PREPARE.
- Configured prior campaign roots are scanned once (overlapping paths are
  deduplicated). Historical supersession exceptions are not replayed or
  inferred; review unresolved records with the canonical campaign tools.
  Include all historical roots in the private site. Missing/unreadable roots
  block the report.
- Shared network leases and a bounded passive MQTT OTA observation are
  reported. Absence of observed updating state is not proof of no active OTA;
  fresh topology, wire identity and all deployment gates remain separate.
- A BLOCKED row includes its reason; CURRENT means the reported build already
  matches and no known discovery blocker exists. Return code 2 means at least
  one row was blocked or the report could not be produced.

The generic CLI does not hardcode a particular household, socket name, role,
firmware revision, package run, private path, or network identity.
