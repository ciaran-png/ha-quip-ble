# quip Rev Smart for Home Assistant

A Home Assistant custom integration for the quip Rev Smart toothbrush over local Bluetooth. It needs no quip account and no cloud. It is built for Home Assistant's own Bluetooth adapters and ESPHome Bluetooth proxies. Auto-sync through an ESPHome Bluetooth proxy is verified (see "What is verified").

Built by Ciarán Trevino ([@ciaran-png](https://github.com/ciaran-png)).

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ciaran-png&repository=ha-quip-ble&category=integration)
[![Open your Home Assistant instance and start setting up quip.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=quip_ble)
<!-- ha-marketplace:exclude-end -->

## What is verified

The protocol in `docs/02-PROTOCOL-SPEC.md` was captured from one quip Rev Smart (Model D, FCC ID 2AT6D-D) on firmware 2.6.4.0. That is the only brush and firmware this integration has been run with. The older quip Smart brush has its own section below.

Verified on that brush (docs/02):

- The passive advert under company ID 0x07F8: firmware, lifetime motor activation counter, charging flag (`0x80`) and battery percent (`& 0x7F`).
- The GATT commands get time (0x05), set time (0x04), get status (0x29), get battery (0x07) and fetch stored runs (0x2B), with CRC-16/CCITT-FALSE framing.
- The 49-byte stored run record: start time, duration, accelerometer orientation bucket times (bristle roll/pitch angles relative to gravity), intensity, battery and stop reason.
- No password and no bonding.
- Auto-sync through an ESPHome Bluetooth proxy, on 2026-12-10 with Home Assistant 2026.11.3 and Home Assistant's own Bluetooth adapter turned off: a 31-second run raised the advert's activation count, the integration connected through the proxy on its own, read the new run and disconnected, 7 seconds after the proxy heard the new count. The debug log showed the connection going through the proxy.

Not verified:

- Other quip models (quip Ultra, Smart Sonic). They may not advertise this payload.
- Anything but the advert on the older quip Smart brush. See "Older quip Smart brush".
- Syncing through Home Assistant's own local Bluetooth adapter on its own. Syncs have succeeded with a local adapter and proxies in range, but that path was not isolated.
- Fetching more than 2 runs in one request. The integration asks for 2 runs at a time, the only size captured.
- How many runs the brush keeps in memory, and what it does when that fills. If the status reply shows a newer run but no new index, the newest 4 runs are read again.
- What advert flag `0x01` means. It was seen near probe connections and may mark pairing mode. A connection then may make the brush buzz once, for example the first sync after setup.
- Whether the advertising address on Linux equals the MAC in the advert. Entries are keyed by the brush ID from the advert, and the stored address follows the latest advert, so a change should be harmless.
- Whether turning the brush on and off without brushing raises the motor counter.
- Run times recorded before the brush clock was ever set. Runs with a time before 2020 are kept but left out of the daily counts and the streak.

## Older quip Smart brush

The older quip Smart brush (Nordic nRF52, firmware 1.x) sends a different advert under the same company ID (docs/02 section 5). The layout was worked out from two brushes. It carries a lifetime session count but no battery level or firmware version, so this brush gets only two entities: Sessions stored on brush, and Signal strength (disabled by default). The integration never connects to it, so there is no sync, session detail or Sync now button. The one exception is a brush ID that ends in `06 01 02`, which can't be told from a Rev Smart.

A new entry starts with all the entities. The ones that don't apply normally stay empty, and the entry removes them, with one reload, once it has heard the session count go up by exactly one. That usually takes two sessions in a row with Home Assistant listening. It waits because a quip brush the integration doesn't know yet could send an advert that looks the same, and one advert is not enough to remove entities (docs/02 section 5). If the first count heard is one whose last byte is 0 or 1, such as 256 or 257, Battery, Lifetime motor activations and the firmware version show made-up values until the entities are removed. The removal also needs a count whose last byte isn't 0 or 1.

This was tested with made-up adverts, not with an older brush on a live Home Assistant.

## How it works

The brush sleeps most of the time and does not advertise. After you turn it on and off, or after a brushing session, it advertises about every 3 seconds for about 30 seconds (docs/02).

1. Passive: every Rev Smart advert from any adapter or proxy updates Battery and Lifetime motor activations. An advert from the older quip Smart brush updates Sessions stored on brush instead, and step 2 doesn't apply to it. This costs the brush nothing extra.
2. Event-driven sync: when an advert arrives while the brush is awake and its motor counter differs from the value at the last successful sync, the integration connects once, reads the new stored runs, sets the brush clock if it is more than 30 seconds off, and disconnects. If more than 30 runs are waiting, it reads the oldest 30 and continues on the next wake. It also syncs on the first wake after setup.
3. Everything it learns is saved with Home Assistant's Store helper, including up to 240 runs. After a restart the entities come back from the Store without connecting.

Limits that protect the battery:

- One connection at a time per brush (a lock).
- bleak-retry-connector bounds the connect (2 attempts). After that the session is capped at 30 seconds, and the disconnect always runs in a `finally` block with its own 5 second cap.
- No polling connections. A connection starts only from a fresh advert (at most 12 seconds old) or the Sync now button.
- Home Assistant calls back only when an advert's payload changes. Every 5 seconds the integration re-reads Home Assistant's advert cache, which is memory only, so a repeated payload still refreshes RSSI and can start an armed sync.
- Only hardware tuple `06 01 02` (Rev Smart, docs/02) is ever connected to. Other quip hardware that sends the same advert gets the passive values only.
- Attempts are at least the minimum interval apart (60 seconds by default). A failed attempt counts.
- After failed attempts in a row the wait grows to 1 minute, 5 minutes, 30 minutes, then 6 hours. A success or the Sync now button resets it.
- Every fetch reply must hold exactly the runs asked for, or the sync fails and the cursor stays.
- The counter is stored only after a sync succeeds, so a failed sync is tried again on a later wake, once the back-off allows it.

Why not `ActiveBluetoothProcessorCoordinator`: Home Assistant's processor entities report unavailable when the device stops advertising, and this brush stops after about 30 seconds. They also appear only after an advert, while these entities restore from the Store at startup, and the daily counts must change at local midnight with no advert. The coordinator here registers its own passive callback and borrows the "decide on each advert whether to connect" idea from that class.

## Install

Needs Home Assistant 2026.11.3 or later with the Bluetooth integration and at least one adapter or ESPHome Bluetooth proxy in range. Syncing needs an adapter or proxy that can make connections. Passive values work with any scanner.

> **ESPHome Bluetooth Proxy tip:** Because the brush advertises only once every ~3 s for ~30 s after turning off, ESPHome nodes sharing Wi-Fi and BLE with the older `window: 30ms` default (`<10%` duty cycle) can miss the wake window. Set `interval: 320ms` and `window: 160ms` (or higher) under `esp32_ble_tracker.scan_parameters` on proxies near where you brush.

<!-- ha-marketplace:exclude-start -->
### Marketplace

quip Smart Toothbrush is in the catalog, so the Marketplace finds it by name.

1. Go to **Settings > Marketplace**, search for **quip Smart Toothbrush**, and open it. Or click this button, which opens it in the Marketplace:

   [![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ciaran-png&repository=ha-quip-ble&category=integration)

2. Choose **Install**, check the version, and choose **Install** again. A first install needs no restart. Installing from the catalog does not need a GitHub connection.
3. When the install finishes, Home Assistant opens the setup page. If you close it, turn the brush on and off. Home Assistant finds it by itself and shows it under **Settings > Devices & services > Discovered**; click **Add**. You can also start it yourself:

   [![Open your Home Assistant instance and start setting up quip.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=quip_ble)

Home Assistant before 2026.11, with HACS, can't install this release. It needs 2026.11.3 or later, and from 2026.11 the Marketplace replaces HACS.

### Manual

Copy `custom_components/quip_ble/` to `/config/custom_components/quip_ble/` and restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Setup

1. Turn the brush on, then off. It advertises for about 30 seconds.
2. Home Assistant shows a discovered "quip Rev Smart" device. Confirm it. Or go to Settings, Devices and services, Add integration, "quip Smart Toothbrush", and pick the brush.
3. If you confirm while the brush is still awake (its last advert is under 12 seconds old), the first sync runs right away, even before you open the device page. Otherwise it runs on the next wake.

Options (Configure on the integration):

- Sync automatically after brushing (default on).
- Minimum interval between sync attempts, 30 to 86400 seconds (default 60).

## Entities

| Entity | Source | Notes |
|---|---|---|
| Battery | advert, and each sync | Percent. A 1 point change from an advert is ignored |
| Lifetime motor activations | advert | Total increasing |
| Session history | stored runs | How many stored runs have a start on a set brush clock. Attributes: `sessions`, the newest 30 of them, newest first, in the `get_sessions` shape below; `undated`, the runs held without a start. `sessions` is kept out of the recorder |
| Last session | sync | Timestamp of the start of the newest run. Attributes listed below |
| Last session duration | sync | Seconds |
| Zone 1 to 4 duration | sync | Seconds per zone from the run record |
| Zone 1 to 4 coverage | sync | Zone seconds against 30 seconds (a quarter of 2 minutes), capped at 100 percent |
| Pressure or idle duration | sync | Seconds. docs/02 records this as over-pressure or idle time; the two are not separated |
| Intensity | sync | 1 to 4, the brush's current setting from the status reply |
| Sessions today | stored runs | Runs that started today, local time |
| Qualifying sessions today | stored runs | Runs today of 115 seconds or more |
| Streak | stored day summaries | Days in a row with at least one qualifying session. Today counts once it has one. Until then the streak through yesterday still shows. A day without one breaks it |
| Total qualifying sessions | stored runs | Counted by this integration from its first sync, which reads up to 30 runs already on the brush |
| Sessions stored on brush | sync, or the advert on the older quip Smart brush | The run count from the status reply. On the docs/02 brush it counted every run, not only qualifying ones. It can drop if the brush memory is cleared. On the older brush it is the lifetime session count from the advert |
| Last sync | diagnostic | Attributes: `sync_pending`, `last_error` (the error type name only), `cursor`, `consecutive_failures`, `next_attempt` |
| Signal strength | diagnostic | RSSI of the newest advert. Disabled by default |
| Qualifying session (binary sensor) | sync | On when the newest run was 115 seconds or more. The 115 second threshold comes from parser.py |
| Sync now (button) | | Syncs now if the brush is awake. If it is asleep, the sync is armed for the next wake, even with auto-sync off. Wake the brush by turning it on and off |

There is no buzz or find-my-brush button. docs/02 verifies no command that makes the brush buzz. It notes the battery read is silent and that a buzz happens only when connecting during the 3 second pairing mode, which is a button gesture on the brush.

### Last session attributes

`duration_seconds`, `target_duration_seconds` (120), `session_id` (the run index), `source` (`retained_session`), `qualifying`, `zone_seconds`, `zone_coverage`, `pressure_or_idle_seconds`, `intensity`, and `history`: the last 30 runs, newest first, each with `run_index`, `start`, `duration_seconds`, `zone_seconds`, `zone_coverage`, `pressure_or_idle_seconds`, `intensity` and `qualifying`. `history` is kept out of the recorder so the database does not grow with every sync. Dashboards read it from the live state.

### Event for each new run

Every newly synced run fires `quip_ble_brush_run` with: `entry_id`, `device_id`, `name`, `run_index`, `start` (ISO, UTC), `start_timestamp`, `local_date`, `duration_seconds`, `zone_1_seconds` to `zone_4_seconds`, `zone_1_coverage` to `zone_4_coverage`, `pressure_or_idle_seconds`, `intensity`, `battery_percent`, `qualifying`, `firmware_version` and `initial_sync`. `initial_sync` is true for the runs read on the very first sync, which can be up to 30 older runs.

Example automation trigger:

```yaml
triggers:
  - trigger: event
    event_type: quip_ble_brush_run
    event_data:
      qualifying: false
      initial_sync: false
```

### Action: get_sessions

`quip_ble.get_sessions` returns the stored runs that have a start, oldest first. It reads the Store only: it never connects to the brush or wakes it. The Store keeps up to 240 runs; past that the oldest are dropped in a batch, down to 200.

| Field | Notes |
|---|---|
| `entity_id`, `device_id` or `entry_id` | Optional. Names the brush: any of its entities (such as Session history), its device, or its config entry. Use one of them. Needed only when more than one brush is set up |
| `start` | Optional. Only runs that started at or after this time |
| `end` | Optional. Only runs that started before this time |
| `limit` | Optional. Only the newest this many of the runs in the range |

A time without a zone is read in Home Assistant's time zone. For example:

```yaml
action: quip_ble.get_sessions
data:
  entity_id: sensor.quip_rev_smart_ee01_session_history
  start: "2026-12-09T00:00:00-05:00"
response_variable: brushing
```

```json
{
  "status": "ok",
  "entry_id": "<config entry id>",
  "sessions": [
    {
      "session_id": 2,
      "started_at": "2026-12-10T02:15:01+00:00",
      "duration": 121,
      "routine_length": 120,
      "intensity": 3,
      "qualifying": true,
      "pressure_or_idle_seconds": 19,
      "zone_seconds": [16, 29, 35, 20]
    }
  ]
}
```

`session_id` is the run index, `started_at` the start in UTC, `duration` seconds, and `routine_length` the 120 second target. These four and `intensity` are the names the Philips Sonicare BLE integration's `get_sessions` uses, so a card that reads one reads the other. `qualifying`, `pressure_or_idle_seconds` and `zone_seconds` keep this integration's names. There is no `pressure_seconds`: the brush records over-pressure and idle time as one figure, and under that name it would read as time brushed too hard. The zones are accelerometer orientation buckets, not places in the mouth.

`status` is `ok`, `no_device` when the entity, device or entry is not a loaded quip brush (another brush's runs are never returned in its place), or `ambiguous` when nothing names the brush and more than one is set up. The last two come with an empty list.

## toothbrush-card

[mtheli/toothbrush-card](https://github.com/mtheli/toothbrush-card) supports `quip_ble` from `v0.41.0` (including the week view via `quip_ble.get_sessions`).

The entities follow the card's documented contract:

| Card reading | Entity here | How the card finds it |
|---|---|---|
| Battery | Battery | device class `battery` |
| Session recap (Last Session sensor) | Last session | translation key `last_session`; state is the session start, with `duration_seconds`, `target_duration_seconds`, `session_id` and `source` attributes |
| Last session duration | Last session duration | translation key `last_session_duration` |
| Intensity | Intensity | translation key `intensity` |
| Session history | Session history | translation key `session_history`; the card reloads its week when the count changes |
| Sessions for the week view | `quip_ble.get_sessions` | The card's week view asks an integration that keeps its sessions through `get_sessions` with `entity_id`, `start` and `end`. This one answers the same request in the same shape |
| Duration (live timer) | none | The card's fallback takes the first entity with device class `duration`. Last session duration is created first so it is the one picked, but it is a finished session, not a live timer |

There is no live timer, live sector or live pressure entity, because the brush reports runs only after they end.

## Privacy

- Nothing leaves your network. There is no cloud call.
- The Store file (`.storage/quip_ble.<entry_id>`) holds the run history (up to 240 runs), day counts and sync cursor. It is deleted when you remove the integration.
- Log lines name the brush by its title and report error types only. They do not include the Bluetooth address.
- The brush ID used as the unique ID comes from the advert. On the Rev Smart it is derived from the hardware address. It stays in your Home Assistant registry.

## Development

Tests run without Home Assistant. Home Assistant modules are replaced by small stand-ins in `tests/ha_stubs.py`.

```
pip install bleak bleak-retry-connector voluptuous
python -m unittest discover -s tests -p "test_*.py" -v
```

`tests/test_real_ha.py` also imports everything against a real core when `QUIP_HA_PYTHON` points at a Python with Home Assistant installed, plus the requirements of its `bluetooth`, `usb` and `hassio` integrations. `tests/real_ha/` holds a pytest test that runs discovery, setup, a sync against a fake brush, the button, the options flow and a restart inside a real Home Assistant; see its `conftest.py`.

`tools/quip_ble_probe.py` is a command line scanner and sync tool built on bleak. Its `gatt` command reads every readable characteristic and prints what it finds, including addresses. Do not paste its output into public issues.

`scripts/audit_no_secrets.py` checks every file for hardware addresses, brush IDs, home paths, host names and image metadata. The tests run it, and so does CI. Before you publish a change, run it once more with your own values (the brush's address, your network names), one per line, in a file kept outside the repository:

```
python scripts/audit_no_secrets.py --private-values ../my-private-values.txt
```

The probe's capture files can hold real addresses. Git ignores every `.local-*` name. The audit skips the probe's default file names and `.local-brush.json`, and fails on any other capture file, so keep those outside the repository.

## Repository layout

- `CHANGELOG.md`: what changed in each release.
- `custom_components/quip_ble/`: the integration. `parser.py` and `gatt.py` hold the protocol; `astor.py` reads the older brush's advert; `models.py` holds the history, coverage and streak logic; `coordinator.py` holds the advert listener and sync; `services.py` holds the `get_sessions` action.
- `docs/01-PRE-ARRIVAL-RECON.md`: FCC filings and the capture plan used before the brush arrived.
- `docs/02-PROTOCOL-SPEC.md`: the verified protocol.
- `docs/03-INTEGRATION-DESIGN.md`: how the integration decides when and what to sync.
- `scripts/audit_no_secrets.py`: the privacy audit that the tests and CI run.
- `tests/`: unit tests.
- `tools/quip_ble_probe.py`: scanner and sync tool.

## License

MIT. See `LICENSE`.

quip is a trademark of its owner. This project is not affiliated with or endorsed by quip.
