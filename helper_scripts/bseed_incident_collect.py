#!/usr/bin/env python3
"""Serial, IEEE-pinned BSEED PM 7-day incident journal collector and correlator.

Read-only diagnostic collector for Basic 0xFF14 (meta summary) and Basic 0xFF15
(idempotent cursor-paginated binary records). Never clears device logs and never
mutates relay state, protection thresholds, startup/physical modes, or config.
Refuses to write household/device outputs inside this public repository.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
import re
import secrets
import shlex
import struct
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "helper_scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "helper_scripts"))

ZIGBEE_EPOCH_UNIX = 946684800  # 2000-01-01T00:00:00Z
SCHEMA_VERSION = 1
ATTR_META = 0xFF14
ATTR_PAGE = 0xFF15

POOL_IDS = {"all": 0, "crit": 1, "trans": 2}
POOL_NAMES = {v: k for k, v in POOL_IDS.items()}

TYPE_NAMES = {
    1: "boot",
    2: "controlled_reboot",
    3: "time_anchor",
    4: "protection_alarm",
    5: "protection_trip",
    6: "protection_rearm",
    7: "protection_lockout",
    8: "voltage_anomaly",
    9: "meter_stall",
    10: "meter_saturated",
    11: "unexpected_current",
    12: "config_changed",
    13: "summary_12h",
    14: "storage_fault",
    32: "relay_transition",
    33: "command_denied",
}

ORIGIN_NAMES = {
    0: "unknown",
    1: "local_button",
    2: "zigbee_direct",
    3: "zigbee_level",
    4: "schedule",
    5: "protection",
    6: "boot_restore",
    7: "zigbee_attr",
    8: "meter",
    9: "system",
}

REBOOT_INTENT_NAMES = {
    0: "unknown",
    1: "generic",
    2: "ota_apply",
    3: "rescue",
    4: "role_change",
    5: "config_commit",
    6: "network_reset",
}

ALARM_NAMES = {
    0: "none",
    1: "power",
    2: "current",
    3: "peak",
    4: "voltage_high",
    5: "voltage_low",
    6: "locked_out",
}

PHYS_MODE_NAMES = {0: "follow_state", 1: "always_on", 2: "always_off"}
IEEE_RE = re.compile(r"^0x[0-9a-fA-F]{16}$")
SUPPORTED_BUILD_RE = re.compile(r"^1\.2\.5-bseed(r|cli)(\d+)$")
MIN_INCIDENT_BUILD = {"r": 27, "cli": 30}


class ProtocolError(ValueError):
    """Raised when a binary 0xFF14/0xFF15 payload fails schema or CRC checks."""


def crc16_ccitt(data: bytes, init: int = 0xFFFF) -> int:
    crc = init & 0xFFFF
    for byte in data:
        crc ^= (byte << 8) & 0xFFFF
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else (crc << 1) & 0xFFFF
    return crc


def supports_incident_journal(build_id: Optional[str]) -> bool:
    match = SUPPORTED_BUILD_RE.match(build_id or "")
    return bool(match) and int(match.group(2)) >= MIN_INCIDENT_BUILD[match.group(1)]


def _coerce_bytes(raw: Any) -> bytes:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    if isinstance(raw, dict) and raw.get("type") == "Buffer" and isinstance(raw.get("data"), list):
        raw = raw["data"]
    if isinstance(raw, list):
        if any(type(x) is not int or not 0 <= x <= 255 for x in raw):
            raise ProtocolError("Invalid octet")
        return bytes(raw)
    if isinstance(raw, str):
        cleaned = raw.strip().replace(" ", "")
        if cleaned.startswith(("0x", "0X")):
            cleaned = cleaned[2:]
        return bytes.fromhex(cleaned)
    raise ProtocolError(f"Unsupported octet-string representation: {type(raw).__name__}")


def _decode_aux(type_name: str, origin_id: int, aux: int) -> Dict[str, Any]:
    if type_name == "boot":
        intent = aux & 0xFF
        return {
            "reset_or_intent": REBOOT_INTENT_NAMES.get(intent, f"code_{intent}"),
            "sub_reason": (aux >> 8) & 0xFF,
            "startup_mode": (aux >> 16) & 0xFF,
            "phys_mode": PHYS_MODE_NAMES.get((aux >> 24) & 0xFF, f"mode_{(aux >> 24) & 0xFF}"),
        }
    if type_name == "controlled_reboot":
        intent = aux & 0xFF
        return {
            "intent": REBOOT_INTENT_NAMES.get(intent, f"code_{intent}"),
            "sub_reason": (aux >> 8) & 0xFF,
        }
    if type_name == "time_anchor":
        unix_ts = ZIGBEE_EPOCH_UNIX + aux
        return {
            "utc_zb2000": aux,
            "utc_iso": dt.datetime.fromtimestamp(unix_ts, tz=dt.timezone.utc).isoformat(),
        }
    if type_name in ("protection_trip", "protection_lockout", "protection_alarm"):
        alarm = aux & 0xFF
        return {
            "alarm": ALARM_NAMES.get(alarm, f"alarm_{alarm}"),
            "retry_count": (aux >> 8) & 0xFF,
            "limit_value": (aux >> 16) & 0xFFFF,
        }
    if type_name == "protection_rearm":
        return {"retry_count": aux & 0xFF, "reconnect_delay_s": (aux >> 8) & 0xFFFF}
    if type_name == "voltage_anomaly":
        alarm = aux & 0xFF
        prev = (aux >> 8) & 0xFF
        return {
            "alarm": ALARM_NAMES.get(alarm, f"alarm_{alarm}"),
            "prev_alarm": ALARM_NAMES.get(prev, f"alarm_{prev}"),
            "threshold_v": round(((aux >> 16) & 0xFFFF) / 100.0, 2),
        }
    if type_name == "meter_saturated":
        channels = []
        if origin_id & 1:
            channels.append("CF")
        if origin_id & 2:
            channels.append("CF1")
        return {"channels": channels or ["unknown"], "raw_rejected_pulses": aux}
    if type_name == "meter_stall":
        return {"state": "recovered" if aux else "stalled"}
    if type_name == "unexpected_current":
        return {"consecutive_samples": aux}
    if type_name == "config_changed":
        return {
            "cluster_tag": (aux >> 24) & 0xFF,
            "attr_lo": (aux >> 16) & 0xFF,
            "value_lo16": aux & 0xFFFF,
        }
    if type_name == "summary_12h":
        return {
            "min_voltage_v_approx": (aux & 0xFF) * 2,
            "max_voltage_v_approx": ((aux >> 8) & 0xFF) * 2,
            "crit_events_12h": (aux >> 16) & 0xFF,
            "trans_events_12h": (aux >> 24) & 0xFF,
        }
    if type_name in ("relay_transition", "command_denied"):
        return {"coalesced_repeats": aux & 0xFFFF}
    return {"raw": aux}


def decode_record(raw: bytes) -> Dict[str, Any]:
    if len(raw) != 24:
        raise ProtocolError(f"Expected 24-byte record, got {len(raw)}")
    seq, uptime_ds, boot_id, rtype, rflags, origin, rstate, v_cv, i_ma, p_w, aux = struct.unpack(
        "<IIHBBBBHHhI", raw
    )
    type_name = TYPE_NAMES.get(rtype, f"type_{rtype}")
    origin_name = "meter" if type_name == "meter_saturated" else ORIGIN_NAMES.get(origin, f"origin_{origin}")
    return {
        "seq": seq,
        "uptime_ds": uptime_ds,
        "uptime_s": round(uptime_ds / 10.0, 1),
        "boot_id": boot_id,
        "type_id": rtype,
        "type": type_name,
        "pool": "trans" if (rflags & 0x80) else "crit",
        "flags_raw": rflags,
        "flags": {
            "clock_valid": bool(rflags & 0x01),
            "meter_valid": bool(rflags & 0x02),
            "v_stale": bool(rflags & 0x04),
            "i_stale": bool(rflags & 0x08),
            "coalesced": bool(rflags & 0x10),
            "joined": bool(rflags & 0x20),
            "is_router": bool(rflags & 0x40),
        },
        "origin_id": origin,
        "origin": origin_name,
        "relay_state_raw": rstate,
        "relay": {
            "logical_on": bool(rstate & 0x01),
            "physical_on": bool(rstate & 0x02),
            "protection_latched": bool(rstate & 0x04),
            "requested_on": bool(rstate & 0x08),
            "physical_mode": PHYS_MODE_NAMES.get((rstate >> 4) & 0x03, "unknown"),
        },
        "voltage_v": round(v_cv / 100.0, 2),
        "current_a": round(i_ma / 1000.0, 3),
        "power_w": p_w,
        "aux": aux,
        "aux_decoded": _decode_aux(type_name, origin, aux),
    }


def decode_meta_0xff14(raw: Any) -> Dict[str, Any]:
    buf = _coerce_bytes(raw)
    if len(buf) != 48:
        raise ProtocolError(f"0xFF14 length mismatch: {len(buf)} != 48")
    schema, flags, boot_epoch, next_seq, oldest_seq = struct.unpack_from("<BBHII", buf, 0)
    if schema != SCHEMA_VERSION:
        raise ProtocolError(f"Unsupported 0xFF14 schema: {schema}")
    crit_cnt, crit_cap, trans_cnt, trans_cap = struct.unpack_from("<BBBB", buf, 12)
    crit_over, trans_over, torn_cnt, coalesced = struct.unpack_from("<HHHH", buf, 16)
    if (crit_cap, trans_cap) != (60, 24) or crit_cnt > crit_cap or trans_cnt > trans_cap or not next_seq:
        raise ProtocolError("Invalid journal bounds")
    has_last = bool(flags & 0x80)
    return {
        "schema": schema,
        "flags_raw": flags,
        "flags": {
            "clock_valid": bool(flags & 0x01),
            "crit_wrapped": bool(flags & 0x02),
            "trans_wrapped": bool(flags & 0x04),
            "torn_seen": bool(flags & 0x08),
            "time_jump": bool(flags & 0x10),
            "nv_fault": bool(flags & 0x20),
            "last_boot_controlled": bool(flags & 0x40),
            "has_last_critical": has_last,
        },
        "boot_epoch": boot_epoch,
        "next_seq": next_seq,
        "oldest_seq": oldest_seq,
        "crit_count": crit_cnt,
        "crit_capacity": crit_cap,
        "trans_count": trans_cnt,
        "trans_capacity": trans_cap,
        "crit_overwritten": crit_over,
        "trans_overwritten": trans_over,
        "torn_count": torn_cnt,
        "coalesced_total": coalesced,
        "last_critical": decode_record(buf[24:48]) if has_last else None,
    }


def encode_cursor_0xff15(start_seq: int = 0, pool: str = "all", version: int = SCHEMA_VERSION) -> bytes:
    if pool not in POOL_IDS:
        raise ValueError(f"Invalid pool: {pool}")
    if not (0 <= start_seq <= 0xFFFFFFFF):
        raise ValueError(f"Invalid start_seq: {start_seq}")
    return struct.pack("<BBI", version & 0xFF, POOL_IDS[pool], start_seq)


def decode_page_0xff15(raw: Any) -> Dict[str, Any]:
    buf = _coerce_bytes(raw)
    if len(buf) < 10:
        raise ProtocolError(f"0xFF15 payload too short: {len(buf)} < 10")
    schema, flags, count, pool_id, next_cursor = struct.unpack_from("<BBBBI", buf, 0)
    if schema != SCHEMA_VERSION:
        raise ProtocolError(f"Unsupported 0xFF15 schema: {schema}")
    if count > 2:
        raise ProtocolError(f"Invalid 0xFF15 record count: {count}")
    expected_len = 8 + count * 24 + 2
    if len(buf) != expected_len:
        raise ProtocolError(f"0xFF15 length mismatch: got {len(buf)}, expected {expected_len}")
    expected_crc = crc16_ccitt(buf[:-2])
    actual_crc = struct.unpack_from("<H", buf, expected_len - 2)[0]
    if actual_crc != expected_crc:
        raise ProtocolError(f"0xFF15 CRC mismatch: got 0x{actual_crc:04x}, expected 0x{expected_crc:04x}")
    records = [decode_record(buf[8 + i * 24 : 8 + (i + 1) * 24]) for i in range(count)]
    return {
        "schema": schema,
        "flags_raw": flags,
        "more": bool(flags & 0x01),
        "gap": bool(flags & 0x02),
        "invalid_cursor": bool(flags & 0x04),
        "clock_valid": bool(flags & 0x08),
        "count": count,
        "pool_filter": POOL_NAMES.get(pool_id, f"pool_{pool_id}"),
        "next_cursor_seq": next_cursor,
        "records": records,
    }


def apply_time_anchors(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Reconstruct UTC timestamps ONLY from real same-boot time_anchor records.

    Never fabricates wall-clock timestamps for unanchored boots.
    """
    anchors_by_boot: Dict[int, List[Tuple[int, int]]] = {}
    for rec in records:
        if rec["type"] == "time_anchor" and rec["aux"] > 0:
            anchors_by_boot.setdefault(rec["boot_id"], []).append((rec["uptime_ds"], rec["aux"]))
    for boot_anchors in anchors_by_boot.values():
        boot_anchors.sort(key=lambda item: item[0])

    enriched: List[Dict[str, Any]] = []
    for rec in records:
        item = dict(rec)
        boot_anchors = anchors_by_boot.get(rec["boot_id"])
        if boot_anchors:
            # A later clock correction must not move earlier events.
            anchor_ds, anchor_utc = next(
                (a for a in reversed(boot_anchors) if a[0] <= rec["uptime_ds"]), boot_anchors[0])
            delta_s = (rec["uptime_ds"] - anchor_ds) / 10.0
            unix_ts = ZIGBEE_EPOCH_UNIX + anchor_utc + delta_s
            item["utc_unix"] = round(unix_ts, 1)
            item["utc_iso"] = dt.datetime.fromtimestamp(unix_ts, tz=dt.timezone.utc).isoformat()
            item["time_source"] = "same_boot_anchor"
        else:
            item["utc_unix"] = None
            item["utc_iso"] = None
            item["time_source"] = "relative_uptime_only"
        enriched.append(item)
    return enriched


def collect_device_pages(
    *,
    ieee: str,
    friendly_name: str,
    build_id: str,
    read_meta_fn: Callable[[], Any],
    read_page_fn: Callable[[bytes], Any],
    metadata_only: bool = False,
    pool: str = "all",
    start_seq: int = 0,
    max_pages: int = 50,
    retries: int = 2,
    checkpoint: Optional[Callable[[Dict[str, Any]], None]] = None,
    existing_records: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run bounded, resumable, idempotent collection for a single pinned socket."""
    if pool not in POOL_IDS or not 0 <= start_seq <= 0xFFFFFFFF or not 1 <= max_pages <= 100 or not 0 <= retries <= 5:
        raise ValueError("Invalid collection bounds")
    if not IEEE_RE.fullmatch(ieee):
        raise ValueError(f"Exact 64-bit IEEE required, got: {ieee}")
    result: Dict[str, Any] = {
        "ieee": ieee.lower(),
        "friendly_name": friendly_name,
        "software_build_id": build_id,
        "collected_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "status": "ok",
        "metadata_only": metadata_only,
        "pool": pool,
        "start_seq": start_seq,
        "meta": None,
        "raw_meta_hex": None,
        "raw_pages": [],
        "gaps_observed": [],
        "records": [],
        "errors": [],
    }
    if not supports_incident_journal(build_id):
        result["status"] = "unsupported_build"
        return result

    def _retry(fn, label):
        last_err = None
        for attempt in range(retries + 1):
            try:
                return fn()
            except Exception as err:  # noqa: BLE001
                last_err = type(err).__name__
                if attempt < retries:
                    time.sleep(0.1)
        raise RuntimeError(f"{label} failed after {retries + 1} attempts: {last_err}")

    try:
        raw_meta = _retry(read_meta_fn, "read 0xFF14")
        meta_bytes = _coerce_bytes(raw_meta)
        result["raw_meta_hex"] = meta_bytes.hex()
        result["meta"] = decode_meta_0xff14(meta_bytes)
    except Exception as err:  # noqa: BLE001
        result["status"] = "unreachable"
        result["errors"].append(str(err))
        result["records"] = list(existing_records or ())  # keep what a resumed run already has
        return result

    if metadata_only:
        return result

    horizon = result["meta"]["next_seq"]
    by_seq: Dict[int, Dict[str, Any]] = {}
    for rec in existing_records or ():
        if (rec.get("ieee") != ieee.lower() or rec.get("collection_pool", "all") != pool
                or not 0 < rec["seq"] < horizon or rec["boot_id"] > result["meta"]["boot_epoch"]):
            result["status"] = "partial"
            result["errors"].append("Resume identity or sequence changed. Start a fresh collection.")
            return result
        by_seq[rec["seq"]] = rec

    if pool == "all" and by_seq and not start_seq:
        prior = sorted(by_seq)
        for previous, following in zip(prior, prior[1:]):
            if following != previous + 1:
                result["gaps_observed"].append({
                    "requested_seq": previous + 1, "first_returned_seq": following, "pool": pool})
    cursor_seq = start_seq or (max(by_seq) + 1 if by_seq else 0)
    if cursor_seq > horizon:
        result["status"] = "partial"
        result["errors"].append("Cursor beyond initial journal horizon")
    expected = cursor_seq or result["meta"]["oldest_seq"] or 1
    for page_idx in range(max_pages):
        if cursor_seq >= horizon:
            break
        cursor_bytes = encode_cursor_0xff15(cursor_seq, pool=pool)
        try:
            raw_page = _retry(lambda: read_page_fn(cursor_bytes), f"read 0xFF15 page seq={cursor_seq}")
            page_bytes = _coerce_bytes(raw_page)
            page = decode_page_0xff15(page_bytes)
        except Exception as err:  # noqa: BLE001
            result["status"] = "partial"
            result["errors"].append(str(err))
            break

        result["raw_pages"].append({
            "page_index": page_idx,
            "requested_seq": cursor_seq,
            "pool": pool,
            "hex": page_bytes.hex(),
        })
        seqs = [rec["seq"] for rec in page["records"]]
        if (page["invalid_cursor"] or page["pool_filter"] != pool
                or (pool != "all" and any(r["pool"] != pool for r in page["records"]))
                or seqs != sorted(set(seqs)) or (seqs and seqs[0] < max(1, cursor_seq))
                or (page["more"] and (len(seqs) != 2 or page["next_cursor_seq"] != seqs[-1] + 1))
                or (not page["more"] and page["next_cursor_seq"])):
            result["status"] = "partial"
            result["errors"].append(f"Inconsistent page at seq={cursor_seq}")
            break
        previous_gaps = len(result["gaps_observed"])
        for rec in page["records"]:
            if rec["seq"] >= horizon:
                break
            if pool == "all" and rec["seq"] > expected:
                result["gaps_observed"].append({
                    "requested_seq": expected, "first_returned_seq": rec["seq"], "pool": pool})
            expected = rec["seq"] + 1
            by_seq[rec["seq"]] = dict(rec, ieee=ieee.lower(), friendly_name=friendly_name, collection_pool=pool)
        if page["gap"] and len(result["gaps_observed"]) == previous_gaps:
            result["gaps_observed"].append({
                "requested_seq": cursor_seq, "first_returned_seq": seqs[0] if seqs else None, "pool": pool})
        if checkpoint:
            checkpoint(dict(result, records=list(by_seq.values())))
        if not page["more"] or page["next_cursor_seq"] >= horizon:
            if pool == "all" and expected < horizon:
                result["status"] = "partial"
                result["errors"].append(f"Missing journal tail from seq={expected}")
            elif (pool != "all" and not start_seq and not existing_records
                  and len(by_seq) < result["meta"][pool + "_count"]):
                result["status"] = "partial"
                result["errors"].append("Fewer records than the initial pool count")
            break
        cursor_seq = page["next_cursor_seq"]
    else:
        result["status"] = "partial"
        result["errors"].append(f"max_pages={max_pages} reached before end of log")

    ordered = [by_seq[k] for k in sorted(by_seq)]
    result["records"] = apply_time_anchors(ordered)
    return result


def correlate_fleet_records(
    device_results: Sequence[Dict[str, Any]],
    *,
    shared_window_s: float = 120.0,
) -> Dict[str, Any]:
    """Correlate multi-socket records honestly without blaming silence or guessing cause."""
    local_anomalies = []
    voltage_events = []
    command_transitions = []
    boots = []
    coverage_gaps = []

    for dev in device_results:
        ieee = dev["ieee"]
        name = dev.get("friendly_name") or ieee
        meta = dev.get("meta")
        if dev["status"] != "ok":
            coverage_gaps.append({
                "device": name,
                "ieee": ieee,
                "kind": dev["status"],
                "detail": "; ".join(dev.get("errors") or [dev["status"]]),
            })
        if dev.get("metadata_only") or dev.get("pool", "all") != "all" or dev.get("start_seq"):
            coverage_gaps.append({"device": name, "ieee": ieee, "kind": "limited_scope",
                                  "detail": "Metadata only or restricted event range"})
        if any(r.get("utc_unix") is None for r in dev.get("records", ())):
            coverage_gaps.append({"device": name, "ieee": ieee, "kind": "unanchored_records",
                                  "detail": "Some events have relative uptime only"})
        if meta:
            flags = meta["flags"]
            if flags["crit_wrapped"] or flags["trans_wrapped"] or flags["torn_seen"] or flags["nv_fault"]:
                coverage_gaps.append({
                    "device": name,
                    "ieee": ieee,
                    "kind": "journal_integrity_or_rollover",
                    "detail": (
                        f"crit_overwritten={meta['crit_overwritten']}, "
                        f"trans_overwritten={meta['trans_overwritten']}, "
                        f"torn={meta['torn_count']}, nv_fault={flags['nv_fault']}"
                    ),
                })
            if not flags["clock_valid"] or flags["time_jump"]:
                coverage_gaps.append({
                    "device": name,
                    "ieee": ieee,
                    "kind": "clock_uncertainty",
                    "detail": f"clock_valid={flags['clock_valid']}, time_jump={flags['time_jump']}",
                })
        for gap in dev.get("gaps_observed") or ():
            coverage_gaps.append({
                "device": name,
                "ieee": ieee,
                "kind": "sequence_gap",
                "detail": f"requested seq {gap['requested_seq']} -> first returned {gap['first_returned_seq']}",
            })

        controlled_boots: Dict[int, Dict[str, Any]] = {}
        for rec in dev.get("records") or ():
            rtype = rec["type"]
            entry = {
                "device": name,
                "ieee": ieee,
                "seq": rec["seq"],
                "boot_id": rec["boot_id"],
                "uptime_s": rec["uptime_s"],
                "utc_unix": rec.get("utc_unix"),
                "utc_iso": rec.get("utc_iso"),
                "time_source": rec.get("time_source", "relative_uptime_only"),
                "type": rtype,
                "origin": rec["origin"],
                "voltage_v": rec["voltage_v"],
                "current_a": rec["current_a"],
                "power_w": rec["power_w"],
                "aux_decoded": rec["aux_decoded"],
                "relay": rec["relay"],
                "flags": rec["flags"],
            }
            if rtype == "controlled_reboot":
                controlled_boots[rec["boot_id"]] = entry
            elif rtype == "boot":
                prev_ctrl = controlled_boots.get(rec["boot_id"] - 1)
                entry["classification"] = (
                    "controlled_software_reboot"
                    if prev_ctrl is not None or (meta and rec["boot_id"] == meta["boot_epoch"]
                                                 and meta["flags"]["last_boot_controlled"])
                    else "boot_cause_unconfirmed"
                )
                boots.append(entry)
            elif rtype in ("protection_trip", "protection_lockout", "protection_alarm",
                           "meter_saturated", "unexpected_current"):
                local_anomalies.append(entry)
            elif rtype == "voltage_anomaly" and rec["aux_decoded"]["alarm"] in ("voltage_high", "voltage_low"):
                voltage_events.append(entry)
            elif rtype in ("relay_transition", "command_denied"):
                command_transitions.append(entry)

    # Identify shared supply disturbances across >=2 devices with anchored UTC timestamps.
    shared_disturbances = []
    anchored_candidates = [
        ev for ev in (voltage_events + [b for b in boots if b["classification"] == "boot_cause_unconfirmed"])
        if ev["utc_unix"] is not None
    ]
    anchored_candidates.sort(key=lambda e: e["utc_unix"])
    used_indices = set()
    for i, base in enumerate(anchored_candidates):
        if i in used_indices:
            continue
        cluster = [base]
        devices_in_cluster = {base["ieee"]}
        for j in range(i + 1, len(anchored_candidates)):
            other = anchored_candidates[j]
            if other["utc_unix"] - base["utc_unix"] <= shared_window_s:
                cluster.append(other)
                devices_in_cluster.add(other["ieee"])
            else:
                break
        if len(devices_in_cluster) >= 2:
            used_indices.update(range(i, i + len(cluster)))
            shared_disturbances.append({
                "window_start_utc": cluster[0]["utc_iso"],
                "window_end_utc": cluster[-1]["utc_iso"],
                "device_count": len(devices_in_cluster),
                "events": cluster,
            })

    local_anomalies.sort(key=lambda e: (e["utc_unix"] is None, e["utc_unix"] or 0.0, e["boot_id"], e["uptime_s"]))
    return {
        "local_anomalies": local_anomalies,
        "shared_disturbances": shared_disturbances,
        "command_transitions": command_transitions,
        "boots": boots,
        "coverage_gaps": coverage_gaps,
    }


def render_markdown_report(
    device_results: Sequence[Dict[str, Any]],
    correlation: Dict[str, Any],
) -> str:
    lines = [
        "# BSEED PM Incident Journal Correlation Report",
        "",
        "Generated from available journal data (`0xFF14`/`0xFF15`). "
        "Telemetry and software events do not prove physical fault physics without independent bench or breaker evidence.",
        "",
        "## Fleet collection coverage",
        "",
        "| Device | IEEE | Build | Status | Boot epoch | Crit | Trans | Clock |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for dev in device_results:
        m = dev.get("meta")
        lines.append(
            f"| {dev.get('friendly_name') or dev['ieee']} | `{dev['ieee']}` | "
            f"`{dev.get('software_build_id') or 'unknown'}` | {dev['status']} | "
            f"{m['boot_epoch'] if m else '-'} | "
            f"{m['crit_count'] if m else '-'} | "
            f"{m['trans_count'] if m else '-'} | "
            f"{'synced' if (m and m['flags']['clock_valid']) else 'unanchored'} |"
        )

    lines += ["", "## Local anomaly leads", ""]
    if correlation["local_anomalies"]:
        for ev in correlation["local_anomalies"]:
            flags = ev["flags"]
            quality = [label for key, label in (("v_stale", "stale voltage"), ("i_stale", "stale current"),
                                                 ("coalesced", "coalesced")) if flags[key]]
            if not flags["meter_valid"]:
                quality.append("invalid meter sample")
            note = f" ({', '.join(quality)})" if quality else ""
            ts = ev["utc_iso"] or f"boot={ev['boot_id']} +{ev['uptime_s']}s (unanchored)"
            lines.append(
                f"- **{ev['device']}** (`{ev['ieee']}`) seq #{ev['seq']} at `{ts}`: "
                f"`{ev['type']}` ({ev['origin']}) — {ev['voltage_v']}V, {ev['current_a']}A, "
                f"{ev['power_w']}W{note}, detail={json.dumps(ev['aux_decoded'], sort_keys=True)}"
            )
    else:
        lines.append("- No local anomaly found in the records retrieved.")

    lines += ["", "## Shared supply / multi-socket disturbances", ""]
    if correlation["shared_disturbances"]:
        for grp in correlation["shared_disturbances"]:
            names = sorted({e["device"] for e in grp["events"]})
            lines.append(
                f"- **{grp['device_count']} sockets** between `{grp['window_start_utc']}` and "
                f"`{grp['window_end_utc']}` ({', '.join(names)}):"
            )
            for ev in grp["events"]:
                lines.append(f"  - {ev['device']}: `{ev['type']}` ({ev.get('classification', ev['origin'])})")
    else:
        lines.append("- No anchored multi-socket disturbance cluster identified.")

    lines += ["", "## Reboot attribution", ""]
    if correlation["boots"]:
        for ev in correlation["boots"]:
            ts = ev["utc_iso"] or f"boot={ev['boot_id']} +{ev['uptime_s']}s (unanchored)"
            lines.append(
                f"- **{ev['device']}** boot #{ev['boot_id']} at `{ts}`: "
                f"`{ev['classification']}` ({json.dumps(ev['aux_decoded'], sort_keys=True)})"
            )
    else:
        lines.append("- No boot records retrieved.")

    lines += ["", "## Relay commands and transitions", ""]
    if correlation["command_transitions"]:
        for ev in correlation["command_transitions"][-40:]:
            ts = ev["utc_iso"] or f"boot={ev['boot_id']} +{ev['uptime_s']}s (unanchored)"
            lines.append(
                f"- **{ev['device']}** seq #{ev['seq']} at `{ts}`: `{ev['type']}` via `{ev['origin']}` "
                f"(logical={ev['relay']['logical_on']}, drive={ev['relay']['physical_on']}, "
                f"latched={ev['relay']['protection_latched']})"
            )
    else:
        lines.append("- No relay transitions retrieved.")

    lines += ["", "## Coverage gaps and uncertainty", ""]
    if correlation["coverage_gaps"]:
        for gap in correlation["coverage_gaps"]:
            lines.append(f"- **{gap['device']}** (`{gap['ieee']}`) [{gap['kind']}]: {gap['detail']}")
    else:
        lines.append("- No gaps, rollovers, or unreachable targets reported.")
    return "\n".join(lines) + "\n"


def _mqtt_request(host, user, password, broker, ieee, build, cursor=None):
    """Match one nonretained response from the transaction-aware Z2M extension."""
    import ha_mqtt

    request_id = secrets.token_hex(16)
    expected = {"request_id": request_id, "ieee": ieee, "build": build,
                "cursor": cursor.hex() if cursor is not None else None}
    payload = json.dumps(dict(expected, issued_at=time.time()), separators=(",", ":"))
    auth = ["-h", broker, "-u", user, "-P", password]
    sub = shlex.join(["mosquitto_sub", *auth, "-R", "-C", "1", "-W", "30",
                      "-t", "zigbee2mqtt/bridge/response/bseed/incident/" + request_id])
    pub = shlex.join(["mosquitto_pub", *auth, "-q", "1",
                      "-t", "zigbee2mqtt/bridge/request/bseed/incident", "-m", payload])
    raw = ha_mqtt.ssh(host, f"{sub} & pid=$!; sleep 1; {pub}; wait $pid", timeout=40)
    reply = json.loads(raw)
    if (not isinstance(reply, dict) or reply.get("passed") is not True or reply.get("endpoint") != 1
            or any(k not in reply or reply[k] != v for k, v in expected.items())):
        raise ProtocolError("Unconfirmed incident transaction")
    return bytes.fromhex(reply["hex"])


def _validate_private_output_dir(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    if resolved.is_relative_to(ROOT) or any((d / ".git").exists() for d in (resolved, *resolved.parents)):
        raise ValueError("Refusing to write private fleet incident output inside the public repository")
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def _load_resume_jsonl(path: Optional[Path]) -> Dict[str, List[Dict[str, Any]]]:
    by_ieee: Dict[str, List[Dict[str, Any]]] = {}
    if not path or not path.is_file():
        return by_ieee
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rec = json.loads(line)
        ieee = str(rec.get("ieee", "")).lower()
        if ieee:
            by_ieee.setdefault(ieee, []).append(rec)
    return by_ieee


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ssh-host", default="ha")
    parser.add_argument("--config", default="/homeassistant/zigbee2mqtt/configuration.yaml")
    parser.add_argument("--ieee", action="append", default=[],
                        help="Pin one or more exact IEEE addresses (0x...); default scans all TS011F-BS-PM sockets")
    parser.add_argument("--output-dir", required=True, type=Path,
                        help="Private directory outside the repository for raw_replies.json, events.jsonl, and incident_report.md")
    parser.add_argument("--metadata-only", action="store_true",
                        help="Read Basic 0xFF14 summary only without paginating 0xFF15")
    parser.add_argument("--pool", choices=tuple(POOL_IDS), default="all")
    parser.add_argument("--start-seq", type=int, default=0)
    parser.add_argument("--max-pages", type=int, default=50)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--resume", type=Path, default=None,
                        help="Optional existing events.jsonl to resume and deduplicate from")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    import ha_mqtt

    args = build_parser().parse_args(argv)
    out_dir = _validate_private_output_dir(args.output_dir)
    for ieee in args.ieee:
        if not IEEE_RE.match(ieee):
            raise ValueError(f"Invalid --ieee address: {ieee}")

    if args.ssh_host.startswith("-") or not 1 <= args.max_pages <= 100 or not 0 <= args.retries <= 5:
        raise ValueError("Invalid host or retry bounds")
    if not 0 <= args.start_seq <= 0xFFFFFFFF:
        raise ValueError("Invalid start sequence")
    if any(out_dir.iterdir()):
        raise ValueError("Use a new empty private directory to preserve previous evidence")
    if args.resume and not args.resume.is_file():
        raise ValueError("Missing resume JSONL")
    user, password, broker = ha_mqtt.mqtt_credentials(args.ssh_host, shlex.quote(args.config))
    devices = ha_mqtt.bridge_devices(args.ssh_host, *map(shlex.quote, (user, password, broker)))
    pinned = {x.lower() for x in args.ieee}
    targets = []
    for dev in devices:
        dev_ieee = str(dev.get("ieee_address") or "").lower()
        if pinned:
            if dev_ieee in pinned:
                targets.append(dev)
        elif dev.get("model_id") == "TS011F-BS-PM" and dev.get("manufacturer") == "b28wrpvx":
            targets.append(dev)

    if pinned:
        missing = sorted(pinned - {str(d.get("ieee_address") or "").lower() for d in targets})
        targets.extend({"ieee_address": ieee, "missing": True} for ieee in missing)
    if not targets:
        raise RuntimeError("No matching PM sockets in inventory")

    resumed = _load_resume_jsonl(args.resume)
    results = []
    def save_snapshot(devices):
        # Atomic per file. After an interruption resume from the last complete events.jsonl.
        records = [rec for dev in devices for rec in dev.get("records", ())]
        for name, content in (
            ("raw_replies.json", json.dumps(devices, indent=2) + "\n"),
            ("events.jsonl", "".join(json.dumps(rec, sort_keys=True) + "\n" for rec in records)),
        ):
            temporary = out_dir / (name + ".tmp")
            with temporary.open("x", encoding="utf-8") as stream:
                stream.write(content)
            temporary.replace(out_dir / name)

    # Serial collection: one socket at a time to protect mesh bandwidth and Router queues.
    for dev in sorted(targets, key=lambda d: str(d.get("ieee_address") or "").lower()):
        ieee = str(dev["ieee_address"]).lower()
        name = str(dev.get("friendly_name") or ieee)
        build_id = str(dev.get("software_build_id") or "")
        if dev.get("model_id") != "TS011F-BS-PM" or dev.get("manufacturer") != "b28wrpvx":
            results.append({"ieee": ieee, "friendly_name": name, "software_build_id": build_id,
                            "status": "missing" if dev.get("missing") else "wrong_model", "records": []})
            save_snapshot(results)
            continue

        def request(cursor=None):
            return _mqtt_request(args.ssh_host, user, password, broker, ieee, build_id, cursor)

        res = collect_device_pages(
            ieee=ieee,
            friendly_name=name,
            build_id=build_id,
            read_meta_fn=request,
            read_page_fn=request,
            checkpoint=lambda current: save_snapshot([*results, dict(current, status="in_progress")]),
            metadata_only=args.metadata_only,
            pool=args.pool,
            start_seq=args.start_seq,
            max_pages=args.max_pages,
            retries=args.retries,
            existing_records=resumed.get(ieee),
        )
        results.append(res)
        save_snapshot(results)

    correlation = correlate_fleet_records(results)
    report_md = render_markdown_report(results, correlation)

    all_records = [rec for dev in results for rec in dev.get("records") or ()]
    (out_dir / "incident_report.md").write_text(report_md, encoding="utf-8")
    print(f"COLLECTED devices={len(results)} records={len(all_records)} output={out_dir}")
    return int(any(dev["status"] != "ok" for dev in results))


if __name__ == "__main__":
    raise SystemExit(main())
