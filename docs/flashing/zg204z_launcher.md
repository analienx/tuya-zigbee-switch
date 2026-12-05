# ZG-204Z PIR-only native v0159 wired candidate

This is **not the ZG-204ZL lux firmware**. Upstream board 64 documents a
ZG-204ZL-3.0 PCB with the illuminance sensor omitted. Physically confirm the
PCB, chip, SWS connection, 3.3 V supply and common ground, with the battery
removed, before running the launcher. It cannot inspect PCB markings.

| | PIR-only candidate |
| --- | --- |
| Stock model | HOBEIAN ZG-204Z |
| Stock application identity | 0x1286 / 0x0203, 0x20013001, 131204 bytes (0x20084) |
| Custom model | HOBEIAN ZG-204Z-z, 3001-0159 |
| Custom image | 0x1141 / 0x0240, 0x01593001 |
| Native features | Direct On/Off and Level binding, local time, fades, brightness and responsiveness profiles, parent recovery diagnostics |
| Illuminance | Not present. No illuminance cluster or sampling; enabling lux admission is rejected. |

The dedicated [hosted workflow](../../.github/workflows/zg204z-native.yml)
requires one successful build from the exact candidate SHA, with native and
OTA image integrity, source-overlay, RAM and regression checks. Independent
reproduction is optional for development candidates. Only its final
`zg204-universal-v0159-wired-bench-<SHA>` kit contains the checked image pin. It is
hardware-unqualified, not a released image. Do not copy the ZG-204ZL binary
or rename/relabel it.

## Universal native PIR update

Extract the verified dual-image kit and use Python 3.12 with pyserial:

```powershell
py -3.12 .\flash_zg204.py COM3
```

This is the preferred entry point for both ZG-204ZL and ZG-204Z. It checks
both image pins, stops the CPU, checks the installed application identity
and flash geometry, and selects the corresponding verified v0159 image
inside the same port guard. It accepts known forward native source versions,
refuses newer or unrelated firmware, and never programs an image belonging
to a different board. If the board and version are already current, it
compares the existing application instead of programming it; a mismatch
is an inspection stop rather than an implicit rewrite.

Optional `--ieee` pins the expected physical device. A private
`devices.json` beside the launcher (or `--inventory PATH`) maps exact IEEE
strings to objects containing `name` and `board` (ZG-204Z or ZG-204ZL).
The inventory can resolve the shared stock header when the stable factory
identity matches exactly one entry, and also detects a conflict between a
native image type and the known physical board. Never commit household
inventory. If stock identity is not in the inventory, provide the physically
confirmed `--stock-board` and exact `--ieee`. The two stock header sizes
alone are not reliable proof of the presence or absence of lux hardware.

`py -3.12 .\flash_zg204.py COM3 --verify-only` rechecks a recorded
attempted write without erase/programming. Do not use it to start a new
update. If the old board is still attached and the installed version is
already current, the normal command performs a no-write comparison.

The dual kit reuses the already hosted, hash-pinned ZG-204ZL v0159 binary
rather than requiring another independent compilation of that same image.
The historical artifact must remain available, or be replaced with a
verified artifact of the same pinned bytes. Each distinct board image is
still independently validated against its own identity and checksum.

## Dedicated PIR-only entry point

For explicit board-specific stock conversion, the older dedicated launcher
also remains available:

```powershell
py -3.12 .\flash_zg204z.py COM3 --confirm-pir-only-board --ieee <device-IEEE-from-Zigbee2MQTT>
```

This defaults to **no full backup**. It checks the three application/alternate
headers, reads the JEDEC identifier twice, and selects the MAC address based
on the detected flash capacity (512 KiB: 0x76000; 1 MiB: 0xFF000). The factory
IEEE is read twice and matched to the explicitly supplied Zigbee IEEE using
the documented Telink six-byte MAC plus two-byte suffix order or standard
little-endian EUI-64. Blank, ambiguous, unstable or mismatched identities stop
before programming. The pinned SDK independently selects the MAC/calibration
region by flash capacity at boot (`proj/drivers/drv_hw.c`, `internalFlashSizeCheck`).
The launcher rejects active alternate images at 0x20000 and 0x40000, writes
only application sectors at 0..0x1ffff, reads back that 128 KiB once, and
rechecks the original factory identity and flash geometry after the write.
The exact stock application's 132-byte overflow is retained above the erase
boundary. Do not erase all flash. The factory identity is checked before and after the write; without a full
backup, other preserved regions and original firmware rollback are not verified.

If a write is uncertain or readback failed, keep the same board powered
and attached. Use `py -3.12 .\flash_zg204z.py COM3 --verify-only`.
Do not repeat the write. A completed comparison leaves the CPU stopped.
After VERIFIED, power-cycle, check the exact IEEE and build in Z2M, then
verify the PIR, occupancy timeout, native configuration, Level and On/Off
binding, time sync, fades, parent diagnostics, and repeat sleep/wake.

The same external converter file `zg204zl_native.mjs` exposes two exact
definitions. The ZG-204Z-z variant has no illuminance/threshold controls.
Use the reviewed source and readback after loading it in Zigbee2MQTT.
A stock ZG-204Z must not select the native converter.

The no-lux build retains the 20-second acquisition cadence used by v0159
as a starting point for the existing fresh-voltage NV gate, rather than
upstream's PIR-only 240-second interval. Battery current/lifetime, actual
parent recovery and all hardware timing remain unmeasured.

Stock-to-custom conversion is wired only. Native OTA for image type
0x0240 needs separate runner adoption and hardware qualification.
