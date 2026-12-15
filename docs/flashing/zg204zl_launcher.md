# Flash the ZG-204ZL-3.0 over SWire

Use this guide for the **ZG-204ZL-3.0** PCB with a Telink TLSR8258F512. Check the
markings on the PCB before connecting the programmer. The launcher checks the
flash layout, but it cannot see the markings or confirm your wiring.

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


## Native Windows launcher and interrupted write recovery

From the repository checkout, use:

```bat
helper_scripts\flash-zg204zl-native.cmd COM3
```

The native shortcut selects the pinned v0156 application, skips the full backup
and verifies the entire 128 KiB application plus erased tail. A local
`ZG204ZL_MQTT_CONFIG` environment variable is optional for post-boot Zigbee2MQTT
refresh and is never used in verification or rewrite recovery modes.
The normal native flow qualifies the actual clock on HALT, then freshly
qualifies it before programming and before verification. The factory identity
is rechecked at phase boundaries. It stops if any identity, halt, layout or
comparison check fails.

If a write is interrupted or a direct write was already completed, do not
delete the durable stop or start a new flash operation. Keep the same
physically qualified target connected. Use one of the following:

```bat
helper_scripts\flash-zg204zl-native.cmd COM3 --verify-only
helper_scripts\flash-zg204zl-native.cmd COM3 --verify-only --reacquire
helper_scripts\flash-zg204zl-native.cmd COM3 --recover-write --reacquire
```

The first command discovers a fresh clock on the already halted CPU and
verifies the saved application; it never writes. The second explicitly
authorizes the existing bounded SWire activation/HALT procedure (default
300-second connection window) if the link was lost. Neither command writes
flash or starts the CPU. The third is an explicit recovery rewrite, not an
automatic retry: it requires the saved image hash, same factory identity,
inactive alternate headers, halted CPU and two matching 4 KiB inspection
reads before programming. It qualifies again and verifies after writing.
No full-chip erase or automatic destructive retry is permitted. The
`--fresh-clock` option is retained for compatibility with prior native
verification commands. `--reacquire` is opt-in; a verification without that
option never requests activation or reset.

The exact divider is not constrained by the upstream integer-MHz CLI:
divider 53 at 921600 baud corresponds to 24.4224 MHz. The hash-pinned pvvx
child checks the qualified divider and CPU halt before executing its
operation, without silently falling back to a different clock. Application
verification is successful only after a complete exact comparison. Each
recovery attempt retains separate read/programmer logs and the previous
summary. The original preflight and failed write logs remain intact.

The earlier full-backup procedure remains available via
`flash-zg204zl.cmd`. App-only verification does not establish whole-flash
preservation. A byte match does not prove boot, pairing or battery-powered
operation. Disconnect the programmer before controlled power-cycle and verify
actual Zigbee behavior. The explicit recovery modes do not refresh Z2M or
open joining.
