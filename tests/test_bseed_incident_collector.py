"""Tests for helper_scripts/bseed_incident_collect.py codec, resume, and correlation."""
import json
from pathlib import Path
import struct
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helper_scripts"))
import bseed_incident_collect as collector


def _pack_record(
    seq,
    uptime_ds,
    boot_id,
    rtype,
    rflags=0x43,
    origin=5,
    rstate=0x00,
    v_cv=23000,
    i_ma=0,
    p_w=0,
    aux=0,
):
    return struct.pack(
        "<IIHBBBBHHhI",
        seq,
        uptime_ds,
        boot_id,
        rtype,
        rflags,
        origin,
        rstate,
        v_cv,
        i_ma,
        p_w,
        aux,
    )


def _pack_meta(
    *,
    flags=0x81,
    boot_epoch=3,
    next_seq=10,
    oldest_seq=1,
    crit_cnt=5,
    trans_cnt=4,
    crit_over=0,
    trans_over=0,
    torn=0,
    coalesced=0,
    last_crit=None,
):
    rec = last_crit if last_crit is not None else (b"\x00" * 24)
    head = struct.pack(
        "<BBHIIBBBBHHHH",
        1,
        flags,
        boot_epoch,
        next_seq,
        oldest_seq,
        crit_cnt,
        60,
        trans_cnt,
        24,
        crit_over,
        trans_over,
        torn,
        coalesced,
    )
    return head + rec


def _pack_page(records, *, flags=0, pool_id=0, next_cursor=0):
    body = struct.pack("<BBBBI", 1, flags, len(records), pool_id, next_cursor) + b"".join(records)
    return body + struct.pack("<H", collector.crc16_ccitt(body))


def test_codec_roundtrip_and_crc_rejection():
    rec_bytes = _pack_record(42, 1254, 3, 5, rflags=0x63, origin=5, rstate=0x04,
                             v_cv=23150, i_ma=18100, p_w=4120, aux=(3 | (1 << 8) | (2500 << 16)))
    meta_bytes = _pack_meta(last_crit=rec_bytes)
    meta = collector.decode_meta_0xff14(meta_bytes)
    assert meta["boot_epoch"] == 3
    assert meta["last_critical"]["type"] == "protection_trip"
    assert meta["last_critical"]["aux_decoded"]["alarm"] == "peak"
    assert meta["last_critical"]["voltage_v"] == 231.5

    page_bytes = _pack_page([rec_bytes], flags=0x08, pool_id=1, next_cursor=0)
    page = collector.decode_page_0xff15(page_bytes)
    assert page["count"] == 1 and page["more"] is False and page["clock_valid"] is True

    bad = bytearray(page_bytes)
    bad[-1] ^= 0x01
    with pytest.raises(collector.ProtocolError, match="CRC"):
        collector.decode_page_0xff15(bytes(bad))

    # Z2M bridge/logging raw read reply extraction works for both 0xFF14 and 0xFF15.
    log_line = json.dumps({
        "level": "info",
        "message": "z2m: Read result of 'genBasic': " + json.dumps({
            str(collector.ATTR_PAGE): {"type": "Buffer", "data": list(page_bytes)}
        }),
    })
    extracted = collector._extract_basic_read_attr_from_lines([log_line], collector.ATTR_PAGE)
    assert collector.decode_page_0xff15(extracted)["records"][0]["seq"] == 42


def test_resumable_pagination_retries_dedupe_and_repo_output_guard(tmp_path):
    r1 = _pack_record(1, 100, 1, 1, rflags=0x41, origin=9, aux=0)
    r2 = _pack_record(2, 200, 1, 3, rflags=0x41, origin=9, aux=820540800)
    r3 = _pack_record(5, 500, 1, 5, rflags=0x43, origin=5, v_cv=23000, i_ma=17500, p_w=4010, aux=3)
    meta_bytes = _pack_meta(boot_epoch=1, next_seq=6, oldest_seq=1, crit_cnt=3, trans_cnt=0, last_crit=r3)

    state = {"cursor": 0, "flaky": 1}

    def write_cursor(cb):
        ver, pool, seq = struct.unpack("<BBI", cb)
        assert ver == 1 and pool == 0
        state["cursor"] = seq

    def read_page():
        if state["flaky"] > 0:
            state["flaky"] -= 1
            raise TimeoutError("transient zigbee timeout")
        if state["cursor"] <= 1:
            return _pack_page([r1, r2], flags=0x09, pool_id=0, next_cursor=3)
        # Simulate gap between seq 3..4 and return seq 5 as final page.
        return _pack_page([r3], flags=0x0A, pool_id=0, next_cursor=0)

    res = collector.collect_device_pages(
        ieee="0xa4c1380000000001",
        friendly_name="SocketA",
        build_id="1.2.5-bseedr27",
        read_meta_fn=lambda: meta_bytes,
        write_cursor_fn=write_cursor,
        read_page_fn=read_page,
        retries=2,
    )
    assert res["status"] == "ok"
    assert [r["seq"] for r in res["records"]] == [1, 2, 5]
    assert len(res["gaps_observed"]) == 1
    assert res["records"][2]["utc_iso"] is not None

    # Resume with existing records skips already-collected seqs and deduplicates.
    res2 = collector.collect_device_pages(
        ieee="0xa4c1380000000001",
        friendly_name="SocketA",
        build_id="1.2.5-bseedr27",
        read_meta_fn=lambda: meta_bytes,
        write_cursor_fn=write_cursor,
        read_page_fn=lambda: _pack_page([], flags=0x08, pool_id=0, next_cursor=0),
        existing_records=res["records"],
    )
    assert [r["seq"] for r in res2["records"]] == [1, 2, 5]

    # Unsupported older build is reported honestly without querying 0xFF14.
    old = collector.collect_device_pages(
        ieee="0xa4c1380000000002",
        friendly_name="SocketOld",
        build_id="1.2.5-bseedr26",
        read_meta_fn=lambda: (_ for _ in ()).throw(AssertionError("should not read")),
        write_cursor_fn=lambda _: None,
        read_page_fn=lambda: b"",
    )
    assert old["status"] == "unsupported_build"

    # Private output directory guard refuses writing inside the public repository.
    with pytest.raises(ValueError, match="public repository"):
        collector._validate_private_output_dir(ROOT / "build" / "leaked")
    ok_dir = collector._validate_private_output_dir(tmp_path / "private-out")
    assert ok_dir.is_dir()


def test_fleet_correlation_separates_local_shared_commands_reboots_and_gaps():
    utc0 = 820540800  # 2026-01-01T00:00:00Z
    # Socket A: anchored, experiences local overload trip then shared power-loss boot.
    recs_a = collector.apply_time_anchors([
        collector.decode_record(_pack_record(1, 100, 1, 3, aux=utc0)),
        collector.decode_record(_pack_record(2, 500, 1, 5, origin=5, v_cv=22800, i_ma=17200, p_w=3900, aux=3)),
        collector.decode_record(_pack_record(3, 600, 1, 32, rflags=0xC1, origin=1, rstate=0x03, aux=0)),
        collector.decode_record(_pack_record(4, 100, 2, 1, rflags=0x40, origin=9, aux=0)),
        collector.decode_record(_pack_record(5, 150, 2, 3, aux=utc0 + 600)),
    ])
    # Socket B: anchored, sees shared voltage anomaly + unscheduled boot within 120s of Socket A,
    # plus a controlled rescue reboot in boot 3.
    recs_b = collector.apply_time_anchors([
        collector.decode_record(_pack_record(1, 100, 2, 1, rflags=0x40, origin=9, aux=0)),
        collector.decode_record(_pack_record(2, 180, 2, 3, aux=utc0 + 610)),
        collector.decode_record(_pack_record(3, 500, 2, 2, origin=9, aux=(3 | (4 << 8)))),
        collector.decode_record(_pack_record(4, 50, 3, 1, origin=9, aux=(3 | (4 << 8)))),
    ])
    # Socket C: unreachable offline socket — must be reported as gap, never blamed as culprit!
    # Socket D: unanchored boot — must keep utc_iso=None (never fabricate timestamps!).
    recs_d = collector.apply_time_anchors([
        collector.decode_record(_pack_record(1, 400, 1, 10, rflags=0x42, origin=1, aux=35000)),
    ])
    assert recs_d[0]["utc_iso"] is None
    assert recs_d[0]["time_source"] == "relative_uptime_only"

    device_results = [
        {"ieee": "0xa4c1380000000001", "friendly_name": "SocketA", "software_build_id": "1.2.5-bseedr27",
         "status": "ok", "meta": collector.decode_meta_0xff14(_pack_meta(boot_epoch=2)),
         "records": recs_a, "gaps_observed": [], "errors": []},
        {"ieee": "0xa4c1380000000002", "friendly_name": "SocketB", "software_build_id": "1.2.5-bseedcli30",
         "status": "ok", "meta": collector.decode_meta_0xff14(_pack_meta(boot_epoch=3)),
         "records": recs_b, "gaps_observed": [], "errors": []},
        {"ieee": "0xa4c1380000000003", "friendly_name": "SocketC", "software_build_id": "1.2.5-bseedr27",
         "status": "unreachable", "meta": None, "records": [], "gaps_observed": [],
         "errors": ["timeout"]},
        {"ieee": "0xa4c1380000000004", "friendly_name": "SocketD", "software_build_id": "1.2.5-bseedr27",
         "status": "ok", "meta": collector.decode_meta_0xff14(_pack_meta(flags=0x80, boot_epoch=1)),
         "records": recs_d, "gaps_observed": [], "errors": []},
    ]
    corr = collector.correlate_fleet_records(device_results)
    assert len(corr["local_anomalies"]) == 2  # protection_trip on A, meter_saturated on D
    assert len(corr["shared_disturbances"]) == 1  # unscheduled boot on A + B within 10s
    assert corr["shared_disturbances"][0]["device_count"] == 2
    boot_classes = {(b["device"], b["boot_id"]): b["classification"] for b in corr["boots"]}
    assert boot_classes[("SocketA", 2)] == "unscheduled_power_or_watchdog_reset"
    assert boot_classes[("SocketB", 2)] == "unscheduled_power_or_watchdog_reset"
    assert boot_classes[("SocketB", 3)] == "controlled_software_reboot"
    assert any(g["device"] == "SocketC" and g["kind"] == "unreachable" for g in corr["coverage_gaps"])
    assert any(g["device"] == "SocketD" and g["kind"] == "clock_uncertainty" for g in corr["coverage_gaps"])

    md = collector.render_markdown_report(device_results, corr)
    assert "Local anomaly leads" in md
    assert "Shared supply / multi-socket disturbances" in md
    assert "unscheduled_power_or_watchdog_reset" in md
    assert "controlled_software_reboot" in md
    assert "(unanchored)" in md
    assert "SocketC" in md
