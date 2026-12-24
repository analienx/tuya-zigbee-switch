# Find your BSEED firmware

[Project home](../README.md) · [Public OTA index](../zigbee2mqtt/ota/index_bseed.json) · [Troubleshooting](#troubleshooting)

Open the device in Zigbee2MQTT and copy its **Zigbee manufacturer**, **model ID**, **device type** and **software build ID**. Use the identifiers reported by the device. A friendly name, retail model or converter label such as `TS011F_plug_1_2` cannot identify the board by itself.

The public BSEED index covers **Routers**. If the device reports `EndDevice`, or if you want to change its role, stop here. [Client builds are still candidates](bseed_socket_release_status.md#current-socket-candidates).

## Match your device

Find your manufacturer below. Both identifiers must match the same row. The last column is the OTA image type the device should request **before** the update.

### Metering socket

| Current firmware | Manufacturer | Model ID | Image type |
| --- | --- | --- | ---: |
| [Stock Tuya](#converting-a-stock-device) | `_TZ3000_b28wrpvx` | `TS011F` | 54179 |
| [Custom Router](#updating-an-existing-router) | `b28wrpvx` | `TS011F-BS-PM` | 43556 |

**Expected build** `1.2.5-bseedv8u4` · **Native file version** `0x12053007`

Check for fresh voltage, current, power and cumulative energy readings. An idle socket can report zero watts. A missing reading or an old timestamp needs investigation.

### Socket without metering

| Current firmware | Manufacturer | Model ID | Image type |
| --- | --- | --- | ---: |
| [Stock Tuya](#converting-a-stock-device) | `_TZ3000_o1jzcxou` | `TS011F` | 54179 |
| [Custom Router](#updating-an-existing-router) | `o1jzcxou` | `TS011F-BS` | 43555 |

**Expected build** `1.1.3-bseedv8` · **Native file version** `0x11023001`

Check the button and relay separately. This board has no meter. Installing the PM image cannot add one.

### Three-gang switch

| Current firmware | Manufacturer | Model ID | Image type |
| --- | --- | --- | ---: |
| [Stock Tuya](#converting-a-stock-device) | `_TZ3002_iedhxgyi` | `TS0726` | 54179 |
| [Custom Router](#updating-an-existing-router) | `iedhxgyi` | `TS0726-3-BS` | 45577 |

**Expected build** `1.1.8-bseedv8` · **Native file version** `0x1102300a`

Record which button controls each load and check all three after reboot. Other gang counts and other manufacturers need their own firmware.

**No exact match?** Stop and consult the [device database](supported_devices.md). For example, a socket labelled `TS011F` with a different manufacturer has no match in this index.

## Converting a stock device

A first conversion can be permanent. Before proceeding, confirm the board revision and arrange a proven [recovery path](flashing/swire_recovery.md) for it. To restore factory firmware you also need a full original backup from that device. A Zigbee network backup cannot restore firmware.

The three stock entries all show image type `54179` and file version `0xFFFFFFFF` (4294967295). **The manufacturer distinguishes them.** Use only the corresponding `from_tuya` entry for the exact stock row above. After reboot, expect the *custom* row and native version for the same board. [How the two images are related](bseed_unified_v8.md#stock-tuya---custom-conversion).

[Continue to Zigbee2MQTT setup](#zigbee2mqtt-setup)

## Updating an existing Router

Compare your build, image type and numeric file version with the custom row above. If you already have the public version or a newer build, no public upgrade is due. A higher candidate number in the README does not mean that Zigbee2MQTT will offer it.

**Coming from Romasku or a different fork?** Confirm the board configuration, pin mapping and version history against the [BSEED board notes](bseed_unified_v8.md) and [identity registry](../zigbee2mqtt/ota/bseed_identity.json). A shared manufacturer and image type alone do not establish that the installed firmware is compatible. If the history is unclear, [ask for help](../SUPPORT.md) before updating. Avoid generic FORCE indexes and stock wrappers on custom devices.

## Zigbee2MQTT setup

1. Back up Zigbee2MQTT and the coordinator. Record the current relay state, power-on behavior, bindings, groups and energy total where applicable. Choose a time when the load can tolerate an interruption.
2. Review [the converter files](https://github.com/analienx/tuya-zigbee-switch/tree/main/zigbee2mqtt/converters) and [version requirements](z2m_converter_updates.md). The custom BSEED definitions are in [switch_custom.js](../zigbee2mqtt/converters/switch_custom.js). Place the compatible converter in `external_converters/` beside Zigbee2MQTT’s `configuration.yaml`. New installations from Zigbee2MQTT 2.11.0 disable external JavaScript by default. Review [the external converter instructions](https://www.zigbee2mqtt.io/advanced/more/external_converters.html) before enabling `advanced.enable_external_js`.
3. Merge this setting into the existing [OTA configuration](https://www.zigbee2mqtt.io/guide/configuration/ota-device-updates.html). Keep a copy of your previous override if you use one.

   ```yaml
   ota:
     zigbee_ota_override_index_location: >-
       https://raw.githubusercontent.com/analienx/tuya-zigbee-switch/main/zigbee2mqtt/ota/index_bseed.json
   ```

4. When no transfer is active, restart Zigbee2MQTT to load the configuration. Check the startup log for converter errors. Request an update check on **one device** and compare the offer with the [index entry](../zigbee2mqtt/ota/index_bseed.json) for its current identity. Stop on any mismatch.
5. Start the matching update. Keep power, Zigbee2MQTT and the coordinator available throughout. After reboot, re-interview the device, confirm the expected custom identity, build and Router role, then reconfigure reporting as needed.
6. Compare the relay state and settings with your notes. Check the board-specific behavior above, including the physical load when safe. Confirm that groups and bindings still work.

## Troubleshooting

| What you see | What to check next |
| --- | --- |
| No update available | Check role, model, manufacturer and installed file version. Confirm the override points to the BSEED index. An up-to-date Router needs no action. |
| Version 4294967295 | Expected only for a matching stock conversion. On a custom device, stop and inspect the configured index. |
| 100% but the old build is displayed | Wait for the reboot and re-interview. If the old build persists, save the update response and [report the mismatch](../SUPPORT.md) before attempting another transfer. |
| The socket reports ON but the load is off | Check the relay endpoint, physical relay mode and actual load. The logical switch state can differ from the relay. |
| No weekly schedule control | The public Router builds predate scheduling. Updating the converter alone cannot add the feature. |
| Device no longer responds | Review the [recovery guide](flashing/swire_recovery.md) and preserve the original logs and backups. |

[Known issues](known_issues.md) · [Support and log privacy](../SUPPORT.md) · [Firmware availability](bseed_socket_release_status.md)
