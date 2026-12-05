# Flash the ZG-204ZL-3.0 over SWire

Use this guide for the **ZG-204ZL-3.0** PCB with a Telink TLSR8258F512. Check the
markings on the PCB before connecting the programmer. The launcher checks the
flash layout, but it cannot see the markings or confirm your wiring.

## Flash one v0159 bench sensor

Extract the `zg204zl-v0159-wired-bench-<commit>` artifact from the
[ZG-204ZL native firmware workflow](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/zg204zl-native.yml).
The kit contains the native image, pinned launcher, and development manifest.
Check the board and use the 3.3 V wiring below with the battery removed.

From the extracted kit in PowerShell, with Python 3.12 and `pyserial` installed:

```powershell
py -3.12 .\flash_zg204zl.py COM3 --version v0159 --image .\ZG204ZL_v0159.bin
```

Replace `COM3` with the adapter's port. The launcher backs up the full 512 KiB,
writes only `0x00000–0x1FFFF`, compares the full readback, and leaves the CPU
stopped. After `VERIFIED`, power-cycle the sensor and look for build `3001-0159`
and fresh motion reports. The first boot, parent choice and power use on
hardware still need qualification. Keep the saved backup for this sensor.

If the write was sent and the readback failed, keep the same board powered
and recheck it with `py -3.12 .\flash_zg204zl.py COM3 --verify-only`.

## Flash the v0157 wired canary

Download and extract the `zg204zl-v0157-wired-canary-<commit>` artifact from
the [ZG-204ZL native firmware workflow](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/zg204zl-native.yml).
Use the artifact from a successful run. Its manifest records the source commit
and native image hash. The kit includes the pinned launcher and native image.

From the extracted kit in PowerShell, with Python 3.12 and `pyserial` installed:

```powershell
py -3.12 .\flash_zg204zl.py COM3 --version v0157 --image .\ZG204ZL_v0157.bin --skip-backup
```

Replace `COM3` with the adapter's port. The launcher checks the image hash,
reads 104 bytes of board layout and identity, writes the first 128 KiB,
and reads that range once to verify the image and erased tail. It leaves
the CPU stopped. Omit `--skip-backup` for a 512 KiB backup and verification
of all bytes outside the application range. The launcher saves the receipt
under `~/.telink-swire/zg204zl-runs/`. After verification, power-cycle and
check for build `3001-0157` and fresh motion reports to confirm boot. Lamp
behavior, latency, RF performance and battery life require separate measurement.

If the write was sent and the readback failed, keep the same board powered
and recheck it with `py -3.12 .\flash_zg204zl.py COM3 --verify-only`.

### Diagnose a missing reply before writing

If the launcher reports incomplete or mismatched UART echo during the layout
check, end that attempt before opening a second command on the same COM port.
Disconnect the sensor from the adapter and keep the adapter's TXD resistor to
RXD junction connected. Run this five-second adapter test from the kit:

```powershell
py -3.12 .\telink_swire_recovery.py test-link --port COM3 --phase adapter --baud 921600 --out (Join-Path $env:TEMP ("zg204zl-adapter-" + (Get-Date -Format yyyyMMdd-HHmmss) + ".json"))
```

`ADAPTER_ECHO_OK` confirms the adapter loopback at the launcher baud rate.
Reconnect the sensor using the wiring below. If the launcher then reports
that echo is present but no target replies, check SWS on PA7, common ground
and the 3.3 V supply at the board. When trying a cold boot, switch target
power back on at the `Activate` message and keep it on during the reply scan.

The scanner tries likely divider values first and keeps the full scan as a
fallback. If an exact reply drops out before confirmation, the next attempt
checks that divider first. The launcher still needs three matching divider
reads and two stopped-CPU reads before reading the layout.

## Flash v0156

From the repository root in Windows Command Prompt or PowerShell, with Python
3.12 and `pyserial` installed:

```bat
py -3.12 helper_scripts\flash_zg204zl.py COM3 --version v0156 --skip-backup
```

Replace `COM3` with the programmer's port. The launcher downloads the
[exact native image](https://github.com/analienx/tuya-zigbee-switch/releases/tag/zg204zl-v0156)
and the pinned pvvx programmer on first use. It checks their SHA-256 before
serial access. To use an already downloaded native `.bin`, add `--image PATH`.

| Before writing | Write | After writing |
| --- | --- | --- |
| Check 104 bytes of image headers and device identity. Refuse an unexpected layout or active alternate image. | Program `0x00000–0x1FFFF` only. | Read those 128 KiB once and compare the image and erased tail byte for byte. |

Omit `--skip-backup` to save the original 512 KiB and verify every byte outside
the application range. Use that mode if you need the original firmware for
rollback or want byte-for-byte preservation evidence for settings outside the
application area.

## Connect the programmer

Look at the **component side**, with the **five programming holes along the
top** and the **small push button toward the upper-right corner**.

| Position from left | Pin | Signal |
| --- | --- | --- |
| 1 | 5 | RX / PB7 |
| 2 | 4 | TX / PB1 |
| 3 | 3 | SWS / PA7 |
| 4 | 2 | GND |
| 5 | 1 | +VBAT |

SWire needs one SWS lead and common ground. On the adapter side, join RXD
directly to SWS and route TXD to the same junction through a series resistor.
Keep the adapter in 3.3 V TTL mode. With the battery removed, connect a
qualified 3.3 V supply to +VBAT. Keep the programmer's 5 V output and the
regulated 2.1 V pad disconnected. The adapter's TXD/RXD header is separate
from the sensor's UART pins.

## Finish and recover

To have the flash command also refresh Zigbee2MQTT, pass the private broker
configuration to the same command:

~~~bat
py -3.12 helper_scripts\flash_zg204zl.py COM3 --version v0156 --skip-backup --mqtt-config "C:\path\to\private-mqtt.yaml"
~~~

Keep the sensor powered and connected through wired verification. At the
post-boot prompt, disconnect the programmer, power-cycle the sensor, and
briefly tap its button to open the 30-second setup window. The running command
finds the flashed IEEE in Zigbee2MQTT and waits up to three minutes for a live
firmware reply. A sensor new to the network needs to join in a pairing window.
The automatic stage reads the live identity and refreshes the interview if
needed. It checks the v0156 model, Level and Time binding clusters, and all
native Exposes.

Install `paho-mqtt>=2` and `PyYAML` for this step. Use the private site JSON
profile with `mqtt_config` and `broker` fields or a private broker YAML:

~~~yaml
mqtt:
  server: mqtts://broker.example.net:8883
  base_topic: zigbee2mqtt
  user: YOUR_MQTT_USER
  password: YOUR_MQTT_PASSWORD
~~~

If the flash is verified but metadata is pending, open the sensor's setup
window again and use `COM3 --refresh-z2m --mqtt-config PATH` with the launcher.
Exit code 3 indicates that only the Zigbee2MQTT step is pending. After success,
continue with [native lighting setup](../../firmware/zg204zl_native/README.md#configure-native-lighting).

If the post-write read fails, keep the same sensor powered and use:

```bat
py -3.12 helper_scripts\flash_zg204zl.py COM3 --verify-only
```

This rechecks the sensor identity for a no-backup run and retries verification
without programming or restarting. A failed or uncertain write leaves a port
stop to prevent an accidental second write. Inspect its saved receipt before
attempting recovery. Logs and flash reads remain private under
`~/.telink-swire/zg204zl-runs/`.

