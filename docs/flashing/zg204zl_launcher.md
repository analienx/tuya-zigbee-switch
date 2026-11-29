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

Keep the same sensor powered and connected through verification. When the
command reports success, disconnect the programmer, then fully power-cycle the
sensor. For a sensor that was already paired, refresh its Zigbee2MQTT identity
before setting up bindings:

~~~bat
py -3.12 helper_scripts\flash_zg204zl.py COM3 --refresh-z2m --mqtt-config "C:\path\to\private-mqtt.yaml"
~~~

Briefly tap the sensor button just before running the command to open its
30-second setup window. Use the same COM port argument as the verified flash.
The command uses the port label to find that receipt and its factory IEEE. It
talks to Zigbee2MQTT via MQTT and leaves the programmer disconnected.

Install `paho-mqtt>=2` and `PyYAML` for this step. Keep the following connection
file outside the repository. Set `base_topic` to your Zigbee2MQTT MQTT base
topic and use your broker's credentials:

~~~yaml
mqtt:
  server: mqtts://broker.example.net:8883
  base_topic: zigbee2mqtt
  user: YOUR_MQTT_USER
  password: YOUR_MQTT_PASSWORD
~~~

The tool reads the live Basic attributes, refreshes the exact device's
interview when needed, and checks the v0156 model, Level and Time binding
clusters, and native Exposes. If the sensor is asleep, tap and retry this
step. Continue with the [native lighting setup](../../firmware/zg204zl_native/README.md#configure-native-lighting).

If the post-write read fails, keep the same sensor powered and use:

```bat
py -3.12 helper_scripts\flash_zg204zl.py COM3 --verify-only
```

This rechecks the sensor identity for a no-backup run and retries verification
without programming or restarting. A failed or uncertain write leaves a port
stop to prevent an accidental second write. Inspect its saved receipt before
attempting recovery. Logs and flash reads remain private under
`~/.telink-swire/zg204zl-runs/`.

