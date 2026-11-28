# Tuya Zigbee Custom Firmware

Firmware for specific Zigbee boards, from BSEED plugs and switches to the
battery-powered ZG-204ZL motion and light sensor.

[Hardware and firmware](#choose-your-device) · [Documentation](docs/README.md) · [Releases](https://github.com/analienx/tuya-zigbee-switch/releases) · [Contributing](CONTRIBUTING.md)

[![Tests](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/test.yml/badge.svg)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/test.yml)
[![PM role matrix](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/pm-reproducibility.yml/badge.svg)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/pm-reproducibility.yml)
[![Telink Router TC32](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/telink-router-ci.yml/badge.svg)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/telink-router-ci.yml)

## Choose your device

| Hardware | What the custom firmware adds | Start here |
| --- | --- | --- |
| **ZG-204ZL-3.0** motion and light sensor | Motion directly controls bound Zigbee lights. Enable time and lux gates independently, set an overnight schedule, and choose brightness and separate on/off fades. | [Native lighting setup](firmware/zg204zl_native/README.md) · [Wired flash](docs/flashing/zg204zl_launcher.md) |
| **BSEED TS011F-BS-PM** metering socket | Voltage, current, power and energy reporting, independent relay control, and Router / mains-Client builds. | [BSEED firmware availability](docs/bseed_socket_release_status.md) |
| **BSEED TS011F-BS** socket | Independent relay control and Router / mains-Client recovery. | [BSEED firmware availability](docs/bseed_socket_release_status.md) |
| **BSEED TS0726** three-gang switch/dimmer | Three-gang control with a board-specific Router build. | [Zigbee2MQTT update guide](docs/updating.md) |

## ZG-204ZL native lighting

**v0156** runs the lighting rules on the sensor. When motion meets the
configured conditions, it sends Zigbee commands directly to the bound light.
A dimmable light handles the fade locally. Zigbee2MQTT exposes the controls
and diagnostics, and the optional time rule uses the coordinator's clock.
Occupancy, illuminance and battery reporting remain available.

[Download v0156 for SWire](https://github.com/analienx/tuya-zigbee-switch/releases/tag/zg204zl-v0156) · [Configure time, lux and fades](firmware/zg204zl_native/README.md#configure-native-lighting)

> [!CAUTION]
> **Mains-powered hardware and potentially irreversible firmware changes.** Never identify a device by its enclosure or generic `TS011F` label. Check the exact manufacturer/model, board and OTA image type. An image that compiles—or even transfers successfully—can still leave a device unusable. Read [update and recovery guidance](docs/updating.md) before attempting an OTA.

> **BSEED operator automation:** Device-loss risk is warned about here and is covered by the current operator's [standing, device-wide acknowledgement](docs/bseed_ota_operator_authorization.md). Automation must **not repeatedly demand the same risk sentence** before each OTA. This does not waive firmware integrity, electrical safety, Zigbee health or exact hardware checks, and it does not mean other repository users have consented.

## Start with the right guide

| I want to… | Open |
| --- | --- |
| Check whether my firmware is published or experimental | [Firmware availability](docs/bseed_socket_release_status.md) |
| Install an accepted public Router image | [Zigbee2MQTT update guide](docs/updating.md) |
| Understand the latest stability improvements | [2026-11-02 candidate release notes](docs/releases/2026-11-02-link-policy-candidates.md) |
| Run a controlled canary | [Single-device OTA runner](docs/bseed_targeted_ota_runner.md) |
| Recover a Telink device by wire with an agent | [SWire agent runbook](docs/flashing/swire/AGENTS.md) and [operator guide](docs/flashing/swire_recovery.md) |
| Understand the firmware and release architecture | [Documentation hub](docs/README.md) |

## BSEED firmware availability

**Snapshot: 2026-11-14.** The public BSEED OTA index contains accepted **Router** images and matching stock-conversion wrappers. The newer shared-recovery candidates are **sealed, not public**. The PM mains Client `cli25` has been installed and is [operator-confirmed operational on KitchenSocketLeft](docs/bseed_kitchenleft_cli25_canary_20261114.md); full hardware acceptance and fleet publication remain separate. Each device family has its own native OTA identity.

| Hardware family | Zigbee manufacturer / model | Published Router | Sealed Router / mains Client candidates |
| --- | --- | --- | --- |
| TS011F-BS-PM · power monitoring | `b28wrpvx` / `TS011F-BS-PM` | `1.2.5-bseedv8u4` | sealed `1.2.5-bseedr22` / `1.2.5-bseedcli25`; sealed `1.2.5-bseedr23` / `1.2.5-bseedcli26` (2026-11-17); sealed `1.2.5-bseedr24` / `1.2.5-bseedcli27` (2026-11-19) |
| TS011F-BS · no metering | `o1jzcxou` / `TS011F-BS` | `1.1.3-bseedv8` | sealed `1.1.3-bseedr19` / `1.1.3-bseedc17`; sealed `1.1.3-bseedr20` / `1.1.3-bseedc18` (2026-11-17); sealed `1.1.3-bseedr21` / `1.1.3-bseedc19` (2026-11-19) |
| TS0726 · three-gang switch/dimmer | `iedhxgyi` / `TS0726-3-BS` | `1.1.8-bseedv8` | Separately controlled TS0726 candidate train |

**Do not mistake the rightmost column for an upgrade offer.** These newer images are sealed candidate artifacts, not published fleet updates. One successful `cli25` device canary does not authorize broader Client rollout; role changes and hardware acceptance remain separately gated. Client images and role-transition wrappers are not in the public index. [See full identities, hex versions and acceptance status](docs/bseed_socket_release_status.md).

## What this fork adds

| Area | What it provides |
| --- | --- |
| **Power monitoring** | BSEED PM hardware integration for voltage, current, active power and cumulative energy, with device-specific scaling and reporting gates |
| **Relay and button independence** | Configure logical Zigbee behavior separately from the physical relay, supporting smart-bulb and detached-switch use cases |
| **Router resilience** | Telink recovery and child-parenting hardening, including a historically tested IKEA RODRET sleepy-child canary |
| **Mains-Client recovery** | Failure-driven parent rejoin and rescan logic; no generic factory reset or forced reboot on every lost message |
| **Safe maintenance** | Unique OTA image types, immutable firmware identity, GitHub-hosted builds and gated single-target update tools |

The newest parent/route policy uses measured failure and cooldowns rather than changing parents at every weak signal. [Read the design](docs/bseed_link_policy.md). A green CI run never substitutes for on-device testing.

## Getting started with BSEED

1. **Identify your exact device.** Match its Zigbee manufacturer, model, board and intended Router/Client role in the [firmware status table](docs/bseed_socket_release_status.md).
2. **Review the risks.** Stock-to-custom conversion may not be reversible without an exact-board firmware backup and tested recovery method. Read [updating](docs/updating.md) and [known issues](docs/known_issues.md).
3. **For an explicitly supported public image**, configure Zigbee2MQTT with the BSEED override index:

   ```yaml
   ota:
     zigbee_ota_override_index_location: >-
       https://raw.githubusercontent.com/analienx/tuya-zigbee-switch/main/zigbee2mqtt/ota/index_bseed.json
   ```

4. **Check the offered image before transfer.** The normal index contains accepted Router/stock-conversion entries only; do not use it to infer Client availability. Apply configuration changes and restart Zigbee2MQTT only when no OTA or coordinator maintenance is in progress.
5. **Verify after updating.** Reinterview and confirm the actual build, role, relay policy, metering, bindings and mesh behavior. OTA `status: ok` is not final hardware acceptance.

[Full installation instructions](docs/updating.md) · [Targeted canary runbook](docs/bseed_targeted_ota_runner.md)

## Firmware release discipline

**Source → exact-SHA GitHub-hosted CI → sealed artifact → one-device canary → hardware acceptance → public OTA publication.**

A native PM Router image cannot be substituted for the Client image, even when both share the same numerical version. Identical-looking TS011F enclosures may contain different boards. Every promotion must preserve the firmware identity registry and use verified artifact bytes; historical seals are immutable.

[Release-process guide](docs/contribute/release.md) · [Evidence-led release notes](docs/releases/README.md) · [PM role matrix](docs/bseed_pm_variant_matrix.md)

## Project documentation

The [documentation hub](docs/README.md) groups setup, OTA operations, hardware validation, architecture and contributing guides. For broader upstream devices, use the [supported-device database](docs/supported_devices.md) and [porting guide](docs/contribute/porting.md); entries there are not blanket authorization for BSEED-specific images.

This fork preserves [upstream attribution](https://github.com/romasku/tuya-zigbee-switch), architecture and licensing. See [LICENSE](LICENSE), [SECURITY.md](SECURITY.md) and [SUPPORT.md](SUPPORT.md).
