# ZG-204ZL native conditional binding

Implementation for [issue #164](https://github.com/analienx/tuya-zigbee-switch/issues/164).
The ZG-204ZL-3.0 can switch and dim bound Zigbee lights directly from motion.
Enable time and lux conditions independently. Set the target brightness, fade-in
and fade-out in Zigbee2MQTT. The sensor evaluates the rules and the light runs
the fade, so motion control works without a Home Assistant automation.

[Wired flash guide](../../docs/flashing/zg204zl_launcher.md) · [Configure native lighting](#configure-native-lighting) · [Download v0156](https://github.com/analienx/tuya-zigbee-switch/releases/tag/zg204zl-v0156)

**Development:** [v0157 adaptive architecture and qualification gates](ADAPTIVE_DEVELOPMENT.md) ([draft PR #175](https://github.com/analienx/tuya-zigbee-switch/pull/175)). The following released instructions apply to v0156, not an unreleased candidate.

## Hardware and firmware

| | |
| --- | --- |
| PCB and chip | ZG-204ZL-3.0, TLSR8258F512, ZigbeeTLc board 50 |
| Zigbee2MQTT identity | `ZG-204ZL-z`, build `3001-0156` |
| Native image | `ZG204ZL_v0156.bin`, 130,772 bytes |
| OTA identity | Manufacturer `0x1141`, image type `0x0232`, file version `0x01563001` |
| Upstream | [pvvx/ZigbeeTLc at c249d8a](https://github.com/pvvx/ZigbeeTLc/tree/c249d8a7caddb5012d06aba580d4a53d1957f9c1) |

One wired canary booted, paired, and ran the native lighting feature. v0156
fixes the v0149 startup failure by avoiding invalid TC32 switch dispatch in six
SDK functions. It retains the v0148 power and recovery profile. The download
contains the native wired image. Zigbee OTA hardware validation is pending.

## Build and review

[GitHub-hosted CI](../../.github/workflows/zg204zl-native.yml) runs the actual C
modules alongside the converter and tests real Zigbee frames. It rebuilds v0156
with the pinned Telink toolchain, checks the 256-byte application reserve and
new-state RAM budget, and compares the image against the exact wired launcher
pin. The [original canary build](https://github.com/analienx/tuya-zigbee-switch/actions/runs/46180113464)
records the source, compiled listing and image hashes.

## Maintain the Zigbee2MQTT converter

The [tracked converter](../../zigbee2mqtt/converters/zg204zl_native.mjs) is the
source of truth. Use the same `zg204zl_native.mjs` filename for each update to
avoid registering two definitions for the same firmware. Add a build ID only
when the firmware implements the same native-control protocol. When updating
firmware support or upgrading Zigbee2MQTT, run the [converter test](host/converter_test.mjs)
against the Zigbee2MQTT release's herdsman and converter versions on GitHub
Actions. The test checks definition selection for compatible and incompatible
builds and verifies the exposed controls.

1. Record the reviewed source commit and the SHA-256 of the Git blob. Retrieve
   the currently loaded converter from `<base>/bridge/converters` and keep its
   source privately for rollback.
2. Load the reviewed blob with the [runtime save API](https://www.zigbee2mqtt.io/advanced/more/external_converters.html#save-converter)
   on `<base>/bridge/request/converter/save`. Check for `status: ok` on the
   corresponding response topic and compare the published converter source in
   `<base>/bridge/converters` with the reviewed blob.
3. Check the sensor's entry in `<base>/bridge/devices` for its expected firmware
   build, `definition.source: external`, and the four Exposes listed below.
   Zigbee2MQTT 2.14.2 can keep the old retained device list after a successful
   save. A device announcement or a successful read of an existing reporting
   configuration (`<base>/bridge/request/device/reporting/read`) republishes it.
   Refresh the Exposes page once the device list is current. A re-interview is useful when the recorded firmware or endpoint
   descriptors are stale.
4. If rollback is needed, save the previous source under the same filename. For
   a first installation, remove the file with `<base>/bridge/request/converter/remove`.
   Confirm the response and check the resolved device definition again.

## Configure native lighting

After the verified wired flash, power the sensor and confirm build `3001-0156`
in Zigbee2MQTT. Configure each dimmable target by unicast before using groups.

1. Load [`zg204zl_native.mjs`](../../zigbee2mqtt/converters/zg204zl_native.mjs) as a
   Zigbee2MQTT external converter. It matches `ZG-204ZL-z` with build
   `3001-0156` (startup fix) or `3001-0149` (original development image).
   Other builds keep their built-in definition. The converter retains battery,
   occupancy, illuminance, PIR timeout, power-on behavior and OTA support.
   It is exercised with herdsman **10.10.0** and converters **26.115.1**.
2. Under **Exposes**, look for **Native brightness percent**, **Native lighting
   schedule**, **Illuminance threshold**, **Remote on off**, and **Native
   diagnostics**. **Settings (specific)** holds
   Zigbee2MQTT options for calibration, raw illuminance, and occupancy messages.
   Those options do not change the sensor's on-device lighting rules.
   If the interview shows the previous build or omits the endpoint 1
   `genLevelCtrl` (`0x0008`) and `genTime` (`0x000A`) outputs, use the
   [post-flash refresh](../../docs/flashing/zg204zl_launcher.md#finish-and-recover)
   while the sensor is awake.
3. Briefly press the sensor button to open its existing **30-second fast-poll
   setup window**. Configure and read back while awake; repeat the brief press
   if needed. Holding the button is a different operation.
4. Set **Illuminance threshold** if using lux admission. Edit the time, lux and
   fade settings under **Native lighting schedule** and click **Apply**. Each
   fade accepts 0 to 10 seconds in 0.1-second steps. Zero switches the light
   immediately. A longer fade saved by an older converter is preserved until
   you edit it. Set **Native brightness percent** separately. Releasing the
   slider or leaving the number field sends the change. Read back the settings while the sensor
   is awake. A requested 60% is stored as Zigbee level 152/254 and reads back
   as 59.8%.
5. Read/set `remote_on_off: "ON"`. This is the sensor's master enable, not the
   lamp's power state. Configure before adding Level bindings: until a valid
   native record is committed, the firmware ignores Level-only rows and uses
   On/Off for a destination that has both.
6. Bind sensor endpoint 1 `genLevelCtrl` to the qualified dimmable lamp endpoint,
   or to a group containing **only Level-capable lights**. Keep On/Off bindings
   for relay-only destinations. The firmware deduplicates an address/endpoint
   or group ID and prefers Level when configured. Inspect bindings to avoid
   unwanted command destinations, including a coordinator's genOnOff report row.

Example MQTT payloads for the existing `<base>/<sensor>/set` and `/get` topics
(replace the placeholders with the user's private profile; do not commit it):

```json
{"native_lighting":{"time_enabled":true,"lux_enabled":true,"start":"18:00","end":"07:00","brightness_percent":60,"fade_in":1.5,"fade_out":3}}
```

```json
{"native_lighting":"","native_diagnostics":"","remote_on_off":""}
```

Use the converter's exposes or the existing Zigbee2MQTT binding interface; no
raw manufacturer command is necessary for normal setup. Configuration, readback
and binding are setup operations, not Home Assistant lighting automation.

The `native_lighting` MQTT property still accepts the whole record or a partial
update. `native_lighting_schedule` accepts the time, lux and fade fields, and
`native_brightness_percent` accepts a number. The converter reads the current
record before each update and checks the entire record after writing. If the
readback fails, read the sensor again before retrying.

## Runtime behavior

- Time and lux conditions can be enabled independently. Both enabled means AND.
  Time windows use local minutes: inclusive start, exclusive end; crossing
  midnight works. Equal endpoints are rejected when time filtering is enabled.
  Unknown/expired time denies a new time-filtered cycle; unknown lux denies a
  new lux-filtered cycle. Occupancy reporting continues independently.
- Admission snapshots brightness and fades for the cycle. Mid-cycle changes
  apply to the next admitted cycle. Motion while active does not fight manual
  dimming. Motion during fade-out plus a two-second allowance resumes the old
  cycle without rechecking the lamp's own light; later motion is a new admission.
- Absence sends OFF regardless of time or lux. The Level command is **Move to
  Level with On/Off**, target 1..254 for ON, 0 for OFF, fade in tenths of a second,
  capped at 120 seconds. No brightness ramp packets or Level server are added.
- A failed unicast OFF stays marked `off_unconfirmed`. A later denied motion
  arms another OFF **at the following absence**, only for unresolved destinations.
  It never admits ON merely to recover OFF.
- Unicast uses APS ACK, at most two lighting requests overall and one per
  destination, with two application retries at 2 and 10 seconds after failure.
  ON expires after 60 seconds; OFF retry intent expires after 30 minutes.
  Remaining fade duration is recomputed, so retries do not restart a full fade.
- Completion matching includes address, endpoint, cluster and APS counter.
  A 30-second missing callback **does not prove the stack stopped retrying**:
  its slot is quarantined and `transport_blocked` is set. Only that attempt's
  real completion releases it; there is no blind newer ON or automatic reset.
  Time requests are serialized against lighting and retain their slot until
  their real completion too, even after the three-second response deadline.
- A clock sync reads the coordinator at NWK `0x0000`, endpoint 1, then uses a
  three-second fast-poll window. The raw Time response is checked before the
  SDK parser, including source, network security, TSN, types and bounds. Master
  or Synchronized status is accepted. Refresh is at most six hours; validity at
  most twelve hours, with the documented 30-second refresh and five-minute
  validity grace around herdsman's timezone-cache expiry. Failed syncs back off
  30 s, 2 min, 10 min, 30 min, then 60 min. Turning time off stops new Time reads.
- With no native NV record, a legacy threshold `0xFFFF` migrates to lux disabled.
  Once configured, a missing threshold denies lux admission and does not silently
  revert to legacy behavior. Fresh lux ADC acquisition precedes new motion TX;
  confirms and retry handlers never acquire lux or trigger its battery check.

### Groups

Groups are **best-effort**. Their confirm proves only the first hop to the
parent; there is no per-lamp ACK, rejection or delivery guarantee. Each new
native Level ON/OFF gets one blind repeat about two seconds later. Failed
first-hop attempts get at most two application retries. Later motion does not
retry a group ON or override a manual dim. An OFF is marked unresolved only if
all its first-hop attempts failed; success suppresses later recovery OFFs.

Qualify **each lamp model by unicast** before adding it to a Level group. A relay
ignores Level commands. Do not address the same lamp through both a unicast and
a group binding, or through overlapping groups: the sensor cannot discover the
membership and cannot deduplicate those paths. Groups can start several fades
together; unicast sends may start at different times while waiting for ACKs.

## Protocol reference

Manufacturer `0x1141`, cluster `0xFC70`, endpoint 1. SET_CONFIG is cluster-specific
command 0, client-to-server, manufacturer-specific, with a fixed 12-byte payload.
Only secured coordinator-origin unicast configuration is accepted. Network
security is required; APS-layer encryption is not required. Battery voltage
below 2200 mV prevents a config NV write. An identical committed record does not
write NV again. Attributes 0 (configuration) and 1 (diagnostics) are read-only
OCTET_STR values, each containing 12 bytes excluding the ZCL length prefix.

| Config bytes | Meaning |
|---|---|
| 0 | Version 1 |
| 1 | Flags: bit 0 time, bit 1 lux; others rejected |
| 2 | ON level 1..254 |
| 3 | Reserved, must be zero |
| 4..5 / 6..7 | Start / end local minute 0..1439, little-endian |
| 8..9 / 10..11 | Fade-in / fade-out, little-endian tenths, 0..1200 |

| Diagnostics bytes | Meaning |
|---|---|
| 0 | Version 1 |
| 1 | Phase in bits 0..1, last decision reason in bits 2..7 |
| 2 / 3..4 | Clock valid / age in minutes, little-endian, saturated |
| 5 / 6 | Last APS / ZCL status; `0xFF` means not observed |
| 7 | Bits: 0 configured, 1 OFF unconfirmed, 2 stale ON dropped, 3 transport blocked |
| 8 / 9 / 10 | Selected unicast On/Off / unicast Level / group destinations |
| 11 | Last ZCL command; high bit distinguishes Level cluster 8 from On/Off cluster 6 |

Reasons: 0 admitted, 1 master disabled, 2 clock unknown, 3 outside time window,
4 lux threshold missing, 5 bright/invalid lux, 6 resumed fade, 7 no binding
(reserved). APS `0xF1` is the local missing-completion marker, not an SDK result.
APS success is **not proof of lamp state**. Default Response errors such as
`0x87` are retained separately; group-addressed lights do not return these.

## Further hardware qualification

The following checks extend coverage beyond the first wired canary:

- Coin-cell cold boot, ordinary motion/reporting and a legacy On/Off-only binding.
- Confirm address mode, address resolution and APS-counter behavior on this SDK;
  missing completions and timer-pool pressure must be observable and recoverable.
- Level 0 truly turns each lamp off; a subsequent plain On restores an acceptable
  brightness. Check error responses and abrupt/manual dim interactions.
- Real-parent Time response success, expiry/recovery, and RC clock drift with a
  temperature step. Host DST vectors do not measure oscillator accuracy.
- Lost OFF with the lamp power removed mid-cycle, later restored; bright motion
  must recover at absence. Check weak-battery behavior without unsafe supply tests.
- Group first-hop behavior, one blind repeat, overlapping-path avoidance, and
  fade start spread with four or more lamps compared with unicast.
- Authorized OTA download and post-boot identity on the final exact candidate.
  A green CI build, OTA 100%, or `status:ok` does not confirm a boot.
