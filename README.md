# BSEED Zigbee Firmware

**Reliable, hardware-specific firmware for BSEED sockets and switches—built on [Romasku's Tuya Zigbee Switch](https://github.com/romasku/tuya-zigbee-switch).**

Device-local weekly ON/OFF schedules, independent relay control, power monitoring, resilient Zigbee Router and mains-powered Client operation. Exact device identity and reproducible firmware releases, with hardware acceptance kept distinct from successful OTA.

[**Weekly scheduling**](#device-local-weekly-scheduling) · [**Get started**](#getting-started) · [**Firmware availability**](docs/bseed_socket_release_status.md) · [**Release notes**](docs/releases/README.md) · [**Documentation**](docs/README.md) · [**Contribute**](CONTRIBUTING.md)

[![Tests](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/test.yml)
[![PM role matrix](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/bseed-pm-matrix.yml/badge.svg?branch=main)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/bseed-pm-matrix.yml)
[![Telink Router TC32](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/telink-router-ci.yml/badge.svg?branch=main)](https://github.com/analienx/tuya-zigbee-switch/actions/workflows/telink-router-ci.yml)

## Device-local weekly scheduling

The latest sealed BSEED TS011F socket candidates support **up to eight weekly
ON/OFF actions stored directly on each socket**. Pick one or more weekdays,
a local time and the relay action in Zigbee2MQTT.

| PM sockets | Non-PM sockets |
| --- | --- |
| Router `1.2.5-bseedr30` | Router `1.1.3-bseedr24` |
| Mains Client `1.2.5-bseedcli33` | Mains Client `1.1.3-bseedc22` |

The PM protection-audit candidates `1.2.5-bseedr26` / `1.2.5-bseedcli29` and the 7-day autonomous [PM incident recorder](docs/bseed_pm_incident_recorder.md) candidates `1.2.5-bseedr28` / `1.2.5-bseedcli31`, and their successors `1.2.5-bseedr29` / `1.2.5-bseedcli32` and non-PM `1.1.3-bseedr23` / `1.1.3-bseedc21` (dimmer-audit fixes, PR #197; PM also incident-journal fixes; sealed), and the newest `1.2.5-bseedr30` / `1.2.5-bseedcli33` and non-PM `1.1.3-bseedr24` / `1.1.3-bseedc22` (NC switch boot-polarity, overload and shared-hardening fixes; sealed), are not public and await hardware acceptance.

- **No Home Assistant automation required for execution:** after clock synchronization,
  the socket runs its saved schedule locally, with up to 18 hours of clock holdover
  if its network is unavailable.
- **Zigbee2MQTT controls:** open the socket's Exposes tab for **Relay schedule**
  and **Relay schedule clock**. Use the scheduling-capable CI converter and
  re-interview after OTA.
- **Clock awareness:** the diagnostic reports remaining holdover, waiting for sync
  or expiration. After a reset, another synchronization is required.
- **Verified save:** the converter reads the stored schedule back after writing;
  an empty list disables scheduling.

For example, one schedule entry can turn a socket ON every weekday at 06:00:

```json
{"relay_schedule":[{"days":["mon","tue","wed","thu","fri"],"time":"06:00","action":"ON"}]}
```

These four builds are sealed candidates, not newly published public OTA images.
Scheduling first shipped in r25/cli28 and r22/c20. On 2026-12-02 both PM Router and Client canaries returned the new scheduling
properties; the Router returned a saved daily ON action and a synchronized clock.
The Client returned an empty schedule and was waiting for sync. This verifies
read-back, not execution of a scheduled transition or full hardware acceptance.
Home Assistant's native MQTT discovery does not necessarily expose the nested
schedule; configure it in Zigbee2MQTT unless a dedicated HA editor is installed.

[Full scheduling guide](docs/bseed_socket_release_status.md#weekly-relay-schedule-candidates) · [Converter deployment](docs/z2m_converter_updates.md)

## Firmware architecture

One common firmware foundation with hardware-specific profiles and independently
validated releases.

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

GPIO mappings, relay behavior, metering and OTA identities remain board-specific.
See the release-status table for candidate and hardware acceptance status.
Native motion firmware has a separate architecture.

[Shared link policy](docs/bseed_link_policy.md) · [Device support database](docs/supported_devices.md)

## Start with the right guide

| I want to… | Open |
| --- | --- |
| Configure a device-local weekly relay schedule | [Weekly scheduling](#device-local-weekly-scheduling) |
| Check whether my firmware is published or experimental | [Firmware availability](docs/bseed_socket_release_status.md) |
| Install an accepted public Router image | [Zigbee2MQTT update guide](docs/updating.md) |
| Understand the latest stability improvements | [2026-11-02 candidate release notes](docs/releases/2026-11-02-link-policy-candidates.md) |
| Run a controlled canary | [Single-device OTA runner](docs/bseed_targeted_ota_runner.md) |
| Recover a Telink device by wire with an agent | [SWire agent runbook](docs/flashing/swire/AGENTS.md) and [operator guide](docs/flashing/swire_recovery.md) |
| Understand the firmware and release architecture | [Documentation hub](docs/README.md) |

## Firmware availability

The public BSEED OTA index offers **Router** firmware and matching stock-conversion images. For compatible stock PM Routers, the [targeted migration workflow](docs/bseed_socket_migrate.md) also supports the sealed custom Router candidate while preserving the original relay state. Sealed Router and mains-Client candidates are tracked alongside them.

| Hardware family | Zigbee manufacturer / model | Published firmware | BSEED Router / mains Client candidates |
| --- | --- | --- | --- |
| TS011F-BS-PM · power monitoring | `b28wrpvx` / `TS011F-BS-PM` | `1.2.5-bseedv8u4` | sealed `1.2.5-bseedr22` / `1.2.5-bseedcli25`; sealed `1.2.5-bseedr23` / `1.2.5-bseedcli26` (2026-11-17); sealed `1.2.5-bseedr24` / `1.2.5-bseedcli27` (2026-11-19); sealed `1.2.5-bseedr25` / `1.2.5-bseedcli28` (2026-12-02, weekly schedule) |
| TS011F-BS · no metering | `o1jzcxou` / `TS011F-BS` | `1.1.3-bseedv8` | sealed `1.1.3-bseedr19` / `1.1.3-bseedc17`; sealed `1.1.3-bseedr20` / `1.1.3-bseedc18` (2026-11-17); sealed `1.1.3-bseedr21` / `1.1.3-bseedc19` (2026-11-19); sealed `1.1.3-bseedr22` / `1.1.3-bseedc20` (2026-12-02, weekly schedule) |
| TS0726 · three-gang switch/dimmer | `iedhxgyi` / `TS0726-3-BS` | `1.1.8-bseedv8` | Separately controlled TS0726 candidate train |
| ZG-204ZL-3.0 · [motion binding, time and lux conditions, brightness and fades](firmware/zg204zl_native/README.md) | `ZG-204ZL-z` | [v0156 · SWire](https://github.com/analienx/tuya-zigbee-switch/releases/tag/zg204zl-v0156) | — |

[All BSEED builds, OTA identities and validation results](docs/bseed_socket_release_status.md).

## What this fork adds

Compared with [upstream](https://github.com/romasku/tuya-zigbee-switch) `main` at `c02f5ff5` (2026-11-30). This fork branched from upstream on 2026-07-25. The [status page](docs/bseed_socket_release_status.md) says which builds are public, sealed or still in testing.

| Area | Upstream | This fork |
| --- | --- | --- |
| **Power monitoring** | Open pull requests ([#314](https://github.com/romasku/tuya-zigbee-switch/pull/314), [#491](https://github.com/romasku/tuya-zigbee-switch/pull/491), [#497](https://github.com/romasku/tuya-zigbee-switch/pull/497)) | Voltage, current, power and energy on BSEED PM sockets, with calibration stored per device |
| **Overload protection** | — | PM sockets switch off above a power or current limit, reconnect after an optional delay and lock out after repeated trips. Voltage warnings. From r30/cli33 a trip can be cleared over Zigbee |
| **Weekly schedule** | — | [Eight weekday/time ON/OFF entries](#device-local-weekly-scheduling) that run on the socket |
| **Incident log** | — | [PM sockets record](docs/bseed_pm_incident_recorder.md) trips, reboots, relay changes and 12-hour summaries, sized for about a week |
| **Relay and button independence** | Detached mode, press actions, outgoing binds | Also separates the Zigbee state from the physical relay, so smart bulbs can stay powered |
| **LEDs** | Indicator modes and press confirmation | Also LED brightness on BSEED sockets, and a network blink limited to pairing and rejoining |
| **Network recovery** | Telink SDK rejoin and join retry | [Coordinator checks, parent rescans and bounded recovery](docs/bseed_link_policy.md) for Routers and mains Clients, without a factory reset |
| **Normally closed buttons** | [Known issue](https://github.com/romasku/tuya-zigbee-switch/blob/main/docs/known_issues.md): stops working after a power loss | Fixed in the current candidates |
| **Motion sensors** | — | [ZG-204ZL firmware](firmware/zg204zl_native/README.md) that switches and dims bound lights directly, based on [pvvx/ZigbeeTLc](https://github.com/pvvx/ZigbeeTLc) |
| **Updating** | Zigbee2MQTT and ZHA updates, wired flashing | Also [sealed builds](docs/contribute/release.md), a [checked single-device updater](docs/bseed_targeted_ota_runner.md) and [wired Telink recovery](docs/flashing/swire_recovery.md) that keeps pairing and calibration |

**Upstream has, and this fork does not yet:** cover position control ([#408](https://github.com/romasku/tuya-zigbee-switch/pull/408)), adjustable pulse length and delay for latching relays ([#417](https://github.com/romasku/tuya-zigbee-switch/pull/417), [#570](https://github.com/romasku/tuya-zigbee-switch/pull/570)) and devices added since July 2026. For hardware not listed under [Firmware availability](#firmware-availability), use upstream.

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

Other hardware development is tracked separately, including the [AVATTO implementation roadmap (#169)](https://github.com/analienx/tuya-zigbee-switch/issues/169). Planned extensions are not a claim of released support.

The [documentation hub](docs/README.md) groups setup, OTA operations, hardware validation, architecture and contributing guides. For broader upstream devices, use the [supported-device database](docs/supported_devices.md) and [porting guide](docs/contribute/porting.md); entries there are not blanket authorization for BSEED-specific images.

This fork preserves [upstream attribution](https://github.com/romasku/tuya-zigbee-switch), architecture and licensing. See [LICENSE](LICENSE), [SECURITY.md](SECURITY.md) and [SUPPORT.md](SUPPORT.md).
