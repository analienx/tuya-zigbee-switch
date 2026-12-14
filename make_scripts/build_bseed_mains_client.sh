#!/usr/bin/env bash
set -euo pipefail

# Reproducible experimental BSEED mains-client builds.
# BUILD ONLY: never publishes, flashes, changes a live device, or updates an OTA index.
#
# Usage:
#   build_bseed_mains_client.sh pm [output-dir]
#   build_bseed_mains_client.sh nonpm [output-dir]
#   build_bseed_mains_client.sh nonpm-keepalive [output-dir]
#   build_bseed_mains_client.sh ts0726 [output-dir]

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

TARGET="${1:-}"
RELEASE_DATE_OVERRIDE=''
case "$TARGET" in
pm)
    BOARD='OUTLET_BSEED_PM_TS011F'
    CANONICAL='b28wrpvx;TS011F-BS-PM;LC3;SB5u;RD2;IB4;M;'
    ROUTER_IMAGE_TYPE=43556
    CLIENT_IMAGE_TYPE=65024
    readarray -t release_vars < <(python3 helper_scripts/bseed_pm_release.py vars --role client)
    [[ ${#release_vars[@]} == 4 ]] || exit 2
    SW_BUILD="${release_vars[0]}"
    FILE_VERSION_HEX="${release_vars[1]}"
    FILE_VERSION_DEC="${release_vars[2]}"
    RELEASE_DATE_OVERRIDE="${release_vars[3]}"
    DEFAULT_OUT='build/bseed-ts011f-pm-client'
    EXTRA_ARGS=(
        BSEED_RELAY_SCHEDULE=1
        BSEED_INCIDENT_JOURNAL=1
        BSEED_PM_B28WRPVX=1
        BSEED_PM_B28WRPVX_PROTECTION=1
        HLW8012_VOLTAGE_MULTIPLIER=161460
        HLW8012_CURRENT_MULTIPLIER=144679
        HLW8012_POWER_MULTIPLIER=16989
        LED_DIMMING=1
        LED_DEFAULT_BRIGHTNESS=50
        QUIET_JOIN_BLINK=1
    )
    ;;
nonpm-keepalive)
    echo 'Historical cli5 must use its original source/artifact; use nonpm for the consolidated candidate.' >&2
    exit 2
    ;;
nonpm)
    BOARD='OUTLET_BSEED_TS011F'
    CANONICAL='o1jzcxou;TS011F-BS;LC2;SB4u;RC3;ID2;M;'
    ROUTER_IMAGE_TYPE=43555
    CLIENT_IMAGE_TYPE=65026
    readarray -t release_vars < <(python3 helper_scripts/bseed_nonpm_release.py vars --role client)
    [[ ${#release_vars[@]} == 4 ]] || exit 2
    SW_BUILD="${release_vars[0]}"
    FILE_VERSION_HEX="${release_vars[1]}"
    FILE_VERSION_DEC="${release_vars[2]}"
    RELEASE_DATE_OVERRIDE="${release_vars[3]}"
    DEFAULT_OUT='build/bseed-ts011f-nonpm-client'
    EXTRA_ARGS=(BSEED_RELAY_SCHEDULE=1 DEVICE_CONFIG_GUARD=BSEED_TS011F_NONPM LED_DIMMING=1 LED_DEFAULT_BRIGHTNESS=50
                QUIET_JOIN_BLINK=1)
    ;;
ts0726)
    BOARD='SWITCH_BSEED_TS0726_3GANG'
    CANONICAL='iedhxgyi;TS0726-3-BS;LC4;SB1u;RC2;IC0;SB7u;RC3;ID7;SB4u;RD2;IB5;M;'
    SWAPPED='iedhxgyi;TS0726-3-BS;LC4;SB1u;RC0;IC2;SB7u;RD7;IC3;SB4u;RD2;IB5;M;'
    ROUTER_IMAGE_TYPE=45577
    CLIENT_IMAGE_TYPE=65025
    SW_BUILD='1.1.8-bseedcli7'
    FILE_VERSION_HEX='0x11023016'
    FILE_VERSION_DEC=285356054
    RELEASE_DATE_OVERRIDE='20261107'
    DEFAULT_OUT='build/bseed-ts0726-client'
    EXTRA_ARGS=(
        MIGRATION_FROM_CONFIG="$SWAPPED"
        DEVICE_CONFIG_GUARD=BSEED_TS0726_3GANG
    )
    ;;
*)
    echo "usage: $0 {pm|nonpm|nonpm-keepalive|ts0726} [output-dir]" >&2
    exit 2
    ;;
esac

MANUFACTURER_CODE=4417
OUT_DIR="${2:-$DEFAULT_OUT}"
mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
NVM_SCHEMA="$(cat NVM_MIGRATIONS_VERSION 2>/dev/null || printf '1')"

python3 - "$BOARD" "$CANONICAL" "$ROUTER_IMAGE_TYPE" "$CLIENT_IMAGE_TYPE" <<'PY'
import sys
import yaml

board, canonical, router_image, client_image = sys.argv[1:]
router_image = int(router_image)
client_image = int(client_image)
with open("device_db.yaml", "r", encoding="utf-8") as f:
    db = yaml.safe_load(f)
entry = db[board]
if not (entry['config_str'] == canonical):
    raise AssertionError('canonical config drift')
if not (int(entry['firmware_image_type']) == router_image):
    raise AssertionError('router image type drift')
if not (int(entry['stock_manufacturer_id']) == 4417):
    raise AssertionError('manufacturer drift')
if not (entry['device_type'] == 'router'):
    raise AssertionError('validated production target is no longer router')
if not (entry['mcu_family'] == 'Telink'):
    raise AssertionError('target is no longer Telink')
if not (entry['mcu'] == 'TLSR8258'):
    raise AssertionError('target MCU drift')
used = {
    int(v["firmware_image_type"])
    for v in db.values()
    if isinstance(v, dict) and v.get("firmware_image_type") is not None
}
if not (client_image not in used):
    raise AssertionError(f'experimental client image type {client_image} collides with device_db')
if not (client_image != router_image):
    raise AssertionError()

PY

BIN="$OUT_DIR/forward.bin"
OTA="$OUT_DIR/forward.ota"
FROM_ROUTER_OTA="$OUT_DIR/from-router.ota"

COMMON_ARGS=(
    BSEED_SEARCH_LEDS=1
    BSEED_BUILD_DATE="$RELEASE_DATE_OVERRIDE"
    VERSION_STR="$SW_BUILD"
    FILE_VERSION="$FILE_VERSION_HEX"
    NVM_MIGRATIONS_VERSION="$NVM_SCHEMA"
    CONFIG_STR="$CANONICAL"
    IMAGE_TYPE="$CLIENT_IMAGE_TYPE"
    MANUFACTURER_ID="$MANUFACTURER_CODE"
    "${EXTRA_ARGS[@]}"
)

make -C src/telink -f client.mk clean
make -C src/telink -f client.mk build \
    "${COMMON_ARGS[@]}" \
    BIN_FILE="$BIN"

# Native client -> client OTA identity. This is intentionally NOT added to any
# normal Zigbee2MQTT OTA index.
make -C src/telink -f client.mk ota \
    "${COMMON_ARGS[@]}" \
    BIN_FILE="$BIN" \
    OTA_FILE="$OTA" \
    OTA_MANUFACTURER_ID="$MANUFACTURER_CODE" \
    OTA_IMAGE_TYPE="$CLIENT_IMAGE_TYPE" \
    OTA_VERSION="$FILE_VERSION_HEX"

# Explicit already-custom router -> client transition wrapper. The compiled
# payload is identical to forward.ota after the OTA header; only the OUTER OTA
# image type matches the existing BSEED router. Never publish this in an index.
make -C src/telink -f client.mk ota \
    "${COMMON_ARGS[@]}" \
    BIN_FILE="$BIN" \
    OTA_FILE="$FROM_ROUTER_OTA" \
    OTA_MANUFACTURER_ID="$MANUFACTURER_CODE" \
    OTA_IMAGE_TYPE="$ROUTER_IMAGE_TYPE" \
    OTA_VERSION="$FILE_VERSION_HEX"

BSEED_MANIFEST_BUILD_DATE="$RELEASE_DATE_OVERRIDE" python3 - "$OUT_DIR" "$TARGET" "$BOARD" "$SW_BUILD" "$FILE_VERSION_DEC" \
    "$MANUFACTURER_CODE" "$ROUTER_IMAGE_TYPE" "$CLIENT_IMAGE_TYPE" \
    "$NVM_SCHEMA" "$CANONICAL" <<'PY'
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import struct
import subprocess
import sys

(
    out_dir,
    target,
    board,
    sw_build,
    file_version,
    manufacturer,
    router_image_type,
    client_image_type,
    nvm_schema,
    canonical,
) = sys.argv[1:]
out = pathlib.Path(out_dir)
file_version = int(file_version)
manufacturer = int(manufacturer)
router_image_type = int(router_image_type)
client_image_type = int(client_image_type)
nvm_schema = int(nvm_schema)

paths = [out / "forward.bin", out / "forward.ota", out / "from-router.ota"]
for path in paths:
    if not path.is_file() or path.stat().st_size == 0:
        raise SystemExit(f"missing/empty artifact: {path}")


def header(path: pathlib.Path) -> dict[str, int]:
    values = struct.unpack("<I5HIH32sI", path.read_bytes()[:56])
    magic, hv, hl, fc, mfr, image_type, version, stack, _, total = values
    if magic != 0x0BEEF11E or total != path.stat().st_size:
        raise SystemExit(f"invalid OTA header: {path.name}")
    return {
        "headerVersion": hv,
        "headerLength": hl,
        "fieldControl": fc,
        "manufacturerCode": mfr,
        "imageType": image_type,
        "fileVersion": version,
        "zigbeeStackVersion": stack,
        "totalImageSize": total,
    }

native = header(out / "forward.ota")
transition = header(out / "from-router.ota")
if not (native['manufacturerCode'] == manufacturer):
    raise AssertionError()
if not (native['imageType'] == client_image_type):
    raise AssertionError()
if not (native['fileVersion'] == file_version):
    raise AssertionError()
if not (transition['manufacturerCode'] == manufacturer):
    raise AssertionError()
if not (transition['imageType'] == router_image_type):
    raise AssertionError()
if not (transition['fileVersion'] == file_version):
    raise AssertionError()

native_bytes = (out / "forward.ota").read_bytes()
transition_bytes = (out / "from-router.ota").read_bytes()
if not (native_bytes[56:] == transition_bytes[56:]):
    raise AssertionError()
diffs = [i for i, (a, b) in enumerate(zip(native_bytes, transition_bytes)) if a != b]
expected_diffs = [
    12 + i
    for i, (a, b) in enumerate(
        zip(client_image_type.to_bytes(2, "little"), router_image_type.to_bytes(2, "little"))
    )
    if a != b
]
if not (diffs == expected_diffs):
    raise AssertionError(f'unexpected transition-wrapper header differences: {diffs}; expected {expected_diffs}')

def git_output(*args: str) -> str:
    env = os.environ.copy()
    dotgit = pathlib.Path(".git")
    if dotgit.is_file():
        marker = dotgit.read_text().strip()
        if marker.startswith("gitdir: "):
            gitdir = marker[8:].strip()
            match = re.match(r"^([A-Za-z]):[\\/](.*)$", gitdir)
            if match and pathlib.Path("/mnt").is_dir():
                tail = match.group(2).replace("\\", "/")
                gitdir = f"/mnt/{match.group(1).lower()}/{tail}"
            env["GIT_DIR"] = gitdir
            env["GIT_WORK_TREE"] = str(pathlib.Path.cwd())
    return subprocess.check_output(["git", *args], text=True, env=env).strip()

source_commit = git_output("rev-parse", "HEAD")
source_dirty = bool(git_output("status", "--porcelain", "--untracked-files=no"))
manifest = {
    "schema": 2,
    "experimental": True,
    "sourceCommit": source_commit,
    "sourceDirty": source_dirty,
    "target": target,
    "board": board,
    "swBuildId": sw_build,
    "buildDate": os.environ['BSEED_MANIFEST_BUILD_DATE'] or None,
    "fileVersion": file_version,
    "manufacturerCode": manufacturer,
    "routerImageType": router_image_type,
    "clientImageType": client_image_type,
    "canonicalConfig": canonical,
    "nvmMigrationsVersion": nvm_schema,
    "role": {
        "logicalType": "end-device",
        "routing": False,
        "sleepy": False,
        "rxOnWhenIdle": True,
        "powerSource": "mains",
        "telinkLibrary": "libzb_ed",
        "pmEnabled": target == "pm",
        "pollControlCluster": False,
    },
    "binding": {
        "implementation": "shared switch_cluster.c router/client path",
        "roleSpecificBindingFork": False,
        "outputClustersRetained": ["OnOff", "LevelControl"],
        "defaultMode": "rise/press-start when no switch config is persisted",
        "persistedModeWins": True,
        "defaultDebounceMs": 20,
        "note": "client defaults avoid the upstream short/release binding plus 50ms debounce failure mode",
    },
    "roleTransition": {
        "storedDeviceTypeChanges": True,
        "zigbeeFactoryResetOnRouterToClient": False,
        "selectiveZigbeeNvResetOnRoleChange": True,
        "applicationNvClearCalled": False,
        "rejoinExpected": True,
        "permitJoinBeforeCanary": True,
    },
    "distribution": {
        "normalOtaIndex": False,
        "stockConversion": False,
        "fromRouterWrapper": "manual experimental transition only",
    },
    "artifacts": {},
    "otaHeader": native,
    "fromRouterOtaHeader": transition,
    "note": "BUILD ONLY; no publication or device flash performed",
}
for path in paths:
    data = path.read_bytes()
    manifest["artifacts"][path.name] = {
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "sha512": hashlib.sha512(data).hexdigest(),
    }
(out / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(json.dumps(manifest, indent=2, sort_keys=True))
PY

# Identity gate: refuse builds that reuse a released (image_type, file_version)
# with different bytes or mismatch the claimed version string. Transition
# wrappers (from-router.ota) stay unregistered by design and are validated
# structurally above, never served from an index.
python3 helper_scripts/bseed_ota_identity.py gate --image "$OTA" \
  --expect-version-str "$SW_BUILD" \
  --expect-image-type "$CLIENT_IMAGE_TYPE" \
  --expect-file-version "$FILE_VERSION_HEX"
