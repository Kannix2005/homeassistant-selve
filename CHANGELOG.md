# Changelog

All notable changes to this project will be documented in this file.

## [3.5.1] - unreleased

### Changed
- **Deleting an entry also removes it from Home Assistant.** `device_delete`, `group_delete`, `sender_delete` and `iveo_factory_reset` (and so the Selve Configurator) remove the device with its entities when the gateway has deleted the entry. With 3.5.0 it became unavailable and had to be deleted by hand. Custom names and areas of the device are dropped, otherwise Home Assistant would give them to the next entry with the same id. Entries deleted elsewhere still become unavailable and can be deleted in Home Assistant.

## [3.5.0] - 2026-12-23

### Added
- **Transmitters are devices with an event entity.** Every transmitter ("sender") stored in the gateway appears with one event entity that shows the last key: up, down, stop, intermediate position 1/2 (called or saved), the AUTO/MAN switch and SELECT. Wall switches and remotes can trigger automations without listening to `selve_event`, which stays as it is.
- **New actuators, groups, IVEO channels and transmitters are usable without a reload** when they are created through the services, including a transmitter that was just taught in. A rewritten group uses its new members at once (it drove correctly, but the states of the old members were refreshed), and a new label is shown at once.
- **Deleted entries can be removed.** Their entities become unavailable immediately, and Home Assistant now offers to delete the device. Before, the covers looked usable until the next reload and their devices could not be removed at all. The gateway itself and entries it still has cannot be deleted this way.

### Fixed
- **Refused commands are reported.** Covers raise an error and the drive, group, save-position, `set_events` and `reset` services return `state: false` when the gateway refuses a command, reports a fault or does not answer. Until now they always reported success. A command that a newer one replaced is not an error. **Automations now stop at a refused cover command unless `continue_on_error` is set.**
- **No more duplicate covers after a restart while a cover is moving.** An event during the start changed the unique id, so Home Assistant created a second set of entities and the original ones were unavailable. Leftover duplicates can now be deleted as devices.
- Services called while the gateway is not loaded report that instead of claiming success (`reset` did not return for up to 30 s). They also exist before the first successful connection.
- A missing serial port gives a readable error in the services instead of "unknown error".
- Changing the port while the integration is waiting for its next connection attempt takes effect immediately.
- `device_move_pos`, `device_set_value` and `device_set_target_value` reject values outside 0-100. Position 150 was sent to the gateway as an invalid number.
- `iveo_get_repeater` returned `NONE` whatever was configured.
- `iveo_command_manual` updates the position of the cover. It stayed "open" after a DOWN.
- `device_scan_result` reports an error when the gateway does not answer. It returned the result of an earlier search.
- The duty-cycle sensor becomes unavailable when the connection is lost, like all other entities.
- Groups no longer query the actuator that happens to have the same id, and their attributes `value` and `targetValue` are empty instead of a made-up 50.
- Unnamed entries are called e.g. "Cover 3" or "Group 1" instead of "None". Existing entity ids do not change.

### Changed
- Only one gateway can be set up. Ids and services do not distinguish between gateways, so with a second one covers were missing and services drove the wrong gateway. Existing entries keep working.
- Requires python-selve-new 2.6.1.

## [3.4.2] - 2026-12-21

### Fixed
- **`group_write` puts the chosen actuators into the group.** It used their position in the list instead of their ids: "3,5" wrote the actuators 1 and 2. Ids outside 0-63 and non-numbers are rejected now; a list is accepted as well as a comma-separated text.

### Changed
- `group_read` also returns the member ids as a list (`ids`), next to the raw mask.

## [3.4.1] - 2026-12-17

### Fixed
- **IVEO covers keep their position across restarts and reloads.** IVEO is one-way, so the gateway does not know where the cover is, and every restart showed it as open. The last known position is now restored, including "unknown" after a stop halfway. The first start after this update has nothing to restore yet, so it still shows open until the cover is driven once. Commeo covers are not affected, their position comes from the gateway.

## [3.4.0] - 2026-12-17

### Fixed
- **Covers no longer start moving again after a stop.** This affected Selve groups and IVEO covers, and Commeo covers that were stopped by an obstacle or a wall switch right after starting (python-selve-new 2.6.0).
- **Services can no longer move the wrong cover.** `device_move_pos`, `device_move_step_up`/`down` and `device_save_pos1`/`2` accepted type IVEO but drove the Commeo device with the same id. They now reject it.
- **`device_move_step_up`/`down` use the angle you enter.** 10 degrees was sent to the motor as 1820. **Automations that compensated for this with other values need to be changed.**
- **Changing the serial port in the options works.** It left the integration broken until Home Assistant was restarted.
- A failed setup closes the serial port before the retry, and a reload no longer leaves the old connection sending commands in the background.
- If the gateway briefly disappears, another USB stick (Zigbee, Z-Wave) is no longer mistaken for it.
- Services no longer crash when an optional field is missing, the gateway does not answer or the id does not exist; they report a readable error. Type COMMEO works in all services that offer it.
- Labels the gateway cannot store (more than 23 bytes, or containing `& < > " '`) are rejected with a message.
- `set_events`, `sensim_drive` and the scan/teach result services work.
- Positions are no longer often 1 % too low.

### Changed
- The config and options flow check that a Selve gateway answers on the chosen port.
- The type of the drive services defaults to DEVICE and only offers types that can be driven. The default state of `device_set_state` was invalid and is now `UNKOWN` (the library's spelling).
- All 99 services are translated (English, German).
- Requires python-selve-new 2.6.0.

## [3.3.20] - 2026-12-08

### Fixed
- **Binary sensors report `on`/`off`**: they wrote raw library values (`True`, `False`, `DayMode.DAY`) as their state, so automations waiting for `on` (e.g. wind alarm) never triggered. **Automations or templates that worked around this by checking for `True`/`False` need to be changed to `on`/`off`.** "Day Mode" is `on` during the day, `off` at night, dawn and dusk; the exact value is in the new `day_mode` attribute.
- "Unreachable" uses the device class `problem` instead of `connectivity`, where `on` means *connected* - the opposite of what the sensor reports.
- Entry setup waits for its platforms. Forwarding them in a background task made Home Assistant raise an error when they took longer than the rest of the setup.

## [3.3.19] - 2026-10-13

### Fixed
- **Covers that the gateway confirmed but that never moved are now driven again.** The 3.3.18 fix only caught commands the gateway explicitly reported as failed. At sunrise, with all covers opening within a few seconds, the gateway instead confirmed the command and logged "COMMEO: Radio line is busy" separately — the living room and office covers stayed closed while Home Assistant showed them as open. The underlying cause was that drive commands for several covers left the gateway only ~50 ms apart, so the radio overwrote or dropped them. Radio drive commands are now sent at least 1 s apart, and after an open, close or set-position command the library checks a few seconds later whether the cover actually moved toward its target and re-sends the command if it did not (python-selve-new 2.5.20). Step commands and the stored intermediate positions are never repeated. A morning burst of five covers now takes about 15 s instead of a fraction of a second.

### Changed
- Requires python-selve-new 2.5.20.

## [3.3.18] - 2026-10-09

### Fixed
- **Covers no longer stay put when several are driven at once.** When an automation moved two or more Commeo covers at the same moment, the gateway reported "COMMEO: Radio line is busy" and one of them never moved, while Home Assistant showed it as open. Commands the gateway reports as failed are now re-sent automatically, up to two times and staggered so they do not collide again (python-selve-new 2.5.19).

### Changed
- Requires python-selve-new 2.5.19.

## [3.3.17] - 2026-10-05

### Fixed
- Covers and binary sensors link to the gateway device via `via_device_id` instead of the deprecated `via_device` (HA warned on every start; `via_device` stops working in Home Assistant 2027.8). Older HA versions without `via_device_id` keep using `via_device`.

## [3.3.16] - 2026-10-04

### Fixed
- **IVEO pairing works again** (#50): `iveo_teach`, `iveo_learn`, `iveo_command_manual` and many other services crashed with `'bool' object has no attribute 'executed'` whenever the gateway did not answer or rejected the command — the services showed "Unknown error" and no IVEO device could be registered. They now return `state: false` instead (python-selve-new 2.5.18).
- **Open/close stay usable on IVEO covers** (#45): IVEO never reports its position, so after a restart HA guessed "open" for a closed screen and greyed out the open button. IVEO covers and groups now declare an assumed state, so both buttons are always available.
- **No more log flood from "COMMEO: Command overwritten"** (#48): the gateway's own diagnostic messages were written to the HA log as warnings/errors. They are logged one level lower now, "Command overwritten" (normal when a newer command replaces a pending one) only at debug level (python-selve-new 2.5.18).

### Changed
- Requires python-selve-new 2.5.18.

## [3.3.15] - 2026-07-30

### Fixed
- **IVEO covers no longer stay in "opening"/"closing"** (python-selve-new 2.5.17): IVEO is one-way — the gateway only confirms that it transmitted and never reports that the motor stopped. The movement state set from that acknowledgement was never cleared, so a shutter driven twice a day appeared to be moving for hours. A travel timer in the library ends the state now.

### Changed
- Requires python-selve-new 2.5.17.

## [3.3.14] - 2026-07-26

### Fixed
- **Home Assistant retries the setup again**: `async_setup_entry` raised `PlatformNotReady`, which HA only handles on platform level — on entry level it meant the integration stayed dead after a failed start (e.g. gateway briefly missing from the USB bus) until someone reloaded it by hand. It now raises `ConfigEntryNotReady`.
- **Cover commands report failures**: open/close/stop/set position now raise `HomeAssistantError` with the device name instead of letting a library exception surface as a bare "unknown error" and aborting automations with a raw traceback.
- **Group covers no longer claim a position they don't have**: groups reported a hardcoded 50%, which made `is_closed` permanently `False` — every automation or template checking a Selve group was silently wrong. Groups now report an unknown position. Commands are unaffected.
- Adding the same serial port twice is rejected (`unique_id`), instead of creating a second entry fighting over the same gateway.
- Changing the port in the options no longer triggers two overlapping reloads on the same port.
- Binary sensors expose `selve_device_id` again (`device_state_attributes` has been ignored by HA since 2021.12); the same dead property was removed from covers.
- `async_migrate_entry` passes the new version to `async_update_entry` instead of assigning `config_entry.version` directly.

### Changed
- Requires python-selve-new 2.5.16 (correct gateway acknowledgements, response-to-request matching, link-state notifications).

## [3.3.13] - 2026-07-26

### Fixed
- **Reloading the integration works again**: `async_unload_entry` and the gateway's `async_reset()` both unloaded all three platforms — the second unload made every reload fail with `require_restart` and left all entities unavailable until a full Home Assistant restart. Platforms now unload exactly once.
- **Entities go unavailable when the gateway is dead** instead of showing frozen state: availability of covers, sensors and binary sensors is now bound to `Selve.connected` (python-selve-new 2.5.15). During the 2026-07-25 gateway hang, covers showed a stale "opening" for 12+ hours and swallowed commands without any visible failure — that state is now visibly "unavailable".
- Cover position handles the library's new "position unknown" (`None`) — no more phantom 50% jumps after stops, no crash on unknown positions.

### Changed
- Requires python-selve-new 2.5.15 (gateway-hang self-recovery — see its changelog).

## [3.3.12] - 2026-06-17

### Added
- **More reliable IVEO covers** (python-selve-new 2.5.14): IVEO is one-way (no motor feedback), so a lost RF telegram silently left the shutter where it was while HA showed it moved — the cause of "kitchen sometimes doesn't react". IVEO drive commands now repeat the telegram (handsender-style), check the gateway's send acknowledgement, and wait out a blocked duty cycle instead of firing into it.
- **Gateway RF duty-cycle sensor** (diagnostic): exposes the 868 MHz airtime utilization with a `sending_blocked` attribute, so multi-cover scenes hitting the duty limit are visible and usable in automations.

### Fixed
- Unload path only ever unloaded the `cover` platform (it iterated `PLATFORMS=["cover"]`), so `binary_sensor` entities were never properly torn down on reload. All platforms (`cover`, `binary_sensor`, `sensor`) now unload correctly.

## [3.3.11] - 2026-06-12

### Fixed
- Device registry deprecation warnings ("passes a non-string value of type CommunicationType as model"): `device_info` now passes `model` as string (`.name`) and `sw_version` as string. The enum values would stop working in Home Assistant 2026.12.

## [3.3.10] - 2026-06-12

### Fixed
- **No more "Serial: no data for 60s — reconnecting" every minute**: python-selve-new 2.5.13 sends a keepalive ping after 30s of link silence, so the serial idle-reconnect only fires when the port is actually dead. This also closes a window in which gateway events (e.g. covers moved via physical remote) could be silently lost during the periodic reconnect.

## [3.3.9] - 2026-06-12

### Changed
- **python-selve-new 2.5.12**: response-paced serial transmission instead of a fixed 100ms delay per command — device discovery at startup is roughly 3x faster, commands run at gateway speed (~30-40ms). Gateway error replies no longer stall service calls for 10+ seconds.
- **Per-device state updates**: cover and binary_sensor entities now only write their state when *their own* device changed. Previously every gateway event triggered a state write on every Selve entity (N entities x M events during movement).
- Removed the redundant per-entity `DeviceGetValues` round-trip in `async_added_to_hass` — values are already fresh from gateway discovery at startup.
- Removed per-access debug logging in the binary_sensor `state` property (log spam, string building on every state machine read).

## [3.3.8] - 2026-05-13

### Fixed
- `selve_event` not JSON serializable: event data contained `untangle.Element` objects (e.g. `response.name` for log events), `LogType` / `ParameterType` enums, and similar non-JSON types. Added `_serialize_event_value` helper that converts enums to `.name`, untangle elements to `.cdata`, and recursively handles lists/tuples, so the HA recorder no longer logs `Type is not JSON serializable: Element` warnings.
- `device_scan_result` service always returning empty: `scanResult()` always times out because the library's dispatch loop intercepts `DeviceScanResultResponse` (to fire the event callback) and returns `True` instead of the response object, leaving the sync future unresolved. The fix caches the last scan result in `_event_callback` (`self._last_scan_result`) and returns it from the service when the direct poll fails.

## [3.3.7] - 2026-05-13

### Fixed
- `device_scan_result` service crash: `scanResult()` can return `False` when no scan is running; accessing `.foundIds` on a boolean caused `AttributeError`. Now guarded — returns empty idle result when response is not an object. (fixes #42)
- Iveo cover tilt/intermediate positions: `OPEN_TILT`, `CLOSE_TILT`, and `STOP_TILT` features were missing from `supported_features` for Iveo devices, so HA never exposed the tilt buttons. The underlying `moveDevicePos1` (POS1) and `moveDevicePos2` (POS2) commands were already implemented in python-selve-new. Removed misleading `SET_POSITION` from Iveo features (mapped to up/down only, not real positioning). (fixes #22)

## [3.3.0] - 2026-02-11

### Added
- **82+ new services** covering the complete Selve USB-RF Gateway protocol (99 total):
  - Firmware management: `firmware_get_version`, `firmware_update`
  - Gateway parameters: `get_temperature`, `set_duty`, `set_rf`, `command_result`
  - Device position saving: `device_save_pos1`, `device_save_pos2`
  - Device movement: `device_move_pos` (move to percentage)
  - Device state control: `device_set_value`, `device_set_target_value`, `device_set_state`
  - senSim support: `sensim_get_ids`, `sensim_get_config`, `sensim_set_config`, `sensim_get_values`, `sensim_set_values`, `sensim_get_test`, `sensim_set_test`, `sensim_set_label`, `sensim_drive`, `sensim_store`, `sensim_delete`, `sensim_factory`
  - IVEO enhancements: `iveo_command_result`, `iveo_set_config`, `iveo_get_config`
  - Sender management: `sender_teach_start`, `sender_teach_stop`, `sender_teach_result`, `sender_get_ids`, `sender_get_info`, `sender_get_values`, `sender_set_label`, `sender_delete`, `sender_write_manual`, `sender_update_values`
  - Sensor management: `sensor_teach_start`, `sensor_teach_stop`, `sensor_teach_result`, `sensor_get_ids`, `sensor_get_info`, `sensor_get_values`, `sensor_set_label`, `sensor_delete`, `sensor_write_manual`, `sensor_update_values`
- All services support `SupportsResponse.OPTIONAL` for return data
- Gateway event firing for device, sensor, sender, duty, and logging events

### Fixed
- **Group name bug**: Group discovery now correctly reads the actual group name instead of the XML-RPC method name (`selve.GW.group.read`)
- **IVEO teach/factory_reset**: Now correctly pass the device `id` parameter
- **Device set_value/target_value/state**: Added missing `await` for synchronous gateway operations
- **Group write**: Properly casts name to `str` before sending
- **Duty/RF responses**: Removed leaked XML method name from service response data
- **services.yaml**: Added 8 missing required fields (id, activity parameters)

### Changed
- Requires `python-selve-new==2.5.0`
- Removed bundled library approach (`sys.path` hack) — now relies on pip-installed dependency via HACS

### Removed
- **`switch_dir` option**: The direction reversal option has been removed as it did not work correctly

## [3.3.1] - 2026-02-11

### Added
- **`open_close_fix` option**: New integration option that clamps position values near boundaries — values 0–1% are reported as 0% (fully closed), 99–100% as 100% (fully open). Disabled by default. Fixes [#41](https://github.com/Kannix2005/homeassistant-selve/issues/41)

### Removed
- **`switch_dir` option**: Removed the broken direction reversal option from integration settings

## [3.2.0] - 2025-01-15

### Added
- Initial comprehensive service coverage
- Cover entities for Commeo, Iveo, and Group devices
- Auto-discovery via USB serial ports
- Position inversion option (`switch_dir`)

See git history for earlier changes.
