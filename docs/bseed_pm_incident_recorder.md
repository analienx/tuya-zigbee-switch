# BSEED PM 7-Day Autonomous Incident Recorder (`TS011F-BS-PM`)

> [!IMPORTANT]
> This design applies exclusively to `OUTLET_BSEED_PM_TS011F` (`b28wrpvx / TS011F-BS-PM`, Router `1.2.5-bseedr27` and mains Client `1.2.5-bseedcli30`, `FILEVER 0x12053029`, built with `BSEED_PM_B28WRPVX=1` and `BSEED_INCIDENT_JOURNAL=1`). Non-PM `TS011F-BS` builds (`1.1.3-bseedr22` / `1.1.3-bseedc20`) and `TS0726` wall switches are completely excluded and remain byte-identical. Offline CI verification is **not** hardware acceptance or public release approval.

## Purpose & Design Goals

The onboard incident journal gives every PM socket a self-contained, power-cut-resilient 7-day black box so intermittent trips, voltage anomalies, unexpected currents, configuration edits, command denials, and controlled vs. unscheduled reboots can be reconstructed even when Zigbee, Home Assistant, or Zigbee2MQTT was offline during the event.

Core guarantees:

1. **Protection safety first:** On an overload or peak trip, physical relay de-energization (`relay_cluster_protection_trip`) executes **before** any incident journal or NVM flash write.
2. **Dual-pool isolation:** High-value critical/electrical events (`CRIT`, 60 records / 54 guaranteed across wrap) live in an isolated ring that routine relay toggles or button/automation toggle storms (`TRANS`, 24 records / 18 guaranteed across wrap, rate-limited & coalesced) can **never** evict.
3. **Power-cut resilient storage:** Paired with a PM-scoped fix to Telink SDK V3.7.2.0 `drv_nv.c` (`nv_sector_read()` torn sector promotion recovery), the journal survives sudden power loss during page writes, metadata updates, and `NV_MODULE_APP` flash compaction without losing unrelated NVM items (configuration, calibration, energy counters, relay state, or schedules).
4. **Honest time and causality:** Timestamps are stored as monotonic deciseconds (`uptime_ds`) per persisted `boot_epoch`, immune to 49.71-day `uint32_t hal_millis()` rollover. Optional ZCL Time sync anchors (`TIME_ANCHOR`) allow same-boot UTC reconstruction offline, without ever fabricating wall-clock times when no clock sync existed in that boot.
5. **Zero-write Zigbee retrieval:** Reading Basic `0xFF14` (48-byte live summary) and paginating Basic `0xFF15` (idempotent cursor write + 58-byte CRC-16 page read) performs **zero flash writes** and does not alter relay or protection state.

---

## Flash Headroom & Telink SDK `NV_MODULE_APP` Compaction Fix

### Why the SDK Fix Was Required

In stock Telink Zigbee SDK V3.7.2.0 (`proj/drivers/drv_nv.c`), `nv_sector_read()` scans the two 4 KiB sectors of a module (`NV_MODULE_APP`, 2 sectors × 4,096 B) and accepts only sectors whose 2-byte `usedFlag` equals `0x7A7A` (`NV_SECTOR_VALID_READY_CHECK`). During sector compaction (`nv_index_update`), the destination sector header transitions from `0xFAFA` (`NV_SECTOR_VALID_CHECK_STATUS`) to `0x7A7A` by clearing bit 15 of two bytes in NOR flash. A power cut between those two bytes leaves `0xFA7A` or `0x7AFA`, which stock `nv_sector_read()` rejected—causing the newly compacted sector to be ignored and risking loss of newly compacted application items.

`helper_scripts/patch_telink_router_runtime.py` (`patch_nv_sector_recovery`, guarded under `#ifdef BSEED_PM_B28WRPVX`) validates both `s.idName == id` and `sectNo == i`, recognizes torn `0xFA7A`/`0x7AFA` promotion headers alongside `0x7A7A`, and deterministically selects the valid sector. Both the unpatched failure and the patched recovery across every compaction phase and prefix cut are verified on CI by `tests/test_bseed_incident_storage.py` and `tests/incident_storage/compaction.c`.

### `NV_MODULE_APP` Capacity Budget

Each 4 KiB sector holds `NV_MAX_ITEM_NUM = 63` index entries (504 B header/index table) and `3,584 B` of payload data. Worst-case PM `NV_MODULE_APP` footprint with all existing items + 4 future reserve items + the full incident journal:

| Item Group | NVM IDs | Items | Approx. Payload |
| --- | --- | ---: | ---: |
| Existing PM app items (config, basic, relay, schedule, calibration, energy, overload, recovery) | `1..18` | 18 | ~588 B |
| Future reserve margin (tested in compaction suite) | synthetic reserve | 4 | 256 B |
| `NV_ITEM_INCIDENT_META` | `80` | 1 | 64 B |
| `NV_ITEM_INCIDENT_CRIT_PAGE(0..9)` | `81..90` | 10 | 1,520 B (10 × 152 B) |
| `NV_ITEM_INCIDENT_TRANS_PAGE(0..3)` | `91..94` | 4 | 608 B (4 × 152 B) |
| **Total worst-case footprint** | — | **37–42 / 63 slots** | **~3,040 / 3,584 B** |

This leaves ~544 B of free payload space and >20 index slots in every compacted 4 KiB sector, with zero collision against Telink SDK internal IDs.

### Flash Endurance Envelope

- `CRIT` pages flush immediately for safety/boot/time/fault records (`BOOT`, `CONTROLLED_REBOOT`, `TIME_ANCHOR`, `PROTECTION_TRIP`, `PROTECTION_LOCKOUT`, `PROTECTION_REARM`, `METER_SATURATED`, `UNEXPECTED_CURRENT`, `STORAGE_FAULT`) and defer non-urgent alerts (`PROTECTION_ALARM`, `VOLTAGE_ANOMALY`, `CONFIG_CHANGED`, `SUMMARY_12H`) up to 30 s.
- `TRANS` pages rate-limit flushes to at most once every 10 s and coalesce identical rapid storms (such as button bounce or automation oscillation loops) within a 30 s window into a single record with `INCIDENT_FLAG_COALESCED`.
- `META` writes are piggybacked on page flushes and throttled to at least 60 s intervals except on boot, controlled reboot preparation, or critical trips.
- Under normal 7-day operation (~25 transitions/day, 14 twelve-hour summaries, daily time anchors, occasional alerts), total `NV_MODULE_APP` sector erases remain well under ~20/month—orders of magnitude below the 100,000-cycle NOR flash endurance rating.

---

## Binary Storage & Wire Schema (v1)

All multi-byte integers are little-endian. Source of truth: [incident_journal.h](../src/base_components/incident_journal.h) and [incident_journal.c](../src/base_components/incident_journal.c).

### Record Format (24 bytes)

| Offset | Type | Field | Meaning |
| ---: | --- | --- | --- |
| `0..3` | `uint32_t` | `seq` | Monotonic sequence number across boots (starts at 1) |
| `4..7` | `uint32_t` | `uptime_ds` | Monotonic deciseconds since current boot (0.1 s resolution; rollover-safe across 49.71 days) |
| `8..9` | `uint16_t` | `boot_id` | Persisted monotonic boot counter |
| `10` | `uint8_t` | `type` | Event type (`1..31` = CRIT pool, `32..63` = TRANS pool) |
| `11` | `uint8_t` | `flags` | Bit 0 `CLOCK_VALID`, 1 `METER_VALID`, 2 `V_STALE`, 3 `I_STALE`, 4 `COALESCED`, 5 `JOINED`, 6 `IS_ROUTER`, 7 `POOL_TRANS` |
| `12` | `uint8_t` | `origin` | Cause/source (`local_button`, `zigbee_direct`, `zigbee_level`, `schedule`, `protection`, `boot_restore`, `zigbee_attr`, `meter`, `system`) |
| `13` | `uint8_t` | `relay_state` | Bit 0 logical ON, 1 physical ON, 2 protection latched, 3 requested ON, 4..5 `physical_relay_mode` |
| `14..15` | `uint16_t` | `voltage_cv` | RMS voltage snapshot in centivolts (0.01 V) |
| `16..17` | `uint16_t` | `current_ma` | RMS current snapshot in milliamps (1 mA) |
| `18..19` | `int16_t` | `power_w` | Active power snapshot in watts (1 W) |
| `20..23` | `uint32_t` | `aux` | Event-specific payload (e.g. alarm/retry/limit, raw rejected pulses, UTC anchor, 12h min/max V & max W) |

### Event Types

- **CRIT pool (`1..14`):** `1=boot`, `2=controlled_reboot`, `3=time_anchor`, `4=protection_alarm`, `5=protection_trip`, `6=protection_rearm`, `7=protection_lockout`, `8=voltage_anomaly`, `9=meter_stall`, `10=meter_saturated`, `11=unexpected_current`, `12=config_changed`, `13=summary_12h`, `14=storage_fault`.
- **TRANS pool (`32..33`):** `32=relay_transition`, `33=command_denied`.

### NVM Page & Metadata Layout

- **Page (`152 B`):** `magic (0xB7)`, `schema (1)`, `pool_id (1=CRIT, 2=TRANS)`, `count (0..6)`, `gen (uint16_t)`, `crc16 (uint16_t CCITT-FALSE over bytes 0..5 + 8..151)`, followed by `6 × 24 B` records.
- **Meta (`64 B`):** Persisted header (`magic`, `schema`, `boot_epoch`, `next_seq`, wrap/torn/coalesced counters, `last_crit` record, `reboot_intent`, `reboot_sub`, trailing CRC-16). On boot, if `META` or any page fails CRC-16, the journal flags `TORN_SEEN`, increments `torn_count`, reconstructs `next_seq` strictly above all surviving valid pages, and keeps operating without wiping history.

---

## Zigbee Protocol (Endpoint 1, Basic Cluster `0x0000`)

### `0xFF14` — Live Incident Summary (`OCTET_STR`, Read-Only, 48 bytes)

| Offset | Type | Field |
| ---: | --- | --- |
| `0` | `uint8_t` | `schema` (`1`) |
| `1` | `uint8_t` | `flags` (`0=CLOCK_VALID`, `1=CRIT_WRAPPED`, `2=TRANS_WRAPPED`, `3=TORN_SEEN`, `4=TIME_JUMP`, `5=NV_FAULT`, `6=LAST_CONTROLLED`, `7=HAS_LAST_CRIT`) |
| `2..3` | `uint16_t` | `boot_epoch` |
| `4..7` | `uint32_t` | `next_seq` |
| `8..11` | `uint32_t` | `oldest_seq` |
| `12..15` | `uint8_t[4]` | `crit_count`, `crit_capacity (60)`, `trans_count`, `trans_capacity (24)` |
| `16..23` | `uint16_t[4]` | `crit_overwritten`, `trans_overwritten`, `torn_count`, `coalesced_count` |
| `24..47` | `uint8_t[24]` | Most recent `CRIT` record (zeroed if `HAS_LAST_CRIT == 0`) |

### `0xFF15` — Idempotent Cursor-Paginated Page Read (`OCTET_STR`, Write Cursor 6 B / Read Response up to 58 B)

- **Write cursor (6 bytes, gated by `zcl_write_string_gate` at `write_max_size = 7` including length prefix):**
  `ver (uint8_t = 1)`, `pool_filter (0=ALL, 1=CRIT, 2=TRANS)`, `start_seq (uint32_t LE)`.
  Never persisted to flash (`basic_cluster_store_attrs_to_nv()` excludes `0xFF15`).
- **Read response (10..58 bytes):**
  `ver (1)`, `flags (bit 0 MORE, bit 1 GAP, bit 2 INVALID_CURSOR, bit 3 CLOCK_VALID)`, `count (0..2)`, `pool_filter`, `next_cursor (uint32_t LE)`, `count × 24 B` records in strictly ascending `seq` order, trailing `crc16 (uint16_t LE)`.

---

## Zigbee2MQTT Exposes & Fleet Collector

### Zigbee2MQTT Converter (`zigbee2mqtt/converters/switch_custom.js`)

For `TS011F-BS-PM` devices running `>= 1.2.5-bseedr27` or `>= 1.2.5-bseedcli30`, `romasku.incidentDiagnostics()` exposes five read-only diagnostic properties (polled every 300 s and readable on demand via `STATE_GET`):

- `incident_boot_epoch` — persisted boot counter
- `incident_crit_count` — stored critical events (`0..60`)
- `incident_trans_count` — stored transition events (`0..24`)
- `incident_last_critical` — formatted summary of the latest critical event
- `incident_status` — `ok` or comma-separated status flags (`clock_unsynced`, `crit_wrapped(N)`, `trans_wrapped(N)`, `torn(N)`, `time_jump`, `nv_fault`, `last_boot_controlled`, `coalesced(N)`)

Older PM builds (`r26`/`cli29` and earlier) and all non-PM builds hide these properties completely.

### Serial IEEE-Pinned Fleet Collector (`helper_scripts/bseed_incident_collect.py`)

Collects full 7-day incident histories serially (one socket at a time, pinned by IEEE address, resumable across interruptions) without ever writing output inside this repository:

```bash
python3 helper_scripts/bseed_incident_collect.py \
  --ssh-host ha \
  --output-dir /path/to/private-incident-dump \
  --ieee 0xa4c1380000000001 --ieee 0xa4c1380000000002
```

Outputs written strictly outside the Git checkout:

- `raw_replies.json` — raw `0xFF14` / `0xFF15` replies per IEEE for auditability and resume
- `events.jsonl` — normalized, deduplicated records with same-boot UTC anchor enrichment
- `incident_report.md` — cross-socket correlation separating local anomaly leads, shared supply disturbances, controlled vs. unscheduled reboots, command-driven transitions, and explicit coverage/clock gaps

---

## Honest Attribution Boundaries

- **Sampled BL0937/HLW8012 telemetry cannot prove a sub-cycle short circuit.** The meter counts pulses over 5 s windows (with 1 s partial CF active-power checks). `METER_SATURATED` logs raw pulse counts above `30,000`, and `PROTECTION_TRIP` logs overload/peak trips, but neither proves an instantaneous dead short or a specific downstream appliance fault without electrical inspection.
- **Unanchored boots remain unanchored.** If a boot never received a valid ZCL Time sync (`TIME_ANCHOR`), its records retain `uptime_ds` relative to that boot and `utc_iso: null`; neither firmware nor the collector fabricates wall-clock timestamps across reboot boundaries.
- **Unscheduled reset != proven mains outage.** Without a `CONTROLLED_REBOOT` marker on the prior boot, a new `BOOT` record is classified honestly as `unscheduled_power_or_watchdog_reset`—a single socket could be a watchdog or brownout, whereas multiple sockets resetting together within a tight UTC window is reported as a shared supply disturbance lead.
- **Unreachable sockets are coverage gaps, never culprits.** Offline or unsupported sockets are listed explicitly in the report's coverage gaps section.
