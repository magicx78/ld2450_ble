# Changelog

## [0.4.0] - 2026-12-28
### Fixed
- **The area filter was never applied on real hardware.** Its command is longer
  than a default BLE packet and got lost. It is now sent in parts.
- **Reconnect gave up after one round.** If the sensor was out of reach for more
  than a few seconds, all entities stayed unavailable until the entry was
  reloaded. The integration now retries with backoff (5 s up to 5 min) until the
  sensor is back, and retries early as soon as it advertises again.
- **Changing one area corner erased the others.** The area filter and tracking
  mode were never read from the sensor, so after a restart the UI showed defaults
  and the next change overwrote the stored area with zeros. Both are now read on
  every connect.
- **The Radar Map Manager option had no effect on existing devices.** Home
  Assistant applies "enabled by default" only on first registration; the option
  now enables/disables the X/Y sensors itself and removes the count sensor when
  turned off. Entities you disabled yourself stay disabled.
- A failed setup, a failed config flow or an unload during a reconnect could leave
  a BLE connection open and block the sensor's only connection slot.
- A missing GATT characteristic failed the setup permanently instead of retrying.
- "Add integration" crashed on Home Assistant older than 2026.6
  (`async_request_active_scan` does not exist there).
- The sensor could stay in config mode (no data) when a command failed.
- Changing a setting was counted as received radar data in the diagnostics.

### Changed
- A connection that delivers no data for 30 s makes the target entities
  unavailable instead of freezing the last presence, and is re-established after
  60 s.
- Commands wait for the sensor's acknowledgement. A rejection is shown as an error
  in the UI, and so is a setting the sensor does not confirm. If the sensor
  acknowledges nothing at all, a warning is logged instead.
- `last_seen` and `online_duration` are written at most every ~30 s instead of
  every second, which saves roughly 170,000 recorder rows per day and sensor.
- Minimum Home Assistant version is 2026.2.3, the oldest one tested.

### Added
- Firmware version on the device page and a diagnostics download.
- The icon ships with the integration (Home Assistant 2026.3 and newer).
- Tests against a simulated sensor; CI covers Home Assistant 2026.2 and the
  current test-harness version.

### Notes
- Tested with Home Assistant 2026.2.3, 2026.10.4 and 2026.12.4 against a simulated
  sensor, and with 2026.12.3 on a real HLK-LD2450 (firmware V2.04.23101915):
  setup, reconnect, reload, and writing and reading back tracking mode and area
  filter.

## [0.3.1] - 2026-06-04
### Fixed
- Setup no longer fails with a raw `CancelledError` ("Setup of config entry …
  cancelled") when the device/Bluetooth proxy is briefly unreachable. The
  initial connection is now bounded by `DEVICE_TIMEOUT` (30 s) via
  `asyncio.timeout(...)`, so a slow connect raises `ConfigEntryNotReady` (clean
  retry) before Home Assistant's bootstrap stage timeout cancels the setup.
  `CancelledError` is intentionally never swallowed.
- Library connect now bounds retries (`establish_connection(max_attempts=3)`)
  so failures surface promptly instead of retrying for minutes.

## [0.3.0] - 2026-06-03
### Added
- **Radar Map Manager support** (opt-in). A new options-flow toggle
  *Radar Map Manager support* (**off by default**) exposes entities compatible
  with [Moe8383/radar_map_manager](https://github.com/Moe8383/radar_map_manager):
  - the per-target `sensor.<device>_target_<n>_x` / `_y` coordinate sensors (mm)
    become enabled, and an empty target slot reports `unknown` (so RMM skips it);
  - a new `sensor.<device>_presence_target_count` sensor (0–3).
- Toggling the option reloads the config entry.

### Notes
- RMM matches radars by the literal entity-id suffix `_target_<n>_x` / `_y`. In a
  non-English Home Assistant the auto-generated suffix is translated (e.g. German
  `_ziel_1_x`); rename the X/Y entity-ids to the `target_<n>` form for RMM. See
  the README.
- Verified end-to-end on real HLK-LD2450 hardware against a live RMM install.

## [0.2.0] - 2026-06-03
### Added
- Connectivity **diagnostic** entities, created automatically per device
  (no YAML), in the diagnostic category:
  - `binary_sensor.<device>_ble_connected` (device_class `connectivity`)
  - `sensor.<device>_last_seen` (timestamp)
  - `sensor.<device>_connection_state` (enum: connected / reconnecting /
    disconnected / stale)
  - `sensor.<device>_disconnect_count`
  - `sensor.<device>_reconnect_count`
  - `sensor.<device>_last_disconnect` (timestamp)
  - `sensor.<device>_offline_duration` (seconds)
  - `sensor.<device>_online_duration` (seconds)
- Central connectivity state tracking in the coordinator with a stale watchdog
  (`STALE_TIMEOUT`, 30 s) and a periodic refresh so durations keep ticking
  while offline.
- `LD2450BLE.is_connected` property (BLE library).

### Notes
- `sensor.<device>_reliability_24h` is intentionally **not** implemented yet:
  doing it correctly needs persistent 24 h history (recorder/restore). Tracked
  as a TODO rather than shipping an in-memory approximation that resets on
  restart.

## [0.1.1] - 2026-06-03
### Changed
- Production-grade README (CI badges, entities table, development section).
- GitHub repository description and topics.

### Verified
- End-to-end on **real hardware** (HLK-LD2450 over BLE, Home Assistant 2026.2.3):
  discovery, GATT connection, live ~1 Hz data, and all 40 entities across the six
  platforms. No code changes were required — the 0.1.0 logic worked as-is.

## [0.1.0] - 2026-06-03
### Added
- Initial release: native BLE integration for the HLK-LD2450 mmWave radar.
- Bluetooth auto-discovery config flow (works through ESPHome Bluetooth proxies).
- Push coordinator with up to 3 targets.
- Sensors: per-target distance, angle, X, Y, speed, resolution.
- Binary sensors: aggregate presence, per-target present/moving.
- Config controls: multi-/single-target switch, area-mode select, 12 area-vertex
  number sliders, reboot button.
- Corrected LD2450 sign-magnitude coordinate decoding (inverted sign bit).
- Tests (parser, config flow, setup) and CI (hassfest, HACS, ruff, pytest).
