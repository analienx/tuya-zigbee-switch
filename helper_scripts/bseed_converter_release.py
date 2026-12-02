#!/usr/bin/env python3
"""Produce and verify the immutable BSEED Zigbee2MQTT converter release manifest.

The GitHub-hosted workflow runs this only after generating and syntax-checking
the converter from device_db.yaml + the maintained Jinja template.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re

SUPPORTED_Z2M_MAJOR_MINOR = "2.14"
INCIDENT_MARKERS = ("romasku.incidentDiagnostics()", "incident_boot_epoch", "incident_last_critical",
                    "incident_status", "const ATTR = 0xff14;")
REQUIRED_MARKERS = (
    "bseed_pm_sample_time_ms",
    "bseed_pm_sample_power_w",
    "bseed_pm_telemetry_quarantine",
    "bseedSocketRelayOnOff",
    *INCIDENT_MARKERS,
    "relay_schedule",
    "relay_schedule_clock",
)
REQUIRED_PM_BUILDS = (
    "1.2.5-bseedcli15",
    "1.2.5-bseedcli16",
    "1.2.5-bseedr13",
    "1.2.5-bseedcli17",
    "1.2.5-bseedr14",
    "1.2.5-bseedcli18",
    "1.2.5-bseedr15",
    "1.2.5-bseedcli19",
    "1.2.5-bseedr16",
    "1.2.5-bseedcli20",
    "1.2.5-bseedr17",
    "1.2.5-bseedcli21",
    "1.2.5-bseedr18",
    "1.2.5-bseedcli22",
    "1.2.5-bseedr19",
    "1.2.5-bseedr25",
    "1.2.5-bseedcli28",
)


FAMILY_PATTERN = r"/^1\.2\.5-bseed(r|cli)(\d+)$/"
# Tokens of the converter's isFixedScaleBuild / hasFixedScaleContract: the Python mirror
# below only vouches for the converter when the JavaScript logic is the reviewed one.
FAMILY_LOGIC_TOKENS = (
    "const isFixedScaleBuild = build => {",
    "const match = fixedScaleFamily.exec(build || \"\");",
    "Number(match[2]) >= fixedScaleFirst[match[1]] &&",
    "!fixedScaleExcluded.has(build);",
    'device?.modelID === "TS011F-BS-PM" &&',
    'device.manufacturerName === "b28wrpvx" && isFixedScaleBuild(device.softwareBuildID);',
)


def pm_build_family(text: str) -> dict:
    """Read the converter's fixed-scale build family rule (no per-release list)."""
    if "const fixedScaleFamily = " + FAMILY_PATTERN + ";" not in text:
        raise ValueError("converter lacks the BSEED PM build family rule")
    for token in FAMILY_LOGIC_TOKENS:
        if token not in text:
            raise ValueError("converter's build family logic differs from the reviewed one: " + token)
    first = re.search(r"const fixedScaleFirst = \{r: (\d+), cli: (\d+)\};", text)
    excluded = re.search(r"const fixedScaleExcluded = new Set\(\[(.*?)\]\);", text, re.S)
    if not first or not excluded:
        raise ValueError("converter lacks the BSEED PM build family bounds")
    return {"pattern": FAMILY_PATTERN, "first": {"r": int(first.group(1)), "cli": int(first.group(2))},
            "excluded": sorted(re.findall(r'"([^"]+)"', excluded.group(1)))}


def family_accepts(family: dict, build: str) -> bool:
    """Python mirror of the converter's isFixedScaleBuild."""
    match = re.fullmatch(r"1\.2\.5-bseed(r|cli)(\d+)", build or "")
    return (bool(match) and int(match.group(2)) >= family["first"][match.group(1)]
            and build not in family["excluded"])


def event_source_sha() -> str:
    event = os.environ.get("GITHUB_EVENT_PATH")
    if event and Path(event).is_file():
        payload = json.loads(Path(event).read_text(encoding="utf-8"))
        sha = ((payload.get("pull_request") or {}).get("head") or {}).get("sha")
        if sha:
            return sha
    return os.environ.get("GITHUB_SHA", "")


def build_manifest(code: bytes, source_sha: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        raise ValueError("source commit must be an exact 40-char Git SHA")
    text = code.decode("utf-8")
    if "module.exports" not in text or "const bseedPmElectricityMeter" not in text:
        raise ValueError("not the generated BSEED Zigbee2MQTT converter")
    for marker in REQUIRED_MARKERS:
        # A longer identifier (e.g. relay_schedule_clock) is not evidence
        # for the shorter capability (relay_schedule).
        if not re.search(r"(?<![\w$])" + re.escape(marker) + r"(?![\w$])", text):
            raise ValueError(f"missing BSEED capability: {marker}")
    family = pm_build_family(text)
    builds = sorted(b for b in REQUIRED_PM_BUILDS if family_accepts(family, b))
    missing = sorted(set(REQUIRED_PM_BUILDS) - set(builds))
    if missing:
        raise ValueError(f"unhandled PM release builds: {missing}")
    return {
        "schema": 1,
        "kind": "zigbee2mqtt_external_converter",
        "name": "switch_custom.js",
        "source_repository": "analienx/tuya-zigbee-switch",
        "source_commit": source_sha,
        "sha256": hashlib.sha256(code).hexdigest(),
        "size_bytes": len(code),
        "compatible_zigbee2mqtt_major_minor": SUPPORTED_Z2M_MAJOR_MINOR,
        "capabilities": list(REQUIRED_MARKERS),
        "bseed_pm_build_family": family,
        "bseed_known_pm_builds": builds,
        "hardware_acceptance": False,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--converter", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--source-commit")
    parser.add_argument("--check", action="store_true",
                        help="compare the manifest without modifying it")
    args = parser.parse_args()
    manifest = build_manifest(args.converter.read_bytes(),
                              args.source_commit or event_source_sha())
    if args.check:
        existing = json.loads(args.output.read_text(encoding="utf-8"))
        if existing != manifest:
            raise SystemExit("converter release manifest differs from generated bytes")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(manifest, indent=2) + "\n",
                               encoding="utf-8")
    print("BSEED_CONVERTER_RELEASE", manifest["sha256"],
          manifest["source_commit"], "checked" if args.check else "created")


if __name__ == "__main__":
    main()
