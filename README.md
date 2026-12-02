# BSEED Zigbee Firmware

**Reliable, hardware-specific firmware for BSEED sockets and switches—built on [Romasku's Tuya Zigbee Switch](https://github.com/romasku/tuya-zigbee-switch).**

Exact device identity. Independent relay control. PM telemetry. Router and mains-Client recovery. Reproducible firmware releases, with hardware acceptance kept distinct from a successful build or OTA transfer.

[**Get started**](#getting-started) · [**Firmware availability**](docs/bseed_socket_release_status.md) · [**Release notes**](docs/releases/README.md) · [**Documentation**](docs/README.md) · [**Contribute**](CONTRIBUTING.md)

[![Tests](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/test.yml)
[![PM role matrix](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/bseed-pm-matrix.yml/badge.svg?branch=main)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/bseed-pm-matrix.yml)
[![Telink Router TC32](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/telink-router-ci.yml/badge.svg?branch=main)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/telink-router-ci.yml)

## Firmware architecture

One common firmware foundation, hardware-specific profiles and independently validated releases. The diagram shows the existing platform and the proposed AVATTO extension; it does not imply that every feature is available on every board.

```mermaid
flowchart TD
    A["Romasku firmware foundation / Telink SDK"]
    subgraph CORE["Shared Telink firmware capabilities"]
      N["Router recovery and child parenting"]
      C["Mains Client parent selection and rejoin"]
      O["OTA, persistence and diagnostics"]
      S["Switch, relay, binding and LED engine"]
    end
    A --> CORE
    CORE --> P["BSEED TS011F-BS-PM / TS011F-BS"]
    CORE --> W["BSEED TS0726 wall switches"]
    CORE -.-> V["AVATTO ZWSM16-1 / ZWSM16-2 — planned"]
    P --> PR["Router and mains Client release lines"]
    W --> WR["Separately controlled release train"]
    V -.-> VR["1-gang Router / Client"]
    V -.-> VC["2-gang Router / Client"]
    PR --> G["Exact-SHA hosted CI → sealed artifact → hardware acceptance"]
    WR --> G
    VR -.-> G
    VC -.-> G
    classDef foundation fill:#334155,color:#fff,stroke:#64748b
    classDef shared fill:#dbeafe,color:#172554,stroke:#2563eb
    classDef existing fill:#e2e8f0,color:#0f172a,stroke:#64748b
    classDef planned fill:#ccfbf1,color:#134e4a,stroke:#0d9488,stroke-dasharray:5 3
    class A,G foundation
    class N,C,O,S shared
    class P,W,PR,WR existing
    class V,VR,VC planned
```

**Solid lines:** existing platform paths (see release status for hardware acceptance). **Dashed lines:** proposed AVATTO hardened release train, not released or authorized for installation. The existing upstream AVATTO relay profiles are not new hardened releases. GPIO mappings, relay behavior, metering and OTA identities remain board-specific. Native motion firmware is maintained separately from this switch/relay architecture.

[Shared link policy](docs/bseed_link_policy.md) · [AVATTO implementation roadmap (#169)](https://github.com/analienx/tuya-zigbee-switch/issues/169) · [Device support database](docs/supported_devices.md)

## Start with the right guide

| I want to… | Open |
| --- | --- |
| Check whether my firmware is published or experimental | [Firmware availability](docs/bseed_socket_release_status.md) |
| Install an accepted public Router image | [Zigbee2MQTT update guide](docs/updating.md) |
| Understand the latest stability improvements | [2026-11-02 candidate release notes](docs/releases/2026-11-02-link-policy-candidates.md) |
| Run a controlled canary | [Single-device OTA runner](docs/bseed_targeted_ota_runner.md) |
| Recover a Telink device by wire with an agent | [SWire agent runbook](docs/flashing/swire/AGENTS.md) and [operator guide](docs/flashing/swire_recovery.md) |
| Understand the firmware and release architecture | [Documentation hub](docs/README.md) |

## Firmware availability

The public BSEED OTA index offers **Router** firmware and matching stock-conversion images. Sealed Router and mains-Client candidates are tracked alongside them.

| Hardware family | Zigbee manufacturer / model | Published firmware | BSEED Router / mains Client candidates |
| --- | --- | --- | --- |
| TS011F-BS-PM · power monitoring | `b28wrpvx` / `TS011F-BS-PM` | `1.2.5-bseedv8u4` | sealed `1.2.5-bseedr22` / `1.2.5-bseedcli25`; sealed `1.2.5-bseedr23` / `1.2.5-bseedcli26` (2026-11-17); sealed `1.2.5-bseedr24` / `1.2.5-bseedcli27` (2026-11-19); sealed `1.2.5-bseedr25` / `1.2.5-bseedcli28` (2026-12-02, weekly schedule) |
| TS011F-BS · no metering | `o1jzcxou` / `TS011F-BS` | `1.1.3-bseedv8` | sealed `1.1.3-bseedr19` / `1.1.3-bseedc17`; sealed `1.1.3-bseedr20` / `1.1.3-bseedc18` (2026-11-17); sealed `1.1.3-bseedr21` / `1.1.3-bseedc19` (2026-11-19); sealed `1.1.3-bseedr22` / `1.1.3-bseedc20` (2026-12-02, weekly schedule) |
| TS0726 · three-gang switch/dimmer | `iedhxgyi` / `TS0726-3-BS` | `1.1.8-bseedv8` | Separately controlled TS0726 candidate train |
| ZG-204ZL-3.0 · [motion binding, time and lux conditions, brightness and fades](firmware/zg204zl_native/README.md) | `ZG-204ZL-z` | [v0156 · SWire](https://github.com/analienx/tuya-zigbee-switch/releases/tag/zg204zl-v0156) | — |

[All BSEED builds, OTA identities and validation results](docs/bseed_socket_release_status.md).

## What this fork adds

| Area | What it provides |
| --- | --- |
| **Power monitoring** | BSEED PM hardware integration for voltage, current, active power and cumulative energy, with device-specific scaling and reporting gates |
| **Device-local weekly scheduling** | Up to eight weekday/time ON/OFF actions, local clock holdover up to 18 hours, Zigbee2MQTT schedule editor and clock diagnostic on supported candidates; [setup and limitations](docs/bseed_socket_release_status.md#weekly-relay-schedule-candidates) |
| **Relay and button independence** | Configure logical Zigbee behavior separately from the physical relay, supporting smart-bulb and detached-switch use cases |
| **Router resilience** | Telink recovery and child-parenting hardening, including a historically tested IKEA RODRET sleepy-child canary |
| **Mains-Client recovery** | Failure-driven parent rejoin and rescan logic; no generic factory reset or forced reboot on every lost message |
| **Safe maintenance** | Unique OTA image types, immutable firmware identity, GitHub-hosted builds and gated single-target update tools |

The newest parent/route policy uses measured failure and cooldowns rather than changing parents at every weak signal. [Read the design](docs/bseed_link_policy.md).

## Getting started

1. **Identify your exact device.** Match its Zigbee manufacturer, model, board and intended Router/Client role in the [firmware status table](docs/bseed_socket_release_status.md).
2. **Choose an installation path.** The [Zigbee2MQTT guide](docs/updating.md) covers stock conversion and updates.
3. **For an explicitly supported public image**, configure Zigbee2MQTT with the BSEED override index:

   ```yaml
   ota:
     zigbee_ota_override_index_location: >-
       https://raw.githubusercontent.com/analienx/tuya-zigbee-switch/main/zigbee2mqtt/ota/index_bseed.json
   ```

4. **Check the offered image.** Match its version to the Router or stock-conversion entry for your device.
5. **Verify after updating.** Reinterview and confirm the actual build, role, relay policy, metering, bindings and mesh behavior.

[Full installation instructions](docs/updating.md) · [Targeted canary runbook](docs/bseed_targeted_ota_runner.md)

## Firmware release discipline

**Source → exact-SHA GitHub-hosted CI → sealed artifact → one-device canary → hardware acceptance → public OTA publication.**

Releases record the exact board and role, the source commit, the hosted build, and the verified artifact hash.

[Release-process guide](docs/contribute/release.md) · [Evidence-led release notes](docs/releases/README.md) · [PM role matrix](docs/bseed_pm_variant_matrix.md)

## Project documentation

The [documentation hub](docs/README.md) groups setup, OTA operations, hardware validation, architecture and contributing guides. For broader upstream devices, use the [supported-device database](docs/supported_devices.md) and [porting guide](docs/contribute/porting.md); entries there are not blanket authorization for BSEED-specific images.

This fork preserves [upstream attribution](https://github.com/romasku/tuya-zigbee-switch), architecture and licensing. See [LICENSE](LICENSE), [SECURITY.md](SECURITY.md) and [SUPPORT.md](SUPPORT.md).
