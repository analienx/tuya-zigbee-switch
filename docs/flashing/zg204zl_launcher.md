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


## Interrupted native application write (fresh-clock recovery)

For an existing failed application-only operation, keep the same sensor and
qualified supply connected. Use the saved firmware and preflight identity,
not a new image or a newly created operation:

- `python helper_scripts/flash_zg204zl.py COM3 --verify-only --fresh-clock`:
  inspect a previously completed write, including one completed using the
  direct programmer. It never erases or programs flash and does not activate
  or restart the CPU. It requires a fresh halted-CPU check, the recorded
  factory identity, inactive alternate headers and an exact 128 KiB
  application+tail match. The original incident is retained.
- `python helper_scripts/flash_zg204zl.py COM3 --recover-write`:
  explicitly request one recovery rewrite of the saved pinned application.
  Requires the same identity, inactive alternate headers, confirmed HALT and
  two matching 4 KiB inspection reads before programming. Verifies the entire
  application region plus tail and rechecks identity after reading. Never
  automatically retries a failed write.

Both requalify the divider without CPU activation. The pinned pvvx programmer
has an integer-MHz CLI, which cannot express divider 53 at 921600 baud. An
exact-clock child callback checks the unchanged source hash, divider and CPU
control registers before permitting the command; no fallback speed is allowed.
If the CPU is no longer stopped or the link is unreliable, stop and use the
separately documented read/HALT procedure to re-establish access.

Original preflight and failed write logs are retained. Each recovery attempt
has its own subdirectory, previous-summary snapshot and read/programmer logs.
The durable state changes to VERIFIED only after a full application comparison.
No full-flash baseline is claimed for app-only recovery. A successful byte
comparison does not prove the device boots or has retained network state.
Neither recovery command refreshes Z2M, resets the CPU or opens joining.
