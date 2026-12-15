# BSEED PM autonomous incident recorder

The reviewed candidates for `b28wrpvx / TS011F-BS-PM` are Router `1.2.5-bseedr28` and mains Client `1.2.5-bseedcli31`, both at `0x1205302A`. They remain private candidates pending hardware acceptance. The recorder requires both `BSEED_PM_B28WRPVX` and `BSEED_INCIDENT_JOURNAL`. Non-PM sockets and wall switches are outside its scope.

## What seven days means

Critical records and 12-hour summaries take priority over individual relay transitions. The socket records locally while Zigbee or the coordinator is unavailable. A hard trip drives the relay GPIO off before diagnostic writes, including when a CF1 rejection occurs in the same sample. GPIO state describes the commanded drive. Contact position and the electrical cause require independent evidence.

| Pool | APP items | Capacity | Records retained across whole-page rotation |
| --- | --- | ---: | ---: |
| Critical, including summaries and clock anchors | 81–90 | 60 | at least 54 |
| Relay transitions and denied commands | 91–94 | 24 | at least 18 |

These bounds assume successful storage and intact pages. One pool cannot evict the other. The [seven-day fixture](../tests/test_bseed_incident_journal.py) budgets 28 critical records, 14 summaries, seven anchors, one boot and four extra changes. It adds 24 hourly transitions per day and a burst of 50 toggles. Multiple records can describe one incident. Additional reboots, clock corrections or repeated faults can shorten coverage. Summary windows restart at boot.

## Persistence and failure modes

The 14 pages use 2,128 bytes of payload. A 64-byte metadata item at ID 80 brings the journal to 2,192 bytes before SDK overhead. The [compaction fixture](../tests/incident_storage/compaction.c) uses two 4 KiB sectors, including settings, energy, calibration, legacy items and four 16-byte reserves. Its seven-day simulation limits total erases across both sectors to 150 for that synthetic workload. It does not predict installed flash lifetime.

The [PM SDK patch](../helper_scripts/patch_telink_router_runtime.py) checks module, sector number and header CRC before recovering interrupted promotion from `0xFAFA` to `0x7A7A`, including `0xFA7A` and `0x7AFA`. The [host harness](../tests/test_bseed_incident_storage.py) models selected cuts and a second interruption during recovery. Actual brownout behavior still needs hardware evidence.

- Boot, reboot intent, time anchor, trip, lockout, rearm, config change and summary request immediate page writes. Other critical events flush on page fill or once two seconds have elapsed since the previous attempt. Boot, reboot intent, trip, lockout and anchor also checkpoint metadata after a successful page write. After a failed page write, later writes wait two seconds before retrying, except trip, lockout and controlled reboot, which retry at once.
- Transition writes normally use a ten-second interval. Repeated matches within 30 seconds can coalesce. A rapid burst on a full page retains the latest event and combined count. A controlled reboot also requests a flush. Diagnostic failures do not override the energy checkpoint decision.
- Dirty RAM can be lost on abrupt reset. A failed page write sets the fault flag and delays retries. If a full dirty page cannot advance, the skipped event leaves a sequence gap. Recovery uses the newest valid tail when metadata is missing or behind. Counters may lag. A 16-bit boot ID wraps to one.
- Record timestamps use deciseconds per boot. Each valid clock anchor applies forward until the next correction. Events before the first anchor are estimated backward within the same boot. Unanchored boots retain relative time only.

## Binary Storage & Wire Schema (v1)

All multi-byte integers are little-endian. See [incident_journal.h](../src/base_components/incident_journal.h) and [incident_journal.c](../src/base_components/incident_journal.c).

### Record Format (24 bytes)

| Offset | Type | Field | Meaning |
| ---: | --- | --- | --- |
| `0..3` | `uint32_t` | `seq` | Monotonic sequence number across boots (starts at 1) |
| `4..7` | `uint32_t` | `uptime_ds` | Monotonic deciseconds since current boot (0.1 s resolution; rollover-safe across 49.71 days) |
| `8..9` | `uint16_t` | `boot_id` | Persisted boot counter, wrapping to one |
| `10` | `uint8_t` | `type` | Event type (`1..31` = CRIT pool, `32..63` = TRANS pool) |
| `11` | `uint8_t` | `flags` | Bit 0 `CLOCK_VALID`, 1 `METER_VALID`, 2 `V_STALE`, 3 `I_STALE`, 4 `COALESCED`, 5 `JOINED`, 6 `IS_ROUTER`, 7 `POOL_TRANS` |
| `12` | `uint8_t` | `origin` | Channel mask for type 10 (CF=1, CF1=2), otherwise source (`local_button`, `zigbee_direct`, `zigbee_level`, `schedule`, `protection`, `boot_restore`, `zigbee_attr`, `meter`, `system`) |
| `13` | `uint8_t` | `relay_state` | Bit 0 logical ON, 1 relay drive ON, 2 protection latched, 3 requested ON, 4..5 `physical_relay_mode` |
| `14..15` | `uint16_t` | `voltage_cv` | RMS voltage snapshot in centivolts (0.01 V) |
| `16..17` | `uint16_t` | `current_ma` | RMS current snapshot in milliamps (1 mA) |
| `18..19` | `int16_t` | `power_w` | Active power snapshot in watts (1 W) |
| `20..23` | `uint32_t` | `aux` | Event-specific payload (e.g. alarm/retry/limit, raw rejected pulses, UTC anchor, 12h min/max V & max W) |

### Event Types

- **CRIT pool (`1..14`):** `1=boot`, `2=controlled_reboot`, `3=time_anchor`, `4=protection_alarm`, `5=protection_trip`, `6=protection_rearm`, `7=protection_lockout`, `8=voltage_anomaly`, `9=meter_stall`, `10=meter_saturated`, `11=unexpected_current`, `12=config_changed`, `13=summary_12h`, `14=storage_fault`.
- **TRANS pool (`32..33`):** `32=relay_transition`, `33=command_denied`.

For a trip the low byte gives the alarm, followed by the retry count and a 16-bit threshold. Power limits use watts and current limits use milliamps. A peak uses the triggering hard limit, preferring power when both exceed their limits. A trip that enters lockout stores the `locked_out` alarm but keeps the threshold that caused it. Builds before this change stored zero there. Trip watts may reflect a partial sample window. For type 10 with both channels rejected, the count refers to CF. Summary voltage bytes use two-volt steps capped at 510 V. Event counts saturate at 255. Storage faults are reported through metadata.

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

Full collection requires the optional [incident extension](../zigbee2mqtt/extensions/bseed_incident.js) on Zigbee2MQTT with the default base topic. Installing the extension or converter is a separate live-service change. The converter alone supplies the exposed summary. No deployment is implied by a source merge.

The collector serializes requests by IEEE. The extension checks model, manufacturer and the live endpoint-1 build, then awaits each ZCL transaction. Only a six-byte cursor may be written. Unique request IDs and nonretained responses bind each reply to its request. Run only one collector per network because other clients can overwrite a device’s volatile cursor.

Use a new empty directory outside all Git checkouts. Pin each target with `--ieee` or omit the option to scan matching PM sockets. The following example assumes separately authorized diagnostics.

```bash
python3 helper_scripts/bseed_incident_collect.py --ieee "$SOCKET_IEEE" --output-dir "$PRIVATE_DUMP"
```

- `raw_replies.json` and `events.jsonl` are checkpointed after each decoded page. Resume into a new directory with `--resume /private/previous/events.jsonl` and the same pool. Keep the original raw replies. Start fresh after a reset of storage or a boot counter wrap.
- `incident_report.md` summarizes available evidence and gaps. Collection stops at the initial metadata sequence boundary. Events can still be overwritten or coalesced during retrieval. Inspect gap and wrap flags even when the command succeeds.
- `--metadata-only` avoids cursor writes. `--pool crit` and `--pool trans` intentionally omit the other pool. A missing, unsupported, unreachable or partial target produces a nonzero exit after the remaining targets are processed.

## Honest Attribution Boundaries

- **Sampled BL0937/HLW8012 telemetry cannot prove a sub-cycle short circuit.** The meter counts pulses over 5 s windows (with 1 s partial CF active-power checks). `METER_SATURATED` logs raw pulse counts above `30,000`, and `PROTECTION_TRIP` logs overload/peak trips, but neither proves an instantaneous dead short or a specific downstream appliance fault without electrical inspection.
- **Unanchored boots remain unanchored.** If a boot never received a valid ZCL Time sync (`TIME_ANCHOR`), its records retain `uptime_ds` relative to that boot and `utc_iso: null`; neither firmware nor the collector fabricates wall-clock timestamps across reboot boundaries.
- A controlled marker or the current boot’s controlled flag supports software reboot attribution. Otherwise the collector reports `boot_cause_unconfirmed`. A cluster of anchored boots or voltage alarm onsets within 120 seconds across distinct sockets is a lead only.
- **Unreachable sockets are coverage gaps, never culprits.** Offline or unsupported sockets are listed explicitly in the report's coverage gaps section.
