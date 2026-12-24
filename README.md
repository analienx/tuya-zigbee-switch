# BSEED Zigbee firmware

Measure what a socket draws, keep a smart bulb powered when you press the wall switch, or use a BSEED outlet as a Zigbee Router. This fork of [Romasku’s Tuya Zigbee Switch](https://github.com/romasku/tuya-zigbee-switch) focuses on three Telink boards and their Zigbee2MQTT integration.

**[Find your device](#firmware-availability)** · [Install or update](docs/bseed_quick_start.md) · [Compare with Romasku](#what-this-fork-adds) · [Troubleshooting](docs/bseed_quick_start.md#troubleshooting) · [All docs](docs/README.md)

[![Tests](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/test.yml)
[![PM role matrix](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/bseed-pm-matrix.yml/badge.svg?branch=main)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/bseed-pm-matrix.yml)
[![Telink Router TC32](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/telink-router-ci.yml/badge.svg?branch=main)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/telink-router-ci.yml)

## Firmware availability

In Zigbee2MQTT, open the device and match **both the Zigbee manufacturer and model ID** in one column below. Two sockets can both say `TS011F` and need different firmware.

| Board | On stock Tuya firmware | Already on BSEED firmware | Public Router build |
| --- | --- | --- | --- |
| [Metering socket](docs/bseed_quick_start.md#metering-socket) | `_TZ3000_b28wrpvx` / `TS011F` | `b28wrpvx` / `TS011F-BS-PM` | `1.2.5-bseedv8u4` |
| [Socket without metering](docs/bseed_quick_start.md#socket-without-metering) | `_TZ3000_o1jzcxou` / `TS011F` | `o1jzcxou` / `TS011F-BS` | `1.1.3-bseedv8` |
| [Three-gang switch](docs/bseed_quick_start.md#three-gang-switch) | `_TZ3002_iedhxgyi` / `TS0726` | `iedhxgyi` / `TS0726-3-BS` | `1.1.8-bseedv8` |

**No exact match?** Check [the wider device list](docs/supported_devices.md) or [Romasku’s project](https://github.com/romasku/tuya-zigbee-switch). A similar case or product name is insufficient to select an image.

**Looking for motion sensors?** The [ZG-204ZL project](firmware/zg204zl_native/README.md) has its own [SWire release](https://github.com/analienx/tuya-zigbee-switch/releases/tag/zg204zl-v0156) for direct lighting control with time and lux conditions.

## Getting started

1. **Check the role and firmware origin.** The [public index](zigbee2mqtt/ota/index_bseed.json) covers the three Routers above and their matching stock conversions. It offers no Client images or role changes.
2. **Choose the right path.** [Converting a stock device](docs/bseed_quick_start.md#converting-a-stock-device) can be permanent. [Updating an existing Router](docs/bseed_quick_start.md#updating-an-existing-router) uses a different image type. If you already run another fork, check the board configuration and OTA identity before switching.
3. **[Set up Zigbee2MQTT and check the offer](docs/bseed_quick_start.md#zigbee2mqtt-setup).** After reboot, confirm the new build and check what the relay and meter actually do.

> [!NOTE]
> **Weekly schedules, mains Clients and the PM incident recorder are experimental.** The public builds above predate them. [See the current candidates](#device-local-weekly-scheduling) and [release status](docs/bseed_socket_release_status.md).

## What this fork adds

Choose this fork for the BSEED board profiles, metering on the PM outlet and documented recovery paths. For example, the [published PM Router](docs/bseed_unified_v8.md#ts011f-bs-pm-power-monitoring-socket) was exercised with a sleepy IKEA RODRET remote as a child. That matters if you depend on an outlet to relay traffic for battery devices.

[Romasku’s upstream project](https://github.com/romasku/tuya-zigbee-switch) covers a wider range of switches. Prefer upstream if you need [cover position control](https://github.com/romasku/tuya-zigbee-switch/pull/408) or [adjustable latching relay timing](https://github.com/romasku/tuya-zigbee-switch/pull/570).

<details>
<summary>Compare features with Romasku at c02f5ff5 (30 November 2026)</summary>

This comparison describes [that upstream revision](https://github.com/romasku/tuya-zigbee-switch/commit/c02f5ff5) and this fork’s development work. See [firmware availability](docs/bseed_socket_release_status.md) for what you can install today.

| Area | Upstream | This fork |
| --- | --- | --- |
| **Power monitoring** | Proposals at that revision ([#314](https://github.com/romasku/tuya-zigbee-switch/pull/314), [#491](https://github.com/romasku/tuya-zigbee-switch/pull/491), [#497](https://github.com/romasku/tuya-zigbee-switch/pull/497)) | Voltage, current, power and energy on BSEED PM sockets, with calibration stored per device |
| **Overload protection** | — | PM sockets switch off above a power or current limit, reconnect after an optional delay and lock out after repeated trips. Voltage warnings. Remote trip clearing is in the r30/cli33 candidates |
| **Weekly schedule** (candidate) | — | [Eight weekday/time ON/OFF entries](#device-local-weekly-scheduling) that run on the socket |
| **Incident log** (candidate) | — | [PM sockets record](docs/bseed_pm_incident_recorder.md) trips, reboots, relay changes and 12-hour summaries, sized for about a week |
| **Relay and button independence** | Detached mode, press actions, outgoing binds | Also separates the Zigbee state from the physical relay, so smart bulbs can stay powered |
| **LEDs** | Indicator modes and press confirmation | Also LED brightness on BSEED sockets, and a network blink limited to pairing and rejoining |
| **Network recovery** | Telink SDK rejoin and join retry | [Coordinator checks, parent rescans and bounded recovery](docs/bseed_link_policy.md) for Routers and mains Clients, without a factory reset |
| **Normally closed buttons** | [Known issue](https://github.com/romasku/tuya-zigbee-switch/blob/c02f5ff5/docs/known_issues.md): stops working after a power loss | Fixed in the current candidates |
| **Motion sensors** | — | [ZG-204ZL firmware](firmware/zg204zl_native/README.md) that switches and dims bound lights directly, based on [pvvx/ZigbeeTLc](https://github.com/pvvx/ZigbeeTLc) |
| **Updating** | Zigbee2MQTT and ZHA updates, wired flashing | Also [sealed builds](docs/contribute/release.md), a [checked single-device updater](docs/bseed_targeted_ota_runner.md) and [wired Telink recovery](docs/flashing/swire_recovery.md) that keeps pairing and calibration |

</details>

## Device-local weekly scheduling

**Preview for sealed socket candidates.** A socket can store eight weekly ON/OFF actions. Once its clock syncs, it can run them for up to 18 hours without a network connection. A reset requires another sync.

| Socket | Router candidate | Mains Client candidate |
| --- | --- | --- |
| With metering | `1.2.5-bseedr30` | `1.2.5-bseedcli33` |
| Without metering | `1.1.3-bseedr24` | `1.1.3-bseedc22` |

For example, turn a lamp on at 06:00 and off at 08:00 on weekdays. Both actions belong in the same list because each save replaces the full schedule.

```json
{
  "relay_schedule": [
    {"days":["mon","tue","wed","thu","fri"], "time":"06:00", "action":"ON"},
    {"days":["mon","tue","wed","thu","fri"], "time":"08:00", "action":"OFF"}
  ]
}
```

With a compatible [converter](docs/z2m_converter_updates.md), open **Exposes → Relay schedule** in Zigbee2MQTT. Check **Relay schedule clock** for sync and remaining time. Reading back a saved schedule confirms storage. To confirm execution, observe the relay at the scheduled time.

[Schedule format and daylight saving time](docs/bseed_socket_release_status.md#weekly-relay-schedule-candidates) · [PM incident recorder](docs/bseed_pm_incident_recorder.md) · [Network recovery](docs/bseed_link_policy.md)

## Firmware architecture

<details>
<summary>See how the shared firmware maps to each board and role</summary>

```mermaid
flowchart TD
    A["Romasku firmware foundation / Telink SDK"]
    subgraph CORE["Shared BSEED firmware"]
      N["Router resilience and child parenting"]
      C["Mains Client parent selection and rejoin"]
      O["OTA, persistence and diagnostics"]
      S["Relay, binding and LED engine"]
    end
    A --> CORE
    CORE --> P["TS011F-BS-PM / TS011F-BS sockets"]
    CORE --> W["TS0726 wall switches"]
    P --> F["Device-local weekly relay schedules"]
    P --> M["Power monitoring on PM boards"]
    P --> PR["Router and mains Client release lines"]
    W --> WR["Separate wall-switch release train"]
    PR --> G["Exact-SHA hosted CI → sealed artifact → hardware acceptance"]
    WR --> G
    classDef foundation fill:#334155,color:#fff,stroke:#64748b
    classDef shared fill:#dbeafe,color:#172554,stroke:#2563eb
    classDef existing fill:#e2e8f0,color:#0f172a,stroke:#64748b
    classDef feature fill:#ccfbf1,color:#134e4a,stroke:#0d9488
    class A,G foundation
    class N,C,O,S shared
    class P,W,PR,WR existing
    class F,M feature
```

GPIO assignments, metering, relay behavior and OTA identities differ by board. [Explore the BSEED architecture](docs/bseed_unified_v8.md).

</details>

## Firmware release discipline

GitHub Actions builds firmware from a specific commit. Sealing records the exact bytes and identity. Hardware trials and public OTA publication are separate steps. [Follow the release process](docs/contribute/release.md) or [review the candidate history](docs/releases/README.md).

## Project documentation

[Documentation hub](docs/README.md) · [Single-device OTA](docs/bseed_targeted_ota_runner.md) · [Parallel OTA](docs/bseed_ota_autopilot.md) · [Wired recovery](docs/flashing/swire_recovery.md) · [Support](SUPPORT.md) · [Contributing](CONTRIBUTING.md)

Analienx BSEED firmware builds on [Romasku’s original project](ROMASKU_ORIGINAL_README.md). See the [license](LICENSE) and [security policy](SECURITY.md).
