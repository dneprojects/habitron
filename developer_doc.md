# Developer changelog

Detailed, technical changelog for developers. End-user-facing release notes live
in [`CHANGELOG.md`](CHANGELOG.md) as concise one-liners; this file keeps the full
rationale and implementation detail for each release.

## Unreleased

- `nets.py` passes `trial` of `desired.json` on in `habitron/wake_word_model`:
  `min_false`, `false_factor` and `min_calls`, finite numbers above 0. Always
  present beside a net, null unless the stage is `shadow`. With it the new net
  decides and the one under `active`, or the shipped one, runs along.
- An unusable `trial` becomes null instead of making the whole wish unusable: the
  net itself is good, so it runs along without deciding, as before.
- A change of `trial` alone is a new wish and is sent at the next look.
- A number too large for a float no longer raises an OverflowError in the check
  of a net; the wish is unusable then, like one with any other wrong value.

## v3.5.5b2

- `PUT /v1/devices` carries `module` only for panels of a hub that is an app of
  this machine (`is_addon`, now known to the provider). The hub app looks the
  address up among its own modules, so the address of a panel at another hub
  gave the name of an unrelated module. The field is left out, not empty.
- An entry stored by 3.5.5b1 keeps its address until its panel registers again.
  The panel stays on the list meanwhile, so no running training is cancelled.

## v3.5.5b1

- Needs habitron_client 2.11.0 (`send_training_info()`).
- New package `smart_training`. `app.py` starts and stops the Smart Training app through the
  Supervisor (`aiohasupervisor`; `hassio` is an after-dependency now). Only for a
  hub that is an app of this machine: `is_addon`, and its slug, once known, must
  be among the installed apps. The app has `boot: manual`, so nothing else starts
  it after a host restart.
- Wanted while `router.modules` holds a module with `is_touch`, reachable or not.
  An empty module list changes nothing.
- Checked after setup, on every Supervisor event of the app and every 5 minutes
  (new installation, lost event, Supervisor error).
- The user's stop is a change from running to `stopped` that this integration did
  not cause, while the Supervisor is `running`. The Supervisor sets `shutdown` or
  `freeze` before it stops apps for a shutdown or backup. It is kept in
  `.storage/habitron.smart_training` and cleared once the app runs again, which
  also covers a restart or an update of the app.
- An app killed on a stop that took too long reports `error`, just like a crash.
  It is not started again until the next start of Home Assistant.
- `async_step_hassio` took the app's sign-on for the Smart Energy Agent and raised
  a KeyError. It now takes over the data (`training.py`) and aborts, so there is
  no card and no entry of its own.
- The sign-on data are kept in `.storage/habitron.smart_training` (private), not in
  the entry: the address changes with every start of the app, and a change of the
  entry data reloads the hub. Diagnostics show them without the key. A removed app
  is kept as `{}`; removed means missing in the Supervisor's list of apps.
- `hub.py` sends them to the hub inside the setup, while its event server is
  stopped anyway, and at once on a change; `{}` for a removed app. Only to a paired
  app hub: the pairing secret comes from this machine's Supervisor, so the key
  stays on the machine. Hubs up to 4.0.12 answer "Unknown ...", leave the operate
  mode and log the first 64 bytes at debug level. So the key comes last, and they
  are not asked again until the next setup.
- `service.py` runs once per Home Assistant, with the first app hub, and serves the
  panels of all hubs. Handlers and voice runs reach it by dispatcher signals only.
- Clips go to `/share/habitron_training/clips/<stream>/` while an app with interface
  version 1 is signed on, else below `config` as before. Clips collected so far are
  moved at the sign-on; an interrupted move goes on with the next one.
- `reports.py`: `PUT /v1/devices` always carries all panels, also those not
  connected since the restart (kept in the store). Panels without
  `wake_word_base_id` are left out; a panel that takes nets but does not name its
  own yet is still loading and keeps its last entry, since a missing one makes the
  app cancel a running training. Calls that fail are repeated every 5 minutes.
- Pauses: one task per reason sends pause and resume in order and renews the pause
  after 75 % of its time (`voice` 60 s, `backup` 600 s). No caller waits for it.
  Backups are seen through the backup manager of Home Assistant only, not those
  started with the command line of the Supervisor.
- `nets.py` reads `desired.json` of the active wake words every minute and after
  each registration, checks names, values, size and checksum of the net and of the
  one under `active`, and sends `habitron/wake_word_model` when the wish is new to
  the panel. Only to panels with `wake_word_custom_models: 1`. Missing or unusable
  file, or app removed: stage `base`. Share not readable or another interface
  version: nothing, the panel keeps its nets.
- New commands `habitron/wake_word_model_file` (only nets of the current wish) and
  `habitron/wake_word_model_report` (passed on per net; the newest waits for the app).
- Another `api_version` than 1: nothing is controlled, repair issue
  `smart_training_version`.

## v3.5.4

- `HbtnColorLight` stores colour and brightness as extra restore data and takes
  them back when the module reports 0/0/0. A Smart Controller Touch clears its
  RGB status at every start and reports it only on a change, and a restarted
  router starts with an empty mirror, so the bus colour can be missing. The
  state of a light that is off carries no colour, hence the extra data.
- habitron_client 2.10.1: the RGB colour event no longer sets `is_on`. The
  module always reports all five LEDs, and the router raises a colour event for
  each one that differs from its mirror, also for LEDs that are off. On and off
  have events of their own, sent before the colour event.
- `ModuleFaultRepairFlow` showed the menu `confirm_power_cycle_alone` without an
  `async_step_` method of that name; HA's flow manager rejects such a step
  (since 3.4.10b1). The step now exists and shows the same menu. The fault
  dialogs are tested through the repairs HTTP API, as direct step calls skip
  that check.

## v3.5.3

- ekey finger byte (habitron_client 2.10.0, `decode_press`): bit 7 = user
  disabled, bit 6 = finger not released for the user, bits 0-5 = finger
  number; identity or finger 255 = unknown finger. Until now every byte > 10
  was read as "user disabled" (id negated, byte - 128), so 0x42 (finger 2, not
  released) showed as finger -62 of a disabled user.
- `Finger.user`/`Finger.value` are decoded now, `Finger.access` holds the
  outcome. `event.py` no longer decodes on its own.
- New ENUM sensor `ekey_access` on the identifier member. The poll sets the
  finger member quietly (its listeners mean a press) and fires the identifier
  sensor when only the outcome changed.
- `EkeyUserEvent` fires only for `granted`: device triggers of a user must not
  run for a disabled user or a finger that is not released.
- `FingerDetected` payload gains `access`; `user` is never negative.
- `_ekey_user_name`: `USER_ERROR` is gone, 255 is `USER_UNKNOWN`.
- Protocol knowledge moved to habitron_client 2.10.0: no module type codes,
  member type codes, mode-byte masks or fault bits are left in the platforms.
  Modules answer `is_controller`, `is_touch`, `is_ekey`, `is_gsm`,
  `has_display`, `has_color_leds`, `climate_units`, `climate_dual`,
  `climate_mode`, `switchable_leds`, `dimmer_of()`, `cover_outputs()`,
  `shutter_number()`, `climate_sensor()`/`climate_setvalue()`; members answer
  their role (`is_switch`, `is_pulse`, `has_tilt`, `is_counter`, ...).
  `MODULE_MODELS`, `is_controller()`, `TYPE_*`, `DISPLAY_TYPES` and
  `GSM_TYPE` are gone; the device model is the library's `mod_type`.
- Mode selects keep options by the library's keys (`decode_daytime`,
  `decode_alarm`, `decode_group_mode`, `GROUP_MODES`); climate modes are
  `CLIMATE_MODES` keys, which equal `HVACMode` values. Restart of all modules
  uses `restart_all_modules()`; the service keeps 255 for "all".

## v3.5.2

Stable release of 3.5.2b1. Since b1 only type annotations in `light.py` and
`ws_provider/provider.py` changed (mypy 2.5).

## v3.5.2b1

- Hub-triggered reload: `send_network_info` passes `entry_id` (habitron_client
  2.9.0, fourth length-prefixed field, ignored by older hubs). After a
  transfer, saved settings or a restore the hub calls
  `homeassistant.reload_config_entry` with it once it is back in operation
  mode and idle for 10 s. An app hub reloads with the Supervisor token and
  gets the info without a token; an external hub only with one, as older hubs
  would replace their stored token with an empty one.
- `reload_config_entry` is an admin service: the token field asks for an
  administrator's token. `_token_owner_ids` is unchanged (it only gates
  `habitron.update_entity`).
- No reload loop: setup only reads the bus; `reinit_hub`, `send_network_info`
  and `send_devregid` do not count as writes on the hub (confirmed by the hub,
  5d71673).

## v3.5.1

Stable release of 3.5.1b1, no code changes since b1.

## v3.5.1b1

- Module product names, as in the Smart Hub (8d39d01) and habitron_client
  2.8.0: `MODULE_MODELS` now covers every type, so the device
  model no longer depends on the library's `mod_type`. Unmapped types (e.g.
  FanMatrix 1e 28) keep `mod_type`.
- Platforms pick modules by type code, not by `mod_type`: `const.TYPE_TOUCH`,
  `TYPE_COMPACT`, `TYPE_SENSOR`, `TYPE_COM_E`, and `_helpers.is_controller(typ)`
  (01 xx or 32 01, the former "Smart Controller" prefix incl. Mini). The
  integration therefore runs with habitron_client 2.7.4 and with the renamed
  library alike.

## v3.5.0

Stable release of 3.4.10b1–b6, no code changes since b6.

## v3.4.10b6

Decisions from the review (1, 2, 4); 3 waits for 3.4.10 stable.

- Names from translations instead of fixed English words. Module sensors
  Temperature/Humidity/Illuminance have no name of their own, so HA takes the
  device class name; Temperature ext. is `temperature_external`, Wind and
  Airquality use their existing keys. Router sensors: `channel_current` and
  `time_out` with `{channel}`, `supply_voltage` with `{voltage}` taken from the
  bus name ("Voltage 24V" -> "24V"); descriptions carry `placeholders_fn`.
  Unnamed outputs: `HabitronEntity._name_from_bus` sets the bus name, else the
  translation key with `{nmbr}` (`output`, `dimmed_output`, `analog_output`;
  the latter two keep their icons). Covers `cover`, SMS targets `sms` with
  `{name}`. The module firmware update drops its name and takes the device
  class name. Unique ids and registry names are unchanged.
- Options flow: only panel user and panel unbinding, no connection test, no
  entry data written. Reconfigure: the token is a password `TextSelector`
  without default; empty keeps the stored token, `remove_token` (shown only
  when a token is stored) sets it to "". The options' error and abort strings
  are gone.
- Websocket: `call_announcement` (`invalid_format`, `not_found`,
  `announcement_failed`), `update_media_state` (`not_found`) and
  `media_next_track`/`media_previous_track` (`not_found`,
  `media_command_failed`) answer with `send_error` instead of a result with
  `{"success": False}`; success is an empty result. The app sends these
  without awaiting the result and ignores the codes (checked with the Flutter
  session, every app since 1.2.9). `voice_pipeline_end` for an ended pipeline
  stays an acknowledge: the run may end first.
- Open (decision 3): protocol knowledge (sensor names, router rails, member
  types) moves into habitron_client 2.8.0 after 3.4.10 stable; the library
  release needs explicit approval.

## v3.4.10b5

Cleanup from the core review learnings.

- `HabitronEntity` is the base of the member entities: binary sensors (inputs,
  motion, rain, states), switched and colour lights, setpoint and analog output
  numbers, events and switches. It sets device info, `_nmbr`, the context and
  disables a member with negative type; it follows the member unless the class
  sets `_follows_member = False` (polled inputs, motion, rain). Pushed changes go
  through `_handle_member_update`, which the events override. Covers stay apart:
  their negative type means reversed direction, not disabled.
- No icons in code any more. Colour LED corners 1-4 have keys of their own
  (`color_corner_<n>`, `_named`) so `icons.json` gives each its arrow; other
  numbers keep `color_corner`. The LED switch icons are state icons of
  `led_white`/`led_red`. The dead `text.ekey_user`/`ekey_finger` icons are gone;
  a test checks every `icons.json` key against `strings.json`.
- Panel client sensors are `CLIENT_SENSOR_DESCRIPTIONS` with translation keys
  `client_<key>`; unique ids unchanged.
- The SMS target id move (number text to number index) is part of
  `_uid_scheme_rule` instead of a routine in the notify platform: it chains onto
  the older `Mod_..._sms...` rewrite and runs with the other id rules before
  the platforms. `real_setup` takes `prepare` for registry entries of a former
  version.
- Log level selects: `EntityCategory.CONFIG`.
- ekey user name: the library's `USER_UNKNOWN` and `USER_ERROR` map to `None`;
  a disabled entry keeps the library's `-disabled` suffix. The raw identifier
  sensor still shows 255 for a reader error.
- `_area_name` returns `None` without a matching bus area, and the hub gets no
  `suggested_area`. HA also builds new entity ids from the area name, so the
  fallback gave English `house_` prefixes. Existing devices keep their area.
- Websocket handlers that await nothing are `@callback` functions instead of
  `@websocket_api.async_response` coroutines, so they run without a task.
- Satellite without private base-class API: the listening signal follows the
  entity's own state change events instead of overriding `_set_state`
  (`async_write_ha_state` is final); `set_idle` uses `tts_response_finished`;
  `async_stop_run` is gone, since cancelling the run task already cancels the
  awaited `_pipeline_task`. A question is wrapped in `async_internal_ask_question`:
  an own `asyncio.Event` ends it with core's `no_answer` when the panel never
  replies, instead of setting `_ask_question_future`. States are compared as
  strings, since `AssistSatelliteState` is not exported.
- Climate and setpoint number share one `SetValue`. Writing it now calls
  `notify()` instead of only `async_write_ha_state()`: the next poll sees no
  change, so the other entity was never told.
- `HabitronWebRTCProvider.async_fail_requests(stream_name=None)` fails open
  WebRTC answers and snapshots of one panel (disconnect) or all (`async_close`)
  with `webrtc_no_active_client`. Snapshot requests now record their stream.
  Before, a snapshot waited 5 s after a disconnect, and an unload left both
  kinds waiting for their timeout.
- CPU frequency suggests GHz with display precision 1. HA keeps the unit an
  existing entity was registered with, so only new entities change; users of
  the old Hz version set the unit in the entity settings.
- Dead code removed: `HbtnCoordinator.rtr_id`, `previous_devices`, `config`,
  `manufacturer`, `online` (also in diagnostics), `async_update`,
  `get_version`; `RESTART_RTR`, `FILE_MOD_NMBR`, `_MOD_FILE_SCHEMA`; the
  `system_health_info` import in `__init__`; `SCTouchAppUpdate.release_notes`
  (RELEASE_NOTES is not a supported feature).
- Narrow excepts: next/previous track and the media browse catch
  `HomeAssistantError`; the try/except around plain attribute assignments in
  `update_from_client` is gone.
- Routine info logs are debug now (media player, camera, provider, satellite,
  handlers, hub ip and mode, app update creation).
- `handlers.py`: comments that restated the code removed, wrong docstrings
  fixed. quality_scale.yaml justifications updated.

## v3.4.10b4

Fixes from a review against the core PR #174185 review comments.

- `HbtnClimate`: the humidity sensor is found by name; the Mini has air
  quality at index 3.
- Translations: `module_health` added to en.json; `discovery_confirm` step and
  `flow_title` added. en.json and de.json no longer contain `[%key:…]`
  references, which only core's translation build resolves; a custom component
  shows them literally. `test_translations.py` checks equal key sets and no
  references.
- Reconfigure: `async_update_and_abort`; the update listener reloads a loaded
  entry, an entry without listener (setup retry) gets `async_schedule_reload`.
  `async_update_reload_and_abort` reloaded twice and logged a report_usage.
- `_helpers.NewEntityAreas` replaces `HbtnAreaMixin` and
  `async_known_unique_ids` on all platforms (sensor's own copy too): the
  deviating area is stamped on registry creation, so a disabled-by-default
  entity gets it; deleted entities count as known, so their restored area
  stays; `propagate` (switch) moves hidden same-named device entities along.
- `HbtnState` subscribes to its member: `router.states[1]` changes on polls
  without a CRC change.
- `habitron/report_state` sends the dispatcher signal
  `habitron_device_report_<stream>` instead of the bus event
  `habitron_device_update`; the recorder stored every report.
- `habitron/webrtc_candidate`: optional fields default to None.
  `habitron/webrtc_answer` with `sdp: None` fails the offer at once.
- `habitron/voice_pipeline_end` drops one queued chunk if the queue is full,
  instead of blocking on `put`; a full queue warns once per run.
- `respond_no_text_recognized`: the text comes from
  `exceptions.not_understood` in the language of the run (`RUN_START` data,
  English fallback); the task is cancelled when the entity is removed.
- Not changed: a hub without LAN MAC is still accepted for a bound entry (test
  `hub-without-mac`).

## v3.4.10b3

- `wake_word_samples.store_sample`: a clip with `meta.kind == "near_miss"`
  goes to the subfolder `near_miss` and is pruned there on its own; every
  other kind, or none, stays in the panel folder. Both keep `MAX_SAMPLES`.

## v3.4.10b2

- `HbtnAssistSat.on_pipeline_event`: `not_recognized_retry` (announce
  "Wie, bitte?" and `voice_activate_request`) is gone; on a false wake word it
  looked like a second trigger. `stt-no-text-recognized` now announces "Das
  habe ich nicht verstanden." only if `STT_VAD_START` came after the run's
  `STT_START`, otherwise the run ends quietly; this error is no longer logged
  as an error. Questions are unchanged.

## v3.4.10b1

- `habitron/voice_pipeline_finished` carries `text_recognized` and
  `intent_recognized` (bool, null while unknown), noted by `PanelRun.on_event`:
  STT start sets both false, STT end with non-blank text sets the first,
  intent end with a `response_type` other than `error` sets the second. The
  recognized text stays in HA. Apps up to 1.5.5 ignore the fields.
- New command `habitron/wake_word_sample` (`sample_id` matching
  `[A-Za-z0-9_]{1,100}`, `meta` dict, `audio` base64 WAV), only from a
  registered panel: `wake_word_samples.store_sample` writes `<sample_id>.wav`
  and `.json` (meta unchanged) to `config/habitron/wakeword/<slug of stream>`
  in the executor, overwrites a repeated id and drops the oldest ids beyond
  500. Errors: `invalid_format` (id, base64), `storage_failed` (OSError).

## v3.4.9

Stable for 3.4.9b16, unchanged.

## v3.4.9b16

- Options flow field `unbind_panels` (multi-select, only with bound panels
  of a loaded hub): `PanelBindings.async_unbind` drops them; the field is
  popped before the entry update, so it is never stored.

## v3.4.9b15

- `PanelBindings.allows`: admin, option `panel_user` or the bound user, as
  documented; the option no longer overrides the binding. An unbound panel
  binds its first user only without `panel_user`.
- `async_bind` keeps an existing binding when the panel user registers.
- Refusals always raise `panel_user_changed_<stream>` (was skipped with
  `panel_user`); `bound` falls back to the panel user.

## v3.4.9b14

- `hbtn_event` drops its own single/long press labels: the frontend falls back
  to the `event` button device-class texts. English finger names capitalized
  ("Left ring finger"); fingers have no standard texts.

## v3.4.9b13

- `sc_system_command` raises `unknown_device` (ServiceValidationError) for a
  target that is no device ID; it was skipped silently (a device name passed).
- `async_send_system_command` returns False without a connection; the service
  raises `panel_not_connected` (HomeAssistantError) with the module name.

## v3.4.9b12

- `PanelBindings.async_bind` deletes the panel's refusal issue: an allowed
  user serves the panel again (it stayed until a fix flow, restart or removal).
- Panel user fix flow is a menu: `allow` binds, `decline` drops the issue and
  remembers (stream, user) in memory, so the retrying panel does not raise it
  again until restart.
- Refusal placeholders carry the quotes ('gast'): in the frontend's ICU
  messages an apostrophe before `{` escapes the placeholder.

## v3.4.9b11

- Announcement ends are credited in order: each URL sent to an app >= 1.5.0
  owes one `tts_playback_finished`; a report goes to the oldest owed URL, also
  one that already timed out, so a late report cannot end a later
  announcement. Owed ends of timed-out URLs sent on an earlier connection are
  dropped (lost with it); an unsent URL owes nothing. No age limit: the app
  reports every URL, also on errors, and may play one for up to 10 min.
- Router system error issue: restart advice removed (no help for F1 module
  communication timeouts).
- `register_stream` refuses (`not_ready`) a panel whose stream matches no
  Touch module of a loaded hub, instead of parking it at the first hub without
  a module; the app retries (2 to 60 s) and lands at its hub once loaded. A
  warning names the known streams, once per stream and only while every
  Habitron entry is loaded. `HabitronWebRTCProvider.panel_streams()`.
- `SCTouchAppUpdate` searches the APK directories again when the panel gets a
  new websocket connection (`register_stream`); version reports and
  disconnects only refresh the shown version. An app hub copies its bundled
  APK at start, so a panel reconnecting after a hub update sees it at once.

## v3.4.9b10

- `async_start_conversation` sends `habitron/voice_activate_request` (the
  panel's own start request, as button and retry use); the app never handled
  `habitron/voice_start_streaming`, so no reply run started. App 1.5.2 starts
  it at once, even during playback, so it must follow `tts_playback_finished`.
- `voice_pipeline_start` payload is the panel's audio format
  (`sample_rate`, `sample_width`, `channels`), ignored.
- `ask_question`: no "Wie, bitte?" retry while a question waits (it cancelled
  the question); a 15 s watchdog after the activate request resolves the
  question with `None` if no run starts; a run that ends unanswered resolves it
  too. Refused or ignored `voice_pipeline_start` logged at info.
- Update entities: installed = latest when no newer file is offered, so the
  firmware and app versions no longer show unknown; app version set at
  `register_stream`.

## v3.4.9b9

- Assist satellite selects `AssistPipelineSelect` / `VadSensitivitySelect`
  (`{uid}-pipeline`, `{uid}-vad_sensitivity`), used by the base class.
- Wake words: `register_stream` and `habitron/wake_words` carry `wake_words`,
  `active_wake_words`, `max_active_wake_words`; `habitron/set_wake_words` sets
  the model (5 s confirmation). Select `{uid}-wake_word`; satellite
  configuration from the panel's report.
- Panel websocket schemas accept unknown top-level keys.

## v3.4.9b8

- `get_module_errors()` switches the router to client/server mode on the hub,
  so the coordinator reads it once when a router fault starts and caches the
  text until the router reports healthy again.
- "Client forced voice pipeline abort" is logged at info.

## v3.4.9b7

- Router issue: `HabitronClient.get_module_errors()` (habitron_client 2.7.4)
  fills the `{errors}` placeholder with address, name and fault codes.
- `async_announce` waits for one `habitron/tts_playback_finished` per URL when
  the panel app reports version 1.5.0 or later (15 s / 70 s limits); older
  apps get preannounce, 0.2 s, main, without waiting.
- `voice_pipeline_start` ends a run that only waits for playback.

## v3.4.9b6

### Cleanup and satellite
- Sensors driven by entity descriptions; shared area helper in binary_sensor
  and event; dead WebRTC provider registration removed; comments trimmed.
- habitron_client 2.7.3: `sys_ok` false only for an explicit fault flag.

### Assist satellite on HA's satellite API
- Panel runs go through `async_accept_pipeline_from_satellite`; the base class
  sets the state, keeps the conversation id and the extra system prompt of
  `start_conversation`, and supports `ask_question`.
- `ws_provider/voice_pipeline.PanelRun` streams the TTS audio from the
  pipeline events; panel messages are unchanged.
- `async_announce` waits for `habitron/tts_playback_finished` (10 s for the
  preannounce, 60 s for the announcement); after a pipeline answer the same
  message calls `tts_response_finished`.

## v3.4.9b5

### Review of the platforms outside the core PR
- Actions: `hub_restart`, `hub_reboot`, `mod_restart` (default all modules),
  `rtr_restart`, `sc_system_command` via `async_register_admin_service`;
  `update_entity` for admins or the owner of a hub entry's `websock_token`.
  Actions are registered once in `async_setup`.
- `_helpers.habitron_command` maps `HabitronError` of entity commands to
  `command_failed`; services use the same key.
- Panels: `ws_provider/binding.py` stores the HA user per stream name
  (`habitron.panel_users.<entry_id>`); admins, the option `panel_user`, or the
  bound user are accepted, others get `panel_user_not_allowed` and the fixable
  issue `panel_user_changed_<stream>`.
- State: values read from the model in properties or set at add time, pushed
  members subscribed, commands sent before the model changes.
- Device triggers only for ekey fingers, firing on a new event timestamp.
- ws_provider: stale disconnects, voice pipeline ownership, TTS cancel and
  WebRTC session cleanup; panel entities available only while connected.
- Update: firmware install keeps versions and re-reads the target; APK URL
  signed (`async_sign_path`, 1 h).
- Diagnostics redact the hub uid inside router and module ids; module fault
  issues are linked to the entry and removed with gone modules.
- GSM notify unique id by number index, migrated in `async_setup_entry`.
- Statistics fix (v2.3) 15 min after setup: counter/timeout units relabelled,
  categorical sensors cleared, recorder repairs removed.

## v3.4.9b4

### habitron_client 2.7.2
- Compact module status: the block stride now follows the length bytes. Hubs up to
  3.6.8 announce 92 bytes for 108-byte blocks, so a dump of 23 or 46 modules
  (23 x 108 = 27 x 92) was read as legacy blocks and the build raised
  "incomplete module inventory". Fixed on the hub side in SmartHub 3.6.9.
- Carries the 2.7.1 fixes: pulse inputs keep their press code, `SeaClient.messages()`
  raises `SeaError` on a handshake timeout.

## v3.4.9b3

### Core review port
Improvements of the closed core PR #174185, in three steps:
- Fixes: initial sensor values in `async_added_to_hass`, host sensors subscribe
  to their members, one bus and one host poll at setup, `local` kept on SSDP
  updates, DNS failure as `host_not_found`, device removal and stale-device
  cleanup only for devices off the bus, client closed on a failed setup.
- HA 2026.12: None-returning entry methods with
  `async_unload_platforms_or_raise`, probatio schemas, setup errors translated
  inside the coordinator, router repair issue with a keep-polling listener,
  `update_protocol_error`, tests on `pytest-homeassistant`.
- Identity: entries bound to the hub LAN MAC (`wrong_hub`, `duplicate_hub`,
  adoption at setup, address matching only for unbound entries), no fallback
  ids, translated sensor names, icons in icons.json, one-time migration
  (minor version 2) that clears the statistics of categorical sensors.

### Button events and discovery
`InputPressed` uses `ButtonEventType` (`long_press_start` instead of
`long_press`); device triggers for `single_press` and `long_press_end` are no
longer offered, stored ones still attach. Ekey events have no device class.
Discovery is `habitron_client.discover_smarthubs` 2.7.0 (Smart Hub app protocol,
UDP 7777).

## v3.4.9b2

### Error messages with their cause
`connect_error`, `connect_refused`, `update_network_error` and
`webrtc_negotiation_failed` pass `translation_placeholders={"error": str(err)}`:
en.json and de.json expected `{error}`, strings.json did not, and the frontend
logged a formatjs `MISSING_VALUE` each time it rendered a retrying entry.
strings.json carries the placeholder now; `test_translations.py` compares the
placeholders of strings.json with en and de.

## v3.4.9b1

### Pairing with the Smart Hub app
Counterpart of stage 2 in SmartHub's `SICHERHEITSKONZEPT_7777.md`. The hub app
posts `{"smarthub": {key_id, secret, mac, serial}}` by Supervisor discovery;
`async_step_hassio` now branches on the key (`sea` as before) to
`_async_hub_pairing`: MAC and a 32-byte hex secret checked (`pairing.clean_mac`,
`valid_secret`, else abort `invalid_discovery`), the entry with that unique id
gets `pairing_secret` (`KEY_PAIRING`) and is reloaded; an older entry keyed by
serial or host is found as the single `local` hub entry (one hub app per HA)
and gets the MAC as unique id too. Without an entry, `hub_pairing_confirm` reads
the hub info with the secret and creates a `local` entry titled with the hub's
host name. No host in the discovery: the hub stays bound to its LAN address and
is reached as `local` as before. The coordinator passes `entry_secret(entry)` to
`HabitronClient(secret=...)` (habitron_client 2.6.0). `HabitronAuthError` maps to
`UpdateFailed`/`ConfigEntryNotReady` with key `pairing_refused` and a repair
issue `pairing_refused_<entry>` (raised and cleared on a change only, cleared by
the next good update or setup); the remedy is "Kopplung zurücksetzen" in the hub
app, whose new discovery updates and reloads the entry. The hub reports
`software: pairing: true` in its info (`HbtnCoordinator.hub_pairs`); an app hub
without it and an entry without secret raises `hub_update_for_pairing_<entry>`
(warning) instead of a version compare, which beta versions would break.
Reconfigure and options flow probe a paired entry with its secret
(`validate_input(..., secret)` → `_async_validate_paired`, signed hub info
instead of the unsigned `test_connection`); the options flow now merges its
input into the entry data instead of replacing it, which dropped the secret. A
hub without LAN port reports no MAC: its local entry is paired all the same, a
new entry needs the MAC. Tests in `tests/components/habitron/test_pairing.py`.

Review fixes: `pairing_secret` is in the diagnostics' `REDACT_KEYS`. The SSDP
step probes the hub on one of HA's own addresses with the local entry's secret
(`_async_local_secret`), an unsigned probe was refused and made the hub ask for
an integration update. A pairing discovery sets its unique id without
`raise_on_progress` and aborts the other flows of that MAC, so the newest secret
wins over a confirm form left open before a reset. The MAC-less local entry is
reloaded only for a changed secret (`reload_even_if_entry_is_unchanged=False`),
discovery repeats on every start. `async_remove_entry` drops both pairing issues
(`pairing.async_remove_issues`).

## v3.4.8

Stable for 3.4.8b10, unchanged.

## v3.4.8b10

### Add-on slug read on every update search
`SCTouchAppUpdate.async_update` calls `HbtnCoordinator.async_refresh_addon_slug`,
which reads `get_smhub_info` again and takes `software.slug` (sentinel `none` ->
empty, as in habitron_client). Before, the slug came from setup only; a hub whose
Supervisor request failed at start kept HA on `<config>/habitron/firmware` until a
reload. A failed read keeps the known slug. `base_url` and the device's
configuration URL still come from setup. SmartHub retries its Supervisor request
while the slug is unknown (SmartHub 3.6.6).

### One APK for every panel of the HA
Each panel searched only its own hub's folder, so a panel at a standalone hub
never saw the APK the app hub provides. `scan_firmware_dirs_blocking` now takes
the newest `sctouch_*.apk` of all directories from `_firmware_dirs`: the
`/share/<slug>/firmware` of every loaded hub coordinator with `is_addon` (SEA
entries filtered out; a standalone hub's slug is ignored, it may be its host
name), then `<config>/habitron/firmware` (legacy fallback as before), which is
created when missing. Slugs are refreshed only for app hubs. `firmware_dir` is
the directory of the newest APK, so the download route and the checksum follow
it. SmartHub provides the APK as app also without a panel of its own.

## v3.4.8b9

### Touch app APK served by a route, not a static path
The firmware directory was bound to `/habitron-firmware` by a static path, once
per HA run. A second registration (reload, second panel) raised and kept the old
directory, while version, file name and checksum came from the current one. With
the add-on slug known only after a reload, the panel got a 404.
`HbtnFirmwareView` (`/habitron-firmware/{module_uid}/{filename}`, no auth as
before) resolves each request against the firmware directory of that panel's
`SCTouchAppUpdate`; entities register in `hass.data` and leave on removal. Only
`sctouch_*.apk` names without separators are served. The URL sent to the panel
now carries the module uid.

## v3.4.8b8

### SEA keys `strom_ampel`, `naechstes_pv_fenster(_ende)`
Additive read-only keys of contract v1 (SEA 0.15.0-beta.106): an enum
`green` / `yellow` / `red` and two timestamps of the next window with free PV
surplus.

## v3.4.8b7

### SEA structured as for core
- `SeaClient`, `SeaError`, `SeaCommandError` moved to `habitron_client.sea`
  (habitron_client 2.5.0, adds `aiohttp`); the integration only keeps the
  coordinator and the entities. Commands go through `SeaCoordinator.async_command`.
- Removed the b1 takeover (`_async_adopt_b1`, store removal, removing foreign
  states) and the runtime hiding of the window sensors.
- The `regelung` sensor is gone; `select.control_mode` carries the state.
- English translation keys mapped to the API keys; unique ids stay `sea_<key>`.
- Tests mock `SeaClient` (no sockets) and snapshot every SEA entity.

## v3.4.8b6

### SEA commands
`POST /api/v1/command` with `{"key", "value"}` sets a writable key. Switches for
the 8 strategies with their own on/off (`SEA_SWITCHES`, unique id
`sea_<key>_switch`, on while the enum state is not `off`) and a select for
`regelung` (`sea_regelung_select`). No optimistic state: SEA pushes the new
state as an update. A 400 raises `sea_command_refused`, other failures
`sea_unreachable`; the enum sensors stay.

## v3.4.8b5

### SEA strategy keys
13 additive enum keys of contract v1, `strategie_<strategy>` with `off` /
`missing` / `ready` / `acting` (`SEA_STRATEGIES`). Plain enum sensors, enabled
by default, no state class.

## v3.4.8b4

### SEA key `tarif`
Additive key of contract v1: enum `fixed` / `ht_nt` / `dynamic`. While it is
`fixed`, `_async_hide_windows` sets `hidden_by=INTEGRATION` on the two
cheap-window sensors and clears it for another tariff; `null` changes nothing
and `hidden_by=USER` is never touched. It runs as a coordinator listener and
once at setup.

## v3.4.8b3

### SEA takes over the b1 entities
The b1 entities kept their registry entries (unique id `sea_<key>`, entity id
`sensor.sea_<key>`), and SEA's REST fallback posts plain states under those ids
until a client is connected. Core refuses an entity whose registered id already
has a non-restored state, so 12 of 15 were ignored. `_async_adopt_b1` now runs
before the platforms: it moves `sea_<key>` entries of the contract to the SEA
entry, removes those without a contract key, removes non-restored states of the
entry's ids and moves the device `(habitron, sea)` to the entry.

## v3.4.8b2

### Smart Energy Agent over its own API
Replaces the `sea_update` service of 3.4.8b1 with the core-compatible
interface agreed with the SEA add-on (key contract v1).

- Supervisor discovery `habitron` with `{"sea": {host, port, token}}` creates a
  separate config entry (`entry_type: sea`, unique id `sea`) after
  `hassio_confirm` checks `GET /api/v1/info`. No options, no reconfigure.
- `sea.py`: `SeaClient` (Bearer token, `/api/v1/info`, `/state`, `WS /ws` with a
  30 s heartbeat) and a push `SeaCoordinator`: first refresh reads info and
  state, then a background task applies `snapshot`/`update` messages and
  reconnects with backoff (5 s to 5 min), refreshing info and the device.
- Fixed entity descriptions per contract key with translations and icons;
  `akku_plan` and `regelung` are enum sensors. A value of the wrong type is
  unknown, a key missing from the snapshot or a lost connection unavailable.
- Unique ids stay `sea_<key>`, so entities of 3.4.8b1 keep their entity ids.
  The b1 storage `habitron.sea` is deleted.
- `hub_entries()` returns the loaded SmartHub entries; services, system health
  and the host matching skip the SEA entry.

## v3.4.8b1

### Smart Energy Agent device
SEA pushes its results through the domain service `habitron.sea_update`
(no target, no response), registered with the other services. Payload:
`version`, optional `url`, `full` and `entities`; each entity has `key`
(`[a-z0-9_]+`), `platform` (`sensor`/`binary_sensor`), `name`, `state`
(string or null), `unit`, `device_class`, `icon` and `attributes`.

- `sea.py`: one `SeaManager` per instance (`hass.data`). It creates the device
  `(DOMAIN, "sea")` ("Smart Energy Agent", Habitron, model SEA) on the first
  loaded entry and moves it to the next entry when that one unloads.
- Entities: unique id `sea_<key>`, entity id `sensor.sea_<key>` /
  `binary_sensor.sea_<key>` as the former REST states; a leftover REST state of
  that id is removed first. Unknown keys are added at runtime through the
  platforms' `async_add_entities`.
- A sensor with a unit reports a number, `timestamp` a datetime with zone,
  anything unparsable is unknown. Binary: `on`/`off`.
- `full: true` marks keys it does not list unavailable; 30 minutes without a
  call mark all unavailable.
- The last full list is kept in `.storage/habitron.sea`; the entities are
  recreated from it at start, unavailable until SEA calls.
- `_async_cleanup_stale_devices` keeps the SEA device.

## v3.4.7

Stable for 3.4.7b1, unchanged.

## v3.4.7b1

Changes carried over from the core PR review and current core dev.

- `habitron_client` 2.4.1: the Smart Nature wind is published rounded to 0.1
  from an unrounded running average, so calm wind settles at 0.0.
- Add-on links use `homeassistant://app/<slug>?index=...` instead of
  `homeassistant://<slug>/ingress?...`; the `/<slug>` panel only exists while
  the add-on is shown in the sidebar (`hassio/addon_panel.py`). `/app/<slug>`
  is the frontend route since core#161264 (HA 2026.2).
- No `{error}` placeholders with `str(err)` in translated exceptions; the
  cause stays chained with `from err`.
- `_set_confirm_only()` removed from the discovery step: a no-op on current
  core, which reports it for core integrations.
- Manifest `categories`: `hubs_protocols.building_automation`, as in core.

Not carried over: core 2026.11 lets the config entry methods return `None` and
adds `async_unload_platforms_or_raise`. HA 2026.10 and older reject a `None`
from `async_setup_entry`, and `hacs.json` still allows 2026.8, so they keep
returning `bool`.

## v3.4.6

### Product names as device model
`habitron_client` names the module types after their internal codes
(`Smart In 8/24V`, `Smart Out 8/R-1`, `Fanekey`, ...). The device registry now
takes the model from `MODULE_MODELS` in `coordinator.py`, keyed by the type
code, and falls back to `mod_type` for unmapped types (controllers, dimmers).
`mod_type` itself is unchanged: the library and the platforms branch on it.

### Documentation
README installs through the Marketplace, which reads only `README.md` at the
installed or latest release, so `info.md` is removed. The logo now comes from
the Home Assistant brands CDN; the old habitron.de URL returned 404.

## v3.4.5

Stable for 3.4.5b1, plus:

### `RTCIceCandidateInit` comes from `webrtc_models`
Home Assistant 2026.11 no longer re-exports `RTCIceCandidateInit` from
`homeassistant.components.camera` (home-assistant/core#186872), so
`ws_provider/handlers.py` and `ws_provider/provider.py` failed with an
`ImportError`. Both import it from `webrtc_models`, where it is defined and
where `camera.py` already took it from; that works on older versions too.

### Icons for the ekey name sensors
The move to icon translations covered `ekey_id` and `ekey_finger` but not
`ekey_user_name` and `ekey_finger_name`; `icons.json` now gives both
`mdi:fingerprint` again.

## v3.4.5b1

### The websocket commands resolve their provider per request
Every loaded entry builds its own `HabitronWebRTCProvider`, but the
`habitron/*` commands are registered with `websocket_api.async_register_command`,
which is global per Home Assistant. `register_handlers(provider)` closed over the
provider that called it, and each later call overwrote the previous closures.
Whichever entry set up last therefore owned every client: `register_stream`
filed the panel there, while its media player, satellite and camera sat in the
provider of their own entry. The field log showed both halves at once --
"Cannot send message, no client for stream" from the player's provider,
"Player not registered" from the handlers' one, and speech working because it
runs entirely inside the handlers. A reload rebound the closures, which is why
it "fixed" it until the next setup of another entry.

- `provider.py`: the providers of loaded entries live in
  `hass.data[DATA_PROVIDERS]`; a provider adds itself in `__init__` and removes
  itself in `async_close`. `async_register_websocket_handlers` registers once
  per hass (`DATA_HANDLERS_REGISTERED`); the commands outlive an unloaded entry
  anyway, since core offers no way to unregister them.
- `handlers.py`: `register_handlers(hass)`. `register_stream` picks the provider
  whose router has the module (`module_by_stream`), falling back to the first
  one so a single hub behaves as before, drops the connection from any other
  provider it was filed under, and answers `not_ready` with no hub loaded. Every
  other command finds the provider through the connection the client
  registered (`stream_of`) and otherwise sends the familiar `unregistered`
  error. The disconnect callback is bound to the provider that took the client.
- `async_is_supported` claims only `habitron://` sources of its own hub's
  modules. Core hands a camera to the first registered provider that claims
  it, so with two providers loaded the other hub's could take the offer and
  answer it with "No client connected".

### A failed setup closes its provider
`async_close` ran only from `async_unload_entry`, which never runs for a setup
that raised. A provider created before the failure stayed registered as WebRTC
provider next to the one of the retry. `async_setup_entry` now closes it in a
`finally` unless the setup completed.

## v3.4.4

Stable for 3.4.4b1, unchanged.

## v3.4.4b1

### The mode selects of a Smart Controller follow its own group
`Module.group` was right all along, and so was everything built on it:
`HbtnMode` reads the value from `module.mode.value`, the name is
`f"Group {self._module.group} ..."` and the write targets
`set_group_mode(self._module.group, ...)`. It showed "Group 0" because the
router really did report group 0 for every module -- the SMR carries one byte
per module at a fixed offset, and it was zero throughout.

Confirmed at the byte level rather than by reading: the same field on an
installation where one module had just been moved to group 4 reads
`[(22, 4)]` -- index 22, so bus address 23, exactly the module that was moved.
Two candidate fields sit there, each 80 bytes behind its own count byte; the
second one differs between installations too and is *not* the assignment. Worth
recording, because it cost a false lead: `parse_router_definitions` is correct
and was never the problem.

What was wrong is that the entities existed at all for a module in group 0.
Three selects per controller that repeat the router's three, and a day/night
select that was filed as a diagnostic and disabled by default -- which made
sense only while it could never say anything of its own.

- `select.py`: the per-controller block is gated on `group != 0`.
- `select.py`: `EntityCategory.DIAGNOSTIC` dropped from `HbtnSelectDaytimeMode`
  -- it sat before the branch, so it applied to the router's select as well,
  while the alarm and group-mode selects never carried it. The two near-identical
  "hot fix" blocks that lifted a 0 to 1 collapse into one fallback; it has to
  stay, `DaytimeMode` starts at 1 and `DaytimeMode(0)` raises.
- `__init__.py`: `_async_cleanup_group0_mode_entities`, next to
  `_async_cleanup_stale_devices` and before the platforms are forwarded. The
  existing `_async_migrate_unique_ids` was considered and rejected: it removes
  only as a side effect of a rename whose target already exists, so on an
  installation without the router's selects it would rename the module's onto
  them instead of removing them.
- `diagnostics.py`: `group` per module, so the next such question is one look.

## v3.4.3

Stable for the 3.4.3b1-b7 line, unchanged. The split the line carried out --
command layer, SmartHub class and ekey decoding moved into `habitron_client`
2.4.0 -- is the one the core integration (home-assistant/core#174185) is built
on, so both now share their wire handling instead of each keeping its own.

## v3.4.3b7

### The event server is restored even when the stop request fails
`async_setup` stops the hub's event server for the duration of the bus build
and switches it back on afterwards. Both calls sat in the straight line of the
setup, so anything raising in between -- a truncated inventory, a failed device
registration, a timeout in `send_network_info` -- left the hub stopped. Home
Assistant then retried the setup, hit the same failure, and the hub stayed
silent across every attempt.

The build now runs in a `try` with `reinit_hub(1)` in the `finally`. The stop
itself is *inside* that `try`, which goes against the usual shape -- one
acquires outside, so that nothing is released that was never taken. It does not
hold here: `reinit_hub` is a request over the wire with a twelve-second
timeout, and a lost reply says nothing about whether the hub carried the
command out. The stop is therefore ambiguous, and an ambiguous acquisition has
to be matched by an attempted release. A `reinit_hub(1)` reaching a hub that
never stopped simply restarts a running event server.

Ported from the core integration (home-assistant/core#174185), where the same
boundary was found by review. The core version has no `send_network_info` and
no stream-name seeding in the guarded block; the sequence is otherwise
identical.

Two tests pin it: the build failing, and the stop request itself failing.

## v3.4.3b6

### The ekey decoding moved into the library
`EKeyUserNameSensor` and `EKeyFingerNameSensor` carried four wire rules
between them: the sentinels `0` ("nothing presented") and `255` ("the reader
failed"), the identity counted from one against `module.ids`, and the sign
convention that marks an enrolled identity as disabled. Plus the fixed mapping
of the raw values 1..10 onto ten fingers.

`habitron_client` 2.4.0 answers both questions -- `decode_user(raw, ids)` and
`decode_finger(raw)`, with `FINGER_KEYS` for the enum options. The two entity
classes now read a member and hand the value over; the keys they publish are
unchanged, so `strings.json` and every recorded state stay as they are.

This was the last raw protocol value in the integration. It survived two
earlier sweeps because it sits in the *rendering* path: the command sweep
looked at `communicate.py`, the parser sweep at the module and router parsers,
and nobody looked inside a sensor's update handler.

### The ekey user sensor no longer says "None"
With raw `0` it set the literal string `"None"` as its state, and seeded the
same text at construction. That reads like a name, sorts among the names and
cannot be translated. It is unknown now -- which is what the finger sensor
beside it has always reported for the same input, and what the core
integration already does.

Neither behaviour had a test. Both sensors have one now.

## v3.4.3b5

### The hub's own readings say when they went stale
`update()` swallows the errors of the host poll on purpose: those readings are
decoupled from the bus status, and a hiccup there must not mark *every* entity
of the entry unavailable. The cost was never paid, though -- the last CPU,
memory or disk value simply stood, looking live. `SmartHub.host_diags_valid`
cannot express it: it means "a host poll has ever succeeded" and only ever
turns true.

`HbtnCoordinator.host_readings_ok` now records the outcome of each host poll,
and `HostReadingMixin` turns it into `available` for `PercSensor`,
`FrequencySensor` and `TemperatureDSensor`. Two of those three also serve bus
members, so the mixin decides per instance: a hub reading is one whose owner
*is* the coordinator, while a bus member comes from the status poll, whose
failure the coordinator reports on its own.

The flag alone would have changed nothing. With `always_update=False` Home
Assistant fans out to the entities only when the data returned by
`_async_update_data` differs from the previous tick (`update_coordinator.py`:
`always_update or last_update_success != previous or previous_data != data`).
On a quiet bus the status CRC does not move, so the availability change would
never have reached an entity. `_async_update_data` therefore returns an
`HbtnData` carrying the CRC *and* the host state -- the rule being that
everything an entity renders from has to be in the data the fanout is keyed on.

### habitron_client 2.3.1
Two answers from the hub that were taken at face value:

- **Every response CRC is verified now, and read the way the hub writes it.**
  The hub checks the one we send (`ApiMessage.check_CRC`) and writes one over
  everything before the trailer, high byte first. This end never checked it --
  and read the two bytes low-first, so `check_crc` could not even validate a
  frame `wrap_command` had just built. TCP covers the hop to the hub; the serial
  hop on to the router and the modules, where the payload comes from, has no
  other protection.
- **An unreadable module inventory is no longer read as "there are no
  modules".** An empty list parsed cleanly, so `_async_cleanup_stale_devices`
  took a failed read for a removal and deleted every module device. The compact
  status is the second witness: a module it names that the inventory never
  mentioned means the answer was incomplete, and the build fails for the entry
  to retry. An installation that genuinely has no modules reports neither and
  still sets up; a module type the library does not model is named and skipped
  rather than missing; a status cut short inside a block names nothing rather
  than something wrong.

The real repair is in the hub, which now validates its own router read instead
of passing an error response on as a module list. The guard here stays as the
second line, for hubs in the field running older firmware.

### Smaller
`_async_cleanup_stale_devices` reads `module.uid` directly. The `getattr`
fallback it had suggested a case that cannot occur -- the field is typed and
always set -- and would have written a blank into the set of uids to keep.

## v3.4.3b4

### `communicate.py` is gone
`habitron_client` 2.3.0 took the last four places that still encoded bus
semantics: the day/night and alarm settings the bus folds into one
`SET_GROUP_MODE` argument (`set_daytime_mode`, `set_alarm_mode`), the indicator
LEDs that continue a module's output numbering (`Module.led_output`), the
analogue output addressed as a dimmer channel (`Module.ANALOG_OUT_CHANNEL`) and
the power cycle whose pause is part of the operation (`power_cycle_channel`).
With those gone, all 33 command methods of `HbtnComm` were forwards, and
forwarding was the whole of what they did.

The platforms now call `coordinator.client.<command>` directly. What was never a
forward moved onto `HbtnCoordinator`, which has owned the hub and the bus model
since b2:

- `_async_connect` and `_async_read_hub_info` -- address resolution plus the
  fields the *connection* needs: the address the hub stamps its pushes with, the
  MAC the network handshake scrambles a token against, and the add-on flag.
- `send_network_info`, `reinit_hub` and `async_system_update`.
- `handle_firmware` and `update_firmware`, with `_read_deduped` behind them. The
  per-stream CRC map moved along unchanged; the compact status keeps its own
  `self.crc`, which is this coordinator's data.
- `update_entity`, the event-server handler.

`self.comm` is gone with it, and so is the last consumer of `anyio`.
`coordinator.router` replaces `coordinator.comm.router`, and the firmware
coordinator takes its status parent (`status`) instead of a comm wrapper.

### The file-saving services are gone
`save_module_smc`, `save_module_smg`, `save_router_smr`, `save_module_status`
and `save_router_status` are removed, together with their schemas, icons,
strings, translations and README sections; `.gitignore` loses the `data/` entry.

They were the data-fetch half of `communicate.py` that genuinely was not a
forward -- and the only reason `save_config_data` and async file writing existed
here. What they wrote went to `custom_components/habitron/data/`, inside the
integration's own directory, which an update replaces wholesale.

Nothing replaces them, and nothing should. The SmartHub itself produces the
`.smc`, `.smg` and `.smr` files in a better form than this integration ever
did, which leaves these services duplicating -- worse -- what the device
already offers. Saving a *status* dump is a different matter, but it belongs in
the hub as a special function too: the integration's job is to bind the bus
model to entities, not to be a file exporter for it.

### An event counts as ours under any of the hub's names
`update_entity` compared the stamp on a pushed event against a single spelling,
the resolved address (`_hostip`), and dropped everything else with a debug line.
But the hub picks that stamp itself and the service documents it as "host name
or IP", so a hub answering on a different interface -- or an entry configured by
name -- had its pushes silently discarded, and the entity waited for the next
poll instead of reacting.

`HbtnCoordinator.owns_event_from` accepts all three spellings that legitimately
name this hub: the address we reached it at, the one it reports for itself, and
whatever the entry was configured with. They coincide in every normal setup;
guessing which one the hub would use costs events silently, which is the worse
failure of the two.

## v3.4.3b3

### `Module.addr` is the bus address
`habitron_client` 2.2.0 stops offsetting module addresses by the router id. The
parser built `raddr + 100`, and `async_build_system`, `apply_event` and
`distribute_status` each subtracted it again -- as did this integration before
every command, through `HbtnComm._convert_mod_id`. The offset carried no
information: `build_router` hard-coded `id=100` and nothing ever read a router
id off the bus. There is one router, and it answers as address 0.

`_convert_mod_id` and its 19 call sites are gone. So are `router.id` in
`switch.py` (the router flag target, which resolved to 0 via the subtraction and
now says 0), `repairs.py` (channel/peer lookup), `button.py`, the firmware
coordinator and `ws_provider/provider.py` (the Touch stream name).

Identity is untouched: `Module.uid` was always built from the bus address and is
replaced by the hardware version where one is reported, so device and entity ids
are unchanged and nothing migrates.

### Firmware addressing disagreed with itself
`HbtnFirmwareCoordinator._read_target` addressed `target.addr - 100` for a module
and `0` for the router; `update.py` addressed `module.addr` (i.e. `+100`) and
`router.id` (i.e. `100`). Reading and installing therefore used different targets
and only one of them can have been right. Both now use `module.addr`, and `0` for
the router. **Worth verifying against real hardware** -- it is not clear from the
code alone which of the two paths was the broken one.

### The command layer, after the move
`communicate.py` stays. With the conversions gone, most of its 33 command methods
are plain forwards, but four still adapt: the daytime/alarm modes encode to
`0x40`..`0x43`, the LED output is offset by the module's output count, and the
analogue output maps to dimmer channel 3. The data-fetch half (CRC dedupe in
`get_compact_status`, `get_module_status` and `handle_firmware`) and the config
file writers hold real state and are not forwards at all. Moving the four
remaining wire-semantics methods into the library would leave the integration
free of bus protocol knowledge; the rest belongs where it is.

## v3.4.3b2

### The SmartHub class is gone; the coordinator owns the model
Ownership was inverted compared with the core integration: `entry.runtime_data`
held a `SmartHub`, which constructed `HbtnComm`, constructed `HbtnCoordinator`
and held `router`, `uid` and `ws_provider`. The core review asked what the role
of `smart_hub` was as opposed to the coordinator, and the honest answer is that
its `async_setup` is what `_async_setup` exists for. `HbtnCoordinator` now holds
the transport, the hub and the bus model, and is what `runtime_data` carries.

The hub model itself comes from `habitron_client` 2.1.1: `async_build_hub`
builds it, `async_refresh_hub` fills its readings, and the uid is derived by the
library's `normalise_mac`. That replaces the bare `.lower()` this integration
used, which accepted anything -- a hub answering `00:00:00:00:00:00` got the
shared id `000000000000` rather than falling back to the config entry.

`communicate.py` stays. It is not the wrapper the core version was: 46 of its
methods are the command surface the platforms call, and they adapt rather than
forward -- `_convert_mod_id` turns the bus address into the relative one the
library takes, the daytime/alarm modes encode to `0x40`..`0x43`, the LED output
is offset by the module's output count, the analogue output maps to dimmer 3.
Pushing that into twenty platform files, or into the coordinator, would be worse
than leaving it. Moving the address arithmetic and the mode constants into the
library is the next step, after which the layer can go.

The host readings moved out of `HbtnComm.async_system_update`, which called back
into the hub through a reference it held for that one purpose. The coordinator
now refreshes them after the bus poll and outside its error guard, so a failed
host read cannot fail the tick and mark every entity unavailable.

### Hub percentage sensors renamed
The library names them `Memory usage` / `Disk usage`; this integration called
them `Memory free` / `Disk free` while reporting `memory.percent`, i.e. used.
`sensor.py` matches those members by name, so the literals moved with them, and
`_MEMBER_KEYS` now carries both spellings -- an entity grown under the old label
still has to migrate onto the same key. The unique id is derived from the name
*prefix* (`memory` -> `memory_usage`), so ids and history are unaffected; only
the default display name changes.

A test pins the contract: `async_build_hub` is driven with a Raspberry-Pi
payload and the resulting member names are compared against what the platform
looks for. A silent rename on either side would otherwise produce a hub with no
entities and no error.

## v3.4.3b1

### Device links pointed at one hard-coded Home Assistant address
`SmartHub.async_setup` built the add-on link as
`f"http://{self.host}:8123/{self.addon_slug}/ingress?index="` and appended
`/hub`, `/router` or `/module-{raddr}` to it. Three things in that are assumed
rather than known: the scheme (`http`), the port (`8123`) and the host -- and
the host taken there is the *hub's* address, not Home Assistant's. They happen
to coincide for an add-on deployment, which is why it worked locally, but the
value ends up in the device registry and is therefore what every user sees,
including one connected through Nabu Casa. The two URLs for the same page:

    https://<instance>.ui.nabu.casa/e2f009d5_smart_hub/ingress?index=%2Fmodule-1
    http://192.168.178.144:8123/e2f009d5_smart_hub/ingress?index=%2Fmodule-1

`configuration_url` is stored once and cannot adapt, so `get_url(hass)` only
moves the problem: whichever of the two it resolves to, the other is wrong.

`homeassistant://` is the way out. `device_registry.CONFIGURATION_URL_SCHEMES`
accepts it alongside `http`/`https`, and the frontend rewrites it -- literally
`startsWith("homeassistant://")` followed by `.replace("homeassistant://", "/")`
-- so the rest becomes a path against whatever base the viewer is on. Core uses
the same form for add-ons (`homeassistant://hassio/addon/{slug}`), but with the
slug in the path, which only reaches the Supervisor's add-on page; putting the
slug where the host goes keeps the deep link into the app:

    homeassistant://e2f009d5_smart_hub/ingress?index=%2Fmodule-1

Verified against the registry's own rule: yarl parses it as
`scheme='homeassistant'`, `host='e2f009d5_smart_hub'`, `path='/ingress'`,
`query={'index': '/module-1'}` -- a non-empty host with an accepted scheme.

The three call sites now go through `SmartHub._conf_url(path)`, which keeps the
absolute `http://<host>:7780` form for a standalone hub, whose own web server
serves the UI and whose address we do know. `quote(path, safe="")` is
deliberate: the default `safe="/"` leaves the slash alone, and the page is a
query *value* -- the app's own links carry it encoded.

Not yet ported to the core integration; this beta is where the resolution gets
tried on real installations first.

### habitron_client 2.1.1
Picks up the `SmartHub` model, `async_build_hub`/`async_refresh_hub` and the
`normalise_mac`/`SmartHub.uid` identity helpers. Nothing in this integration
uses them yet -- the core integration does -- but the pin moves so both repos
build against the same library.

## v3.4.2

### The SC Touch app version fell back to "0.0.0"
`SCTouchAppUpdate.installed_version` is `SmartController.client_version`, and
the hub knows nothing about the Android app -- checked against the bench hub for
`DNs A17`, whose settings block carries only `hw=0010042631800004` and
`sw=SCT V6.0 08 07/2026` (the module firmware), with no app version anywhere in
`SmhubInfo` either. The value can only come from the client over the HA
websocket, and it arrives in two messages: `habitron/register_stream` (a
required `version` field) and `habitron/report_state` (`payload["version"]`).

`handle_report_state` took `payload.get("version", "0.0.0")` and assigned it
unconditionally. The regular battery/temperature reports carry no version, so
every one of them overwrote what the client had named at registration. The
entity then sat on the `"0.0.0"` that `update.py` also uses when nothing was
ever reported -- indistinguishable from "never heard from" -- and, with an
`sctouch_*.apk` in the firmware directory, reported an update as available
because any real version beats `0.0.0`.

Both handlers now only store a version the client actually names, and the
registration log line carries it, so the log tells a missing version apart from
an overwritten one. Two regression tests cover it; the existing report_state
test for an empty payload ran with `module_by_stream` returning `None` and never
reached the assignment.

Not changed: `update.py` still shows `"0.0.0"` when nothing was ever reported.
Leaving `installed_version` at `None` would be more honest and would drop the
false update offer, but it also takes away the install button for a Touch whose
app has never checked in.

## v3.4.1

Stable for 3.4.1b1, unchanged. The display text path (`1E 11 01`) was confirmed
on the Smart Controllers against a second hub; the bench's RC2 that the analysis
started from turned out not to be reliably reachable on the bus, which is why
nothing showed there for either command.

### Messages on a timer -- considered, not built
The obvious follow-up to the fix above is "show this message for 30 seconds".
It was worked through and dropped; this records why, so it is not re-derived.

Nothing below the hub can time a message. The module command behind a display
text is `0x21` with `act` 0 (reset), 2 (preload the first 16 chars) and 1
(append up to 16 more and show the result) -- there is no time field anywhere in
it. A timed message is therefore always "set text, wait, send reset", and the
only open question is where the waiting happens:

* **In the hub.** Survives a HA restart, and the hub is the only party that sees
  all bus traffic, so it alone could tell whether the display still carries its
  own message when the time is up -- and could even restore what was there
  before. Costs a per-module timer table in the firmware plus a rule for what
  happens when a new message arrives while one is running.
* **In Home Assistant.** `async_call_later` plus `1E 11 00`, no firmware work,
  and it covers free text and stored messages alike. It also has no 255 second
  ceiling, because the one-byte `<tim>` field never comes into play. The timer
  dies with a restart, and "is this still my message?" can only be answered
  against the entity's own value.

Decision (dneprojects, 2026-09-11): **neither, for now** -- too much machinery
for how rarely it is wanted. A timed message that outlives a HA restart matters
only if HA is away while it runs, and a message driven by a HA automation does
not exist in that case anyway. If it is ever built, the shape is an entity
action `habitron.show_message_for` (`message` + `duration`) on the text entity,
reusing `resolve_stored_message`, with the timer handle on the entity so a new
`set_value` cancels it and the clear only fires while `native_value` is still
the text it set.

`HbtnComm.send_message` and `client.send_message` (`1E 11 03`) are kept for that
day, unused in the meantime.

## v3.4.1b1

### A stored message never reached the display
`text.set_value` resolved what was typed against `module.messages` and then
triggered the match by its id (`comm.send_message` -> `1E 11 03`). Measured
against hub 3.5.8 on the bench and confirmed by a second hub's log, that command
is answered on the bus with `OK` while the hub logs `Meldung auf Zeit setzen
noch nicht implementiert` and passes nothing to the module -- with `tim=15` as
the library sends it, and with `tim=0` as well, where the hub does resolve the
id to its text first and then aborts in the same routine.

There is no second opcode to reach for: `1E 11 02` and `1E 11 04` answer
`Unknown API data command: 30 17 2/4`, and `1E 11 03` with a one-byte data
length (id only, no time byte) makes the hub drop the connection. What the hub
does carry out is `1E 11 01` (set display text) and `1E 11 00` (clear).

So `HbtnDisplayText.async_set_value` keeps the resolution and sends the
*resolved text* through `send_message_text`. That is not a workaround around the
model: the hub's own id branch resolves the message to exactly this text before
handing it on, so the only thing that moves is where the lookup happens. The
visible difference is the display time -- text stands until it is overwritten or
cleared, instead of timing out after 15 seconds.

`HbtnComm.send_message` and `client.send_message` stay as they are. When the hub
implements the routine, the id path is one line away again, and a later
"show message for a time" action would want exactly that call with the duration
as its parameter.

The notify target and both message actions route through `async_show_on_display`
into this entity, so they are fixed by the same line. Three tests in
`test_text.py` moved from "which command was sent" to "what text was sent".

### Displayed message carries the message icon
`text.message` used the `text` domain default (`mdi:form-textbox`) while the
`notify` target beside it showed `mdi:message`; two entities for the same thing
looked unrelated in a list. `icons.json` now pins `mdi:message` on the text
entity.

## v3.4.0

Stable for the 3.4.0b1-b3 line. Two further fixes on top of b3.

### A GSM module's area label was listed as one of its messages
`habitron_client` 2.0.19. A Smart GSM module keeps its messages in the type-255
descriptor lines, and the branch collecting them took every such line it was
offered -- including the `arg_code` 136 area label every module carries. It
showed up as a phantom entry in the list, and `module.area` was left unset for
GSM modules because the area case sat behind that branch, unreachable.

### The messages list starts on an entry and keeps it
`habitron.send_selected_message` acts on whatever the list has selected, so a
list coming up as `unknown` made the action fail until someone opened it. The
entity now defaults to the first message and restores the previous choice
(`RestoreEntity`). A restored option that the module no longer offers -- the
messages were renamed or removed -- gives way to the first rather than being
kept as a label nothing can resolve.

The entity had no test coverage at all; four now cover the default, both
restore paths, and that picking an option sends nothing.

## v3.4.0b3

### Messages listed once per language (habitron_client 2.0.18)
Label lines arrive repeated for every language a module is configured for, all
carrying the same message id in `arg_code`. The library's two GSM paths already
kept the german set only; the general message path did not, so
`module.messages` held one entry per language and the new messages list offered
each message two or more times.

Fixed in the library rather than here: the duplicates were in the model, so
every consumer of `module.messages` -- the list, the SMS resolver, the
displayed-message field -- saw them.

### Diagnostics list the messages instead of mapping them
The `stored_messages` field added in b2 was a `{nmbr: name}` mapping, which
would have collapsed exactly the duplicate ids this bug produced into a single
clean-looking entry. It is a list of `"{nmbr}: {name}"` now: a diagnostic that
hides the fault class it was added to expose is worse than none.

## v3.4.0b2

### The revival rule looked for an id that no longer exists
`Mod_{uid}_msg` was already stripped to `{uid}_msg` by the v3.3.0 rename, so a
rule matching the prefixed spelling found nothing and the orphaned entity
stayed beside the new one. Both spellings are handled in one branch now, scoped
to the notify domain.

Worth noting for the next time: the unmapped-id warning did **not** catch this,
because it only fires on ids still carrying a `Mod_`/`Rt_`/`Hub_`/`mod_`
prefix. An id that an earlier migration already stripped, but that no rule
claims, still passes silently.

### The messages list is a control, not configuration
It carried `EntityCategory.CONFIG`, which put it in the device page's separate
configuration block. It configures nothing on the device -- it is a chooser
that feeds `habitron.send_selected_message` -- so the category is gone.

### Diagnostics carry the stored messages
`_module_summary` reported counts only. It now lists each module's stored
messages by number and name: they are what a user has to type into the
displayed-message field or an SMS, so "nothing happens" is answerable from a
diagnostics download instead of guesswork.

## v3.4.0b1

### The stored messages are reachable again
`module.messages` has been parsed all along and `HbtnComm.send_message` has
been there since the v1 rewrite, but nothing had called it since `c60f932`
removed `HbtnMessage` (v2.10.0). That commit replaced the display notify with
the text entity -- free text only -- so the stored messages became unreachable
and invisible.

Three parts now: `HbtnStoredMessageSelect` lists them (`{nmbr}: {name}`,
`ATTR_MESSAGE_ID` as an attribute) and deliberately sends nothing on select, so
the list can be paged through; `HbtnDisplayMessage` is the notify target again,
under `{uid}_message`, and the old `Mod_{uid}_msg` entries are migrated onto it
so users get their entity back rather than a second one; the text entity keeps
being the only thing that writes to a display.

### One resolver, one writer
`resolve_stored_message` is shared by the display and SMS paths: name first
(spacing ignored on both sides, as the removed display notify did), then a bare
number as the id. Name before number on purpose -- a stored message may be
called "3", and reading the number first would make it unreachable.

Everything that writes to a display goes through the text entity via
`async_show_on_display`, including `notify.send_message` and both new actions.
That keeps its value honest: it is what was last sent, whichever route sent it.
It remains an echo, not a read-back -- the bus offers no way to ask a display
what it shows.

`habitron.send_selected_message` sits on the notify entities, not on the list:
for GSM, one module's messages can go to any of its numbers, so the list says
*what* and the entity says *to whom*. `habitron.clear_sent_message` sits there
too for symmetry and clears through the text entity; on an SMS target it
refuses, since a sent message cannot be taken back.

## v3.3.1b2

### The misspelt climate-controller id
`ClimateCtlSwitch` shipped as `Climate Contoller 2` until `0bc1969` corrected
the display name -- and since the id was `f"Mod_{uid}_{self._name}"` at the
time, that correction silently changed the id. Installations from before it
still carry the misspelt entity, dead ever since and invisible until the
migration began reporting what it could not map. The rule now matches both
spellings; where the current id already exists, the leftover is removed.

This is what the unmapped-id warning was for, and it found this on its first
run in the field.

## v3.3.1b1

### The SMS id suffix is a name, not a counter
`HbtnGSMMessage` builds its id from `gsm_number.name` with spaces and hyphens
stripped, so it is the phone number itself -- and it can carry a `+`, or be a
plain label. The v3.3.0 rewrite rule expected `\d+`, and the catch-all accepts
only lower case and digits, so anything else matched neither: those entities
kept their old id while the platform registered new ones beside them. The rule
now takes any suffix after `_sms`.

Because 3.3.0 already shipped, affected installations have both entities. The
migration's duplicate branch handles that on the next start: the target id
exists, so the entry still on the old id is removed rather than renamed onto it.

### An unmapped old id is now reported
The failure above is silent by nature -- nothing breaks, an entity is simply
left behind. `_uid_scheme_rule` therefore logs a warning when it sees an id
still carrying `Mod_`/`Rt_`/`Hub_`/`mod_` that no rule claims.

## v3.3.0

Ships what v3.3.0b1 carried -- the entity ids and their migration, described
below -- confirmed on the known installations: non-zero on the update, 0 on
every start after it. The migration count is a debug line again rather than a
warning.

### The Touch firmware directory is created, not reported missing
`scan_firmware_dir_blocking` used to log a warning whenever the directory was
absent. It runs on every poll and per Touch panel, so an installation that
never wanted the app update repeated that line for its lifetime -- over a
directory whose absence is the normal case. It is now created on the spot
(inside the executor the scan already runs in), reported once at info with what
belongs in it, and only a *failure* to create it -- a permission problem, a file
in its place -- is a warning, once per path.

## v3.3.0b1

### Entity ids moved onto the core integration's scheme
All 67 entity classes now write `{device uid}_{key}`. The ids had grown a
`Mod_`/`Rt_`/`Hub_`/`mod_` prefix that claimed *module* even for the router and
the hub, keys that were abbreviations (`adin`, `cntup`, `powcyc`, `dperc`),
display names carrying spaces and capitals (`Activate voice input`,
`CPU Temperature`, `Microphone Mode`), and one number offset by 48 -- an ASCII
digit conversion that was never applied as one, while the bus and the hub's own
screen count from 1.

The core integration keeps its scheme and this one follows, rather than the
other way round: core has no release yet, so its ids are still free, while
carrying this integration's history into core would have meant an exception
table on twelve descriptions there. With four known installations, all of which
take updates, moving here is the cheaper side.

### One migration for every form ever written
`_uid_scheme_rule` maps each old id onto the new one and is handed to
`_async_migrate_unique_ids`, which runs after the bus model is built and before
the platforms are forwarded -- so an entity comes up under its final id and no
duplicate is ever created. Two forms, `snsr<n>` and `perc<n>`, do not say which
reading they are; the rule reads that from the model, which is why it runs where
it does. A test pins 36 concrete mappings, and a second asserts that a repeat
run rewrites nothing.

### The count is logged as a warning on purpose
`_async_migrate_unique_ids` reports how many ids it rewrote. Non-zero once, then
0 on every start after -- anything else means a rule matches its own output.
Drop it back to debug before the stable release.

## v3.2.7

### Fixed
- **The access token reached a standalone hub scrambled beyond use.** Both sides
  have to agree on whether the token is scrambled in transit: the library sends
  it scrambled unless `is_addon`, and the hub descrambles it unless its own
  `is_app`. The hub derives `is_app` from `SUPERVISOR_TOKEN` on *its* machine,
  which is right -- but `HbtnComm.get_smhub_info` derived `is_addon` from
  `SUPERVISOR_TOKEN` in *this* process. That variable is set in every supervised
  Home Assistant, regardless of where the hub runs, so the combination
  "HA OS / supervised + standalone hub" sent the token unscrambled while the hub
  descrambled it. The mangled token failed the websocket auth and no events were
  delivered. It was the only value in that block not taken from the hub's own
  info payload; `is_addon` now reads `software.type`, which the hub reports as
  `"Smart Hub App"` when it runs as an add-on and `"Smart Hub"` otherwise
  (`slug` is unusable for this: a standalone hub fills it with its hostname).
  The `os` import is gone with it, and the `real_setup` fixture drives the
  add-on case through the hub info rather than the environment.

## v3.2.6

### Fixed
- **`device_registry.async_get_device` warned on every setup.** Core deprecated
  the lookup because identifiers and connections are no longer unique across
  config entries (`c369f973abf`, first released in 2026.9.0).
  `_register_bus_devices` used it to resolve the hub device for `via_device_id`
  ([smart_hub.py:204](custom_components/habitron/smart_hub.py)); it now calls
  `async_get_device_by_identifier((DOMAIN, self.uid), self.config.entry_id)`,
  which scopes the lookup to our own entry and so cannot be ambiguous. The
  replacement landed in 2026.8.0, so `hacs.json` raises its minimum to that --
  the test harness pins 2026.8.3 anyway, so nothing below it was ever verified.
- The nine test call sites moved too. For a custom integration the old call only
  logged (`custom_integration_behavior` defaults to `ReportBehavior.LOG`, with
  the break announced for 2027.8.0), but outside an integration frame
  `report_usage` falls back to `core_behavior=ERROR` and *raises* -- the tests
  would have failed the moment the harness moves to 2026.9.

### Internal
- ruff pinned to 0.16.5 in `pyproject.toml` and `requirements_test.txt`, the
  version core `dev` pins, with `PLR0917`, `ISC004` and `LOG004` adopted from
  core's ignore list -- 0.16 enables them, and `PLR0917` alone hit 18 places.
- `*.md` excluded from ruff: 0.16 also formats Python blocks inside Markdown and
  CI runs `ruff format .`, which would have rewritten the hand-aligned samples in
  `ARCHITECTURE_v2.md`. Core avoids this by scoping its hook to `.py`/`.pyi`.

## v3.2.5

### Fixed
- **An unreadable router list no longer builds an empty system.** SmartHub 3.5.7
  answers `GET_GLOBAL_DESCRIPTIONS` with an empty payload when it could not read
  the router's descriptions, instead of the 4-byte "no entries" header it sends
  for a router that genuinely holds no lists. `habitron_client` 2.0.17 tells the
  two apart and raises `HabitronProtocolError` on the short answer, which
  `async_setup_entry` already maps to `ConfigEntryNotReady`
  ([__init__.py:113](custom_components/habitron/__init__.py)) via the
  `HabitronError` base class. Home Assistant therefore retries with backoff and
  keeps the registered flag and collective-command entities plus their area
  assignments, rather than completing setup with `router.flags`,
  `router.coll_commands` and `router.areas` empty -- which created no entities
  at all and orphaned the existing ones. No integration code change was needed;
  only the pinned library version moves to 2.0.17.

## v3.2.4

Three Core-alignment ports. Picked because each is small and verifiable; the
sensor description-map rewrite was deliberately **not** taken (see below).

### Fixed
- **All of HA's local addresses count as "this machine", not just one.**
  `_get_local_ip` asked for a single source IP (`target_ip="8.8.8.8"`, i.e. the
  address routing towards the internet) and fell back to `127.0.0.1`. On a
  multi-homed host -- LAN plus WLAN, a VPN, a container bridge -- entering any
  other own address was not recognised, so the entry was stored under a bare
  address instead of the `local` sentinel: it breaks when that address changes,
  and it does not match an entry already stored under the sentinel, allowing a
  duplicate. Replaced by `_own_ips` over `network.async_get_enabled_source_ips`.

  `_async_canonical_host` also **reverses direction**: it used to resolve the
  sentinel *to* an address, it now collapses every local address *onto* the
  sentinel (including a host name that resolves to one). That is stable across
  an address change, where the old direction was not. Only new and reconfigured
  entries go through this; stored entries are untouched.

### Changed
- **`via_device` -> `via_device_id`.** The identifier-tuple form is deprecated
  (removal 2027.8). The registry ids now come from the `async_get_or_create`
  return values instead of a second `async_get_device` lookup, which also
  retires the `if dev is not None` branches. The hierarchy is unchanged;
  `test_setup_links_modules_via_router_to_hub` pins it.
- **`BusMember.is_diagnostic` instead of `TYPE_DIAG = 10` in `sensor.py`.**
  Five comparisons, all previously `abs(...) == TYPE_DIAG`, which is exactly
  what the library property evaluates -- behaviour is identical. The two
  classes that copied `self.type = <member>.type` now store
  `self._is_diag = <member>.is_diagnostic`.

  **`binary_sensor.py` keeps its own constant, on purpose.** Its comparison is
  `state.type == TYPE_DIAG` **without** `abs()`, so switching it would be a
  behaviour change: a flag of type `-10` is not diagnostic today and would
  become so, moving it into the diagnostic block for anyone who enabled it
  manually (both variants are disabled by default). Whether `-10` occurs on the
  bus at all could not be established from the code -- that `sensor.py` uses
  `abs()` throughout suggests it does. Needs checking against real hardware
  before this one moves.

### Not done
- **The sensor description-map rewrite is not portable as-is.** Core's
  `sensor.py` is 610 lines against 984 here and only builds `_snsr{n}`,
  `_snsr{n}_{key}` and `_logic{n}`; `_adin`, `_ekey_*`, `_module_status`,
  `_perc`/`_dperc`, `_client_{key}` and the per-diagnostic ids have no Core
  counterpart yet, so adopting its setup would drop those entities. Core also
  still appends the description key to *every* described sensor's unique_id,
  which is the 3.1.0b1 rename regression this repo fixed in 3.1.1 by gating it
  behind `disambiguate`. Harmless in Core (only router streams are described
  there, and they genuinely collide), destructive here. Revisit once Core has
  the remaining sensor types.

## v3.2.3

### Changed
- **The host readings come typed from the library now.**
  `SmartHub.update` stripped the units itself (`float(...rstrip("MHz"))`,
  `rstrip("%")`, `rstrip("°C")`) and cast the log levels. That is wire-format
  knowledge, and `habitron_client` 2.0.15 offers `get_host_diagnostics()`,
  which returns a typed `HostDiagnostics`. `HbtnComm` gained the matching
  wrapper; the manifest pin moves 2.0.13 -> 2.0.16.

  **The real gain is error handling, not tidiness.** The parsing sat *outside*
  the `try/except HabitronError`, which only covered the query. A reading in an
  unexpected form therefore raised a bare `ValueError` out of `update()` and
  failed the coordinator tick -- marking every entity unavailable -- which is
  exactly what that method's docstring promises never happens. The library
  raises `HabitronProtocolError` instead, a `HabitronError`, so it lands in the
  handler that was already there.

  `if not info: return` went with it: the library validates the payload before
  returning, so that branch was unreachable outside of a mock.

- **Not adopted from 2.0.14-2.0.16:** `hub_mac_addresses()` would let the hub
  device carry its WLAN MAC as a second registry connection (it currently
  registers only `lan mac`, so a hub that moves interfaces is not recognised on
  the other one). That touches device identity, which was settled deliberately
  in 3.2.1, so it is left for its own round.

  `BusMember.is_diagnostic` is likewise not adopted here, but it does apply --
  **correcting what this entry first claimed.** The original note said the
  integration only ever *builds* `Diagnostic` members with `type=10` and never
  compares against the raw code, so a read-side accessor could not help. That
  was wrong: `TYPE_DIAG = 10` is declared twice (`sensor.py`,
  `binary_sensor.py`) and read in seven places, six of them as
  `abs(...) == TYPE_DIAG` -- exactly what `is_diagnostic` evaluates. Adopting it
  removes both duplicated constants. The three `Diagnostic(..., type=10)`
  constructions in `smart_hub.py` do stay, since the accessor only covers the
  read side; a library-side factory would be needed for those. Left out of this
  release because it touches two platforms and belongs with the sensor-platform
  port from Core, which rewrites that file anyway.

### Tests
- `test_update_short_circuits_when_no_info` is replaced by
  `test_update_survives_an_unreadable_reading`, which pins the behaviour that
  actually changed: a non-numeric reading must not take the tick down.
- The replay in `test_real_setup.py` records a Raspberry Pi, so `update()` does
  reach the new call; its fake client raises `HabitronProtocolError` to keep
  skipping host diagnostics the way the empty payload used to.

## v3.2.2

### Fixed
- **The bus area is no longer written onto module devices on every setup.**
  `_register_bus_devices` passed `suggested_area=area_name` to
  `async_get_or_create` *and* then followed up with
  `dev_reg.async_update_device(dev.id, area_id=area.id)`. The suggestion alone
  is the correct mechanism -- HA honours it when it first creates the device and
  ignores it afterwards -- but the explicit update re-applied the bus area
  unconditionally on every setup and reload, so a user's own device-to-area
  assignment was discarded every time. Removing the update call (and with it the
  now-unused `area_registry` lookup, which was only there to resolve the
  `area.id`) leaves `suggested_area` as the single path.

  This is the **device** counterpart of the per-entity fix shipped in v3.1.9;
  that round covered entities only, so devices kept the clobbering behaviour for
  another three releases.

  **Field report that triggered this** (customer installation, 2026-08-15): after
  a reload, all devices appeared in a newly created area "House" and the manual
  assignment was gone, while explicitly assigned *entity* areas survived -- the
  exact signature of an entity-side fix without the device-side one. Root cause
  on the bus side was a router that had lost its area list (its global flags were
  gone as well, so the loss was in the router's own configuration, not something
  this integration writes -- it only ever sends `send_devregid` and flag
  *values*). With an empty `router.areas`, `_area_name` falls back to `"House"`
  for every module, and the unconditional update then moved every device there.
  `_area_name` keeps that fallback: with the update call gone it can only ever
  affect devices at first creation.

### Changed
- **`_async_dispatch_sc_command_for_device` takes the identifiers, not the
  `DeviceEntry`.** CI broke on this without any change to the function: newer
  Home Assistant versions added `ChildDeviceEntry`, so `dev_reg.async_get()`
  now returns `DeviceEntry | ChildDeviceEntry | None` and mypy rejected the
  narrower parameter. `requirements_test.txt` pins
  `pytest-homeassistant-custom-component>=0.13` unpinned, so CI picks that up
  while the local core checkout (2026.6.0) has no `ChildDeviceEntry` and stays
  green -- the failure is only reproducible in CI. The function only ever read
  `device.identifiers`, so it now takes those directly and no longer names a
  type whose spelling moves upstream.

- **The test harness is pinned, and the transitive pins are derived from it.**
  `requirements_test.txt` had `pytest-homeassistant-custom-component>=0.13`
  while pinning HA's component requirements by hand. The harness pins HA core,
  so the open range walked CI onto 2026.9.0b4 -- a pre-release -- while the
  hand-written pins stayed on the 2026.6 line. Both CI failures in this release
  came from that gap and neither reproduced locally against the 2026.6.0
  checkout. Now pinned to `==0.13.357` (HA 2026.8.3, the newest stable), with
  `mutagen`, `hassil` and `home-assistant-intents` re-read from that version's
  component manifests (1.48.1 / 3.11.0 / 2026.7.30). 2026.8.3 needs no
  `gazetteer_matcher`; that requirement appears only in 2026.9.

  Verified by rebuilding a venv from the file and running all three CI jobs
  against it -- ruff, mypy and the full 624-test suite -- rather than pushing
  and watching, which is how the two previous attempts were spent.

### Tests
- `test_setup_suggests_module_area_on_first_creation` asserts a new module device
  lands in its bus area, and `test_reload_keeps_user_area_when_router_area_list_is_lost`
  reproduces the field report: a user-moved module keeps its area and an untouched
  one keeps the area it was created in, after re-registering with `router.areas`
  emptied. `_register_bus_devices` had no test coverage at all before, which is
  how the clobbering survived the v3.1.9 round.

## v3.2.1

### Fixed
- **The hub uid is now normalised the same way on both sides.** It was
  `mac.replace(":", "")` here and, after a core-review suggestion,
  `.replace("-", "").upper()` in the core integration. Both integrations share
  this domain's registry, so the divergence would have orphaned the devices and
  entities keyed by the uid for every installation migrating to core. Both now
  strip `:` and `-` and lower-case. `_async_hub_mac` in the config flow uses the
  same spelling, so the entry id cannot drift from the device identifiers.

  **Why lower case is the safe spelling** (measured 2026-08-09 on a live
  installation, replacing the earlier hand-wave "which is what hubs report
  anyway"): the SmartHub runs on a Raspberry Pi, and `lan mac` comes from the
  Linux network stack, which renders MACs lower-case and colon-separated
  (`/sys/class/net/*/address`). The library passes the value through verbatim --
  it normalises nothing -- so the notation is decided there, not by us. The
  registry of a real installation stores `e45f0131c84b` for a hub reporting
  `e4:5f:01:31:c8:4b`, i.e. the new spelling is byte-identical to the old one
  and the change is a no-op. Note the hub *does* upper-case the MAC elsewhere
  (the device name is `SmartHub_E45F0131C84B`), which is the argument for
  keeping the normalisation rather than relying on the current behaviour.

  **Blast radius, if it ever were not a no-op:** the uid keys the hub device
  (`<uid>`) and the router device (`rt_<uid>`) -- 2 of 13 devices on the
  measured installation -- and 45 of its 345 entities. Module devices carry
  their own bus ids (`0801012438800001`) and are unaffected. Earlier notes in
  this file claimed the uid prefixes *every* device and entity; that was wrong.

### Changes
- **The platforms no longer poke a private entity attribute for the first-creation
  area.** `cover`, `event`, `light`, `number`, `sensor` and `switch` each assigned
  `entity._initial_area_id` from outside, every one of them silencing `SLF001`.
  `HbtnAreaMixin` now offers `set_initial_area()`, which removes all six
  suppressions -- the last ones of that kind in the integration. A setter rather
  than a constructor argument because the unique id only exists once the entity is
  built, and that id is what decides "newly created"; core's sensor platform can
  use a constructor parameter only because it derives the id as a string there.

## v3.2.0

Promotion of v3.2.0b1, code unchanged.

### Verified on hardware
- A Raspberry Pi installation migrated a real v1 entry: `version: 2`,
  `habitron_host` -> `host`, `websock_token` preserved, integration loaded with
  all entities and a working hub connection.


Config-entry key alignment ahead of the core migration, plus the entry migration
that makes it non-breaking.

### Changes
- **`habitron_host` -> `CONF_HOST`.** Core review asked for the shared
  `homeassistant.const.CONF_HOST` (value `"host"`) instead of the
  integration-specific key; the core PR carries the same change. Since both
  share the `habitron` domain, a user moving from HACS to core keeps the very
  same config entries -- so the two sides have to agree on the key.
- **`async_migrate_entry` + `VERSION = 2`.** A v1 entry is renamed in place. The
  websocket token stays: unlike the core PR (which drops it, having no consumer
  for it yet), this integration really uses it for SmartController Touch and
  Assist.
- **`update_interval` dropped from the entry data.** The key predates the move
  to a fixed `SCAN_INTERVAL`; neither this integration nor core has read it
  since, so the v1 -> v2 step removes it rather than carrying it forward. Found
  on a real installation while checking the migration result.
- **`KEY_TOKEN` moved to `const.py`.** `smart_hub.py` read
  `config.data["websock_token"]` as a raw string, bypassing the constant that
  `config_flow.py` defined; `diagnostics.py` repeated the literal in its redact
  list. All three now share one definition.

### Ordering (important)
- This has to reach users **before** the core integration ships. Once an entry
  is on version 2, an older HACS build (`VERSION = 1`) refuses it as "created by
  a newer version" -- so a user stepping back from core to HACS 3.1.x would find
  a broken entry. Beta first for exactly that reason.

### Tests
- `test_migrate_v1_entry_renames_the_host_key` sets up a real v1 entry and
  asserts the rename, the retained token and a loaded entry. Verified to fail
  with the rename removed.

## v3.1.11

Decodes the cover autostop counter's "off" marker; needs `habitron_client` 2.0.13.

### Fixed
- **A disabled autostop switched the cover output off after 255 seconds
  (`cover.py`).** The router transmits the delay for switching a cover output
  off after the end position as a single byte (`FF 0B` description record) and
  uses `255` for "no automatic switch-off". The library passed the byte through
  raw, and both `HbtnShutter._handle_coordinator_update` and the `HbtnBlind`
  override guarded on `self.stop_delay >= 0` -- a condition an unsigned byte can
  never fail. So instead of skipping the switch-off, the entity scheduled it
  with a 255 second delay, and `_schedule_stop` held that task against further
  ticks. The `>= 0` looks like it was written for exactly this intent, but no
  negative value ever reaches it.
- **Fix in the library, not here.** `habitron_client` 2.0.13 decodes the marker
  (`_parse_router.py`), so `Router.cover_autostop_del` is `int | None` with
  `None` for "disabled" -- protocol knowledge stays out of the integration, the
  line the core review asked for. Both entities now guard on
  `stop_delay is not None`, and the two endpoint branches collapsed into one
  condition. `0` remains a valid delay ("stop immediately") and is covered by a
  test, since a truthiness check would have quietly broken it.

### Not done here
- The core PR keeps its `habitron_client==2.0.12` pin; the bump goes in with the
  next round.

## v3.1.10

Fixes the colour-LED brightness latch in `HbtnColorLight`.

### Fixed
- **Colour LED relit black (`light.py`).** `_handle_coordinator_update` reset
  `_brightness` to `0` whenever the module reported all three channels as zero,
  i.e. every time the LED was off. A following attribute-less `light.turn_on`
  then computed `bright_factor = 0` and -- because of the per-channel
  `max(..., 1)` floor -- wrote `[1, 1, 1]` to the bus: nominally on, visually
  black. The next poll read that back as `max_channel == 1`, so `_brightness`
  became `1` and `_rgb_color` was rescaled to `(255, 255, 255)`, destroying the
  previous colour and latching the LED at "on and black" for every further
  toggle. Both the last colour and the last brightness are now retained while
  the LED is off, so a plain `turn_on` relights what was there before.
  No guard is needed in `async_turn_on`: `_brightness` starts at `255` and is
  only ever assigned `max_channel > 0` or a service value, and the light service
  routes `turn_on` with `brightness == 0` to `turn_off`
  (`homeassistant/components/light/__init__.py`). The retained value is also
  never visible while the LED is off -- `LightEntity.state_attributes` reports
  `brightness` as `None` whenever `is_on` is `False`.

### Tooling
- **ruff pinned to 0.15.14.** `requirements_test.txt` asked for `ruff>=0.13`, so
  CI drifted onto a release that enables `PLR0917` ("Too many positional
  arguments") -- a rule HA core does not run -- and 17 pre-existing findings
  turned the `Tests` workflow red. ruff is now pinned to the exact version core
  pins in `requirements_test_pre_commit.txt`, and `required-version` in
  `pyproject.toml` moves from `>=0.15.15` back to core's `>=0.15.14`.

## v3.1.9

Reworks area assignment so a deviating bus area is applied **once, at first
creation**, instead of on every setup.

### Fixed
- **Area overwritten on every reload.** `async_assign_entity_area` was called
  after `async_add_entities` and unconditionally (re-)applied the computed area
  each setup, clobbering a later user area move -- and resetting non-deviating
  entities to `None`. Because HA registers entities asynchronously
  (`config_entry.async_create_task`), that post-add pass also ran before new
  entities were registered, so the area only landed on a *later* run.

### Changed
- New `HbtnAreaMixin` + `deviating_area_id` in `_helpers.py`. Each platform
  (sensor, cover, light, number, event, switch) snapshots the already-registered
  unique ids *before* `async_add_entities`, sets `_initial_area_id` only on a
  newly-created entity, and the mixin applies it from `async_added_to_hass`
  (after registration). `switch` outputs keep the hidden-duplicate propagation
  via `_initial_area_propagate`. The old `async_assign_entity_area` helper is
  removed. Analog inputs are now derived from the model's `analogins` rather
  than hard-coded module type codes.

## v3.1.8

Bumps `habitron_client` to 2.0.12 and trims a needless host-diagnostics poll.

### Fixed
- **Blocking discovery (`habitron_client` 2.0.12).** `discover_smarthubs` called
  the socket-opening `get_own_ip` inline on the event loop; it now runs in an
  executor.
- **Host-diagnostics poll (`smart_hub.py`).** `update()` now returns before
  querying `get_smhub_update()` when the hub exposes no diagnostic members
  (every non-Raspberry-Pi platform), instead of fetching and discarding the
  response on every 10-second tick.

## v3.1.7

Bumps `habitron_client` to 2.0.11. No integration code changed.

### Fixed
- **Module status diagnostics (`habitron_client` 2.0.11).** The library now
  names `diags[0]` — where every `_status_*` writes `MODULE_STAT` — `Status`
  for every module kind. Smart Controller / Mini / IO2 previously overrode the
  diagnostics list without a `Status` name, so `sensor.py`'s name-based filter
  never created their status entity; other modules bound the status sensor to a
  slot that received no status value (dimmers showed the power temperature).
  Member numbers are unchanged, so existing status/power-temp entity_ids stay
  stable; Smart Controller / Mini / IO2 gain a status sensor.

## v3.1.6

Completes the router-status fix shipped in 3.1.5 on the integration side.

### Fixed
- **Router telemetry push subscription (`sensor.py`).** 2.0.10 refreshes the
  router status (currents, voltages, channel timeouts) on every poll, but the
  `CURRENT`/`VOLTAGE`/`TIMEOUT` sensors were coordinator-only and the
  coordinator runs `always_update=False`, keyed on the compact-module CRC. A
  router-only change therefore never reached the entities. `HbtnDescribedSensor`
  now supports a `subscribe_fn` (as the per-module and eKey sensors already
  did); the three router descriptions subscribe to their bus member, whose
  `notify()` the library fires on change. Without this, 3.1.5's fix was
  ineffective for exactly these sensors.

## v3.1.5

Bumps `habitron_client` from 2.0.8 to 2.0.10 (skips 2.0.9). No integration code
changed; both fixes live in the library.

### Fixed
- **Router status refresh (`habitron_client` 2.0.10).** `async_refresh_system`
  now reads the router status on every poll instead of only when the module
  compact-status CRC changes. Router currents, voltages, channel timeouts and
  `sys_ok`/health change independently of the modules, so gating their read on
  the module CRC left those sensors (and the health repair) stale on an
  otherwise idle bus. The compact-status CRC still gates the per-module status
  distribution; the mirror-down (hub reboot) edge is now also caught on a quiet
  bus.
- **eKey finger-number sensor (`habitron_client` 2.0.9).** The FINGER push event
  now updates the finger-number member (`sensors[1]`), normalized like the
  polled parser, so it no longer lags until the next poll. HACS was still on
  2.0.8 and had not shipped this.

### Fixed
- **Hostname resolution (`communicate.py`).** `get_host_ip` is `async` in
  `habitron_client` ≥ 2.0.9; `async_setup` handed it to
  `async_add_executor_job`, which only *builds* the coroutine and assigned that
  (unrun) to `self._host`. Every hostname-based setup then passed a coroutine to
  `async_get_source_ip`/`HabitronClient`. Now awaited directly. IP-based configs
  set `_host` in `__init__` and the `local` sentinel uses the still-sync
  `get_own_ip`, so only hostname setups were affected. The test doubles were
  sync `return_value` mocks that hid this; they are now `AsyncMock`.
- **Blank entry title (`config_flow.py`).** `test_connection` returns
  `(True, "")` when the TCP probe succeeds but the metadata query is unanswered.
  `validate_input` now falls back to the probed address (`host_name or
  host_to_test`) so an entry is never created with an empty title.
- **Minimum host length (`config_flow.py`).** Dropped the `len(host) < 4`
  rejection (and the now-unreachable `InvalidHost` machinery). Valid short LAN
  names like `pi`/`hub` are for the connection probe to accept or reject.
- **SSDP duplicate detection (`config_flow.py`).** The SSDP step compared the
  configured host raw while only canonicalising the discovered side, so a hub
  added manually as `smarthub.local` was not matched against a discovery
  reporting its IP. `_is_device_already_configured` is now async and
  canonicalises both sides through `_async_canonical_host` (name resolution +
  `local` sentinel), and the SSDP step reuses it. A test fixture that resolved
  *every* host to one IP was replaced with a realistic resolver.

### Changed
- **Host diagnostics gating (`smart_hub.py`, `sensor.py`).** `Diagnostic`/
  `Sensor` default to 0, a plausible reading for CPU load or disk usage. A
  `host_diags_valid` flag now gates the SmartHub host sensors to `None`
  (`unknown`) until the first successful `update()`, and that first success
  notifies every member so entities whose value equals their placeholder still
  publish.
- **Discovery confirm (`config_flow.py`).** A briefly-offline hub
  (`CannotConnect`/`HostNotFound`) is surfaced on the confirm form as
  `cannot_connect` instead of aborting; unexpected errors are logged before the
  `unknown` abort. `validate_input` narrows its swallow to
  `(OSError, TimeoutError, HabitronError)` so a genuine bug still surfaces.

## v3.1.3

Refines the `module_fault` repair flow (`repairs.py`).

### Changed
- **Ignore in every step.** The restart and power-cycle confirm steps are now
  `async_show_menu` menus offering the action *or* "Ignore" (previously a single
  Submit button ran the action with no way to dismiss). Ignoring calls
  `issue_registry.async_ignore_issue(..., True)`, so the issue is hidden with
  standard HA semantics until the user re-enables it — not resolved-and-recreated
  on the next health poll.
- **Room controllers.** An `F1` communication timeout on a `SmartController` no
  longer offers a channel power cycle: a room controller has its own 230 V
  supply, so cutting the router channel would not reset it (and would needlessly
  reset the channel's other modules). A new `room_controller_unreachable` step
  shows only the fault text — no channel, no co-located module list — and offers
  Ignore.

Adds the `menu_options`, `room_controller_unreachable` and `abort.ignored`
strings in `strings.json` and `translations/de.json`, plus repair-flow tests for
the room-controller and ignore paths.

## v3.1.2

Housekeeping release, no code changes to the integration itself. Two Home
Assistant long-lived access tokens that had been left in commented-out example
lines of `__init__.py` and `communicate.py` were scrubbed from the entire git
history (`git filter-repo --replace-text`, all branches and tags force-pushed).
The tokens had already been revoked in Home Assistant, so they carried no live
access; this release exists so HACS/core review sees a clean history and a fresh
tag. No manifest, entity, or behavioral changes.

## v3.1.1

Pulls in `habitron_client==2.0.8` and surfaces the SmartHub's new per-module
operate-mode fault detection.

### Added
- **Per-module health.** The SmartHub now fires a `SYS_ERR` (event type 16) HA
  event **per module** (`mod_id > 0`) whose `arg1` is a one-byte fault bitmask
  (`arg2` reserved). The library applies it to a new notifiable
  `Module.health` member (`habitron_client` ≥ 2.0.8) and exposes
  `decode_module_faults()` / `ModuleFault`, mapping the bitmask to display codes
  and labels. The bit layout is the fixed contract shared with the SmartHub
  firmware (`0x08` reserved):

  | bit | code | label |
  | --- | --- | --- |
  | `0x01` | F1 | Timeout Modulkommunikation |
  | `0x02` | F2 | Fehler Modulkommunikation |
  | `0x04` | F4 | Abspeicherfehler |
  | `0x10` | F16 | Fehler Leistungsteil |
  | `0x20` | F32 | Fehler Ekey/GSM-Kommunikation |
  | `0x40` | F3 | Weiterleitungstabelle nicht geheilt |
  | `0x80` | F5 | Spiegelung gestört |

- **`ModuleHealthSensor`** (`binary_sensor`, `problem` device class, diagnostic
  category) bound to `module.health`; the active `fault_codes` and `faults`
  (code + label) are exposed as attributes. `arg1 == 0` means the module is
  healthy again.
- **Repairs issue per module** (`health.py`): `async_setup_module_health_issues`
  subscribes each `module.health` member and mirrors it into a `module_fault`
  repair issue (stable id `module_fault_<module-uid>`, severity ERROR, the fault
  list passed as a translation placeholder, `is_persistent=False` so the user can
  also Ignore it). `arg1 == 0` deletes the issue. The subscription is independent
  of the diagnostic entity so faults are tracked even when that entity is
  disabled. The issue carries `{entry_id, module_uid}` in its `data` for the fix
  flow.
- **Fixable repair flow** (`repairs.py`, `ModuleFaultRepairFlow`): the issue is
  `is_fixable=True` and offers a recovery action picked from the module's *live*
  fault mask at click time:
  - **F1 (comm timeout, `0x01`) set** → the module is unreachable on the bus, so
    a restart command would not arrive. Step `confirm_power_cycle` offers a
    **channel power cycle** (`comm.async_power_cycle_channel`) and warns that the
    whole channel (pair) drops, listing the co-located modules from
    `router.chan_list`. F1 takes precedence even when combined with other bits.
  - **otherwise** → step `confirm_restart` offers a plain
    **module restart** (`comm.module_restart(module.addr)`).
  - The flow re-reads the model on every step: a cleared mask completes the flow
    (HA drops the issue), an unloaded hub / removed module aborts
    (`module_unavailable`), an unmapped channel aborts (`channel_unknown`).

The existing global router `SYS_ERR` path (`mod_id == 0`, router system-error
state / `router_system_error` issue) keeps its own contract and is untouched.

### Fixed
- **Per-module sensor entity_ids restored (3.1.0 rename regression).** Beta
  3.1.0b1 appended the description `key` to *every* `HbtnDescribedSensor`
  unique_id, including the per-module humidity/illuminance/wind/airquality
  sensors whose `nmbr` is already unique
  (`Mod_{uid}_snsr{n}` → `Mod_{uid}_snsr{n}_{key}`). The changed unique_id made
  Home Assistant register fresh entities, and 2026.6's entity-id area prefix
  rewrote their entity_ids to `sensor.<area>_<device>_<name>`; temperature and
  climate (stable ids) were untouched — hence only some sensors moved. The key
  suffix is now opt-in via a new `HbtnSensorEntityDescription.disambiguate`
  flag, set only on the colliding router streams (current/voltage/timeout). A
  one-time, idempotent migration in `async_setup_entry`
  (`_async_restore_legacy_sensor_ids`) realigns the per-module sensors: it drops
  the suffixed duplicate when the original bare-id entry still exists (upgrade
  case — the original entity_id takes over), otherwise rewrites the unique_id in
  place (fresh 3.1.0b1 install). A regression test pins both unique_id formats so
  any future format change fails CI.
- **Colour LED brightness on a colour-only `turn_on`.** When `async_turn_on`
  gets `rgb_color` without `brightness`, `HbtnColorLight` now derives the
  brightness from the highest RGB channel and rescales the colour to 100 %,
  mirroring `_handle_coordinator_update`. Previously the colour was applied
  against the stale `_brightness`, so an off LED (`_brightness == 0`) produced
  `(1,1,1)` and stayed invisible. The added normalisation also keeps the
  write/read round-trip consistent — a sub-255 colour is no longer dimmed twice
  (`dimmed = normalized_rgb * max_channel / 255 == input rgb`), so the state no
  longer jumps on the next coordinator update.

## v3.1.0

Pulls in `habitron_client==2.0.7` and ports the latest code-review improvements
(previously released as betas v3.1.0b1–b5).

### Changed
- **eKey finger-name sensor** now reports stable enum keys instead of hardcoded
  German text, with localized labels (en/de) supplied via translations
  (`SensorDeviceClass.ENUM`). ⚠ The entity **state values change** (e.g.
  `left_thumb` instead of "Daumen links"); the displayed label stays localized.
- Hub-acting services (`hub_restart`, `mod_restart`, `save_*`, …) accept an
  optional **device** target to pick a specific SmartHub. With a single
  configured hub the device may be omitted, so existing single-hub automations
  keep working unchanged.
- `.smc` module-definition formatting moved into the library
  (`get_module_definitions_smc`), with length validation against truncated
  responses.
- Diagnostics use public `SmartHub` properties (`smhub_type`/`smhub_name`)
  instead of private attributes.
- Routine setup logging downgraded from info to debug.
- Removed the unused `set_host` reconfiguration path (reconfiguration runs
  through the config flow's reload).
- Added public-surface tests (notify/text/diagnostics, system command + WebRTC
  platforms, hub setup via the config-entry path) and a shared setup fixture.
- Minor cleanups: coordinator uses the config entry directly; corrected internal
  comments and copy-paste property docstrings.

### Fixed
- **APK upload to the SC Touch** failed with an invalid-scheme error: the
  firmware download URL was built from `hass.config.internal_url`, which is
  `None` unless explicitly configured, producing a scheme-less address the
  Touch app rejects. URLs are now built via `get_url`, which always returns an
  absolute URL (internal, auto-detected, or external). The same fix applies to
  media-player artwork and TTS/media URLs.
- **Entity area assignment** now resolves each Habitron area to its real HA
  area-registry id (creating the area when needed) instead of a slugified name.
  A slugified name does not reliably match an area id (renames, umlauts,
  duplicate names), so entities could end up with a dangling area. Applies to
  **all** entity platforms.
- Duplicate `unique_id` for described router sensors (timeout/current/voltage all
  shared `…_snsr0`); each now appends its description key.
- `PARALLEL_UPDATES = 0` for the read-only, push-driven sensor platform.
- Diagnostic "lan" icon now reflects the current value (it lagged one update).
- Module-number service fields reject out-of-range values (only 1..64).
- **HACS/hassfest manifest validation**: removed the core-only `homeassistant`
  key and ordered the keys correctly (`domain`, `name`, then alphabetical), so
  hassfest accepts the manifest. The minimum Home Assistant version is declared
  in `hacs.json` (`2026.4.0`).

## v3.0.2

### Fixed
- Resolves the recurring "Unexpected error fetching Habitron updates data" /
  malformed SmartHub diagnostics at the root. The bus client now uses a fresh
  socket per command (as the original synchronous client did) instead of one
  persistent connection. The persistent connection could be left shifted by one
  frame after an interrupted exchange, so every later poll read the previous
  command's response — recurring roughly every 20 s until the integration was
  reloaded. Per-command sockets make that desync impossible; responses are also
  validated by marker byte and length. Requires `habitron_client==2.0.6`.

## v3.0.1

### Fixed
- A malformed/garbled SmartHub diagnostics response (one containing control
  characters) no longer crashes the update coordinator with repeated
  "Unexpected error fetching Habitron updates data". The host-diagnostics fetch
  shares the bus status tick; a bad response is now treated as a transient
  protocol error and that tick's diagnostics are skipped, while the bus status
  keeps updating. Requires `habitron_client==2.0.5`.

## v3.0.0

Major release: the device model and bus-protocol parsing now live in the
`habitron_client` PyPI library; the integration is a thin wrapper. Requires
`habitron_client==2.0.4` (installed automatically).

### Changed
- **Thin-wrapper architecture.** Module/router parsing, the protocol indices and
  the bus transport moved into `habitron_client` (v2). Entities bind to library
  members via per-member listeners and forward commands through the library. No
  user-visible behaviour change is intended over v2.10.x.

### Fixed
- **Smart Controller Mini colour LEDs** update their on/off + colour state again
  via the mirror/poll, independent of output events.
- **Recovery after a SmartHub reboot.** A flaky/rebooting hub during setup now
  retries instead of failing permanently, and the router mirror is restarted on
  the reboot edge so events resume without a reload.
- **Router firmware version** no longer shows garbled text: a short (payload-less)
  bus acknowledgement is handled as such instead of being parsed as data.
- **Duplicate discovery.** A hub already configured under the `local` host is no
  longer offered again when rediscovered via SSDP at its LAN address.
- **Transient host-diagnostics errors** no longer mark every entity unavailable
  (host diagnostics are decoupled from the bus status tick).

## v3.0.0b2

### Fixed
- Smart Controller Mini colour LEDs now update their state (on/off and colour) via the mirror/poll again, independently of the output events. Requires `habitron_client==2.0.1`.

## v3.0.0b1

### Internal
- The device model and bus-protocol parsing now live in the `habitron_client` library (v2.0.0); the integration is a thin wrapper that binds entities to library members and forwards commands. No user-visible behaviour change is intended — this is a structural refactor ahead of the Home Assistant core submission.

### Note
- Beta release. Requires `habitron_client==2.0.0`. Please report any entity or state that differs from v2.10.3.

## v2.10.3

### Fixed
- Button and finger events no longer log an "invalid event type" warning on release.

## v2.10.2

### Fixed
- Transient bus timeouts are handled cleanly instead of logging an error traceback.

## v2.10.1

### Fixed
- Air-quality sensor no longer logs an invalid AQI device-class warning.
- Smart Touch corner LED labels are parsed correctly.
- No spurious error when the hub posts an event during startup.

### Internal
- Firmware versions polled by a dedicated round-robin coordinator, off the entity poll path.
- Less log noise (firmware/assist/network-info downgraded; auth token no longer logged).
- Entities update only when the bus status actually changes.

## v2.10.0

### New feature
- Each display module (incl. Smart Touch) gets a `text` entity — set its value to show free text on the module display, empty clears it.

### Breaking
- The per-module display notify entity (`notify.<module>_messages`) is replaced by that `text` entity; GSM/SMS notify is unchanged.

## v2.9.0

Restores free-text notify messages to modules; requires habitron_client 1.0.4.

### New feature
- `notify.<module>` sends arbitrary free text to a module's display.

## v2.8.0

Bug-fix and Home-Assistant-Core readiness release; upgrades to habitron_client 1.0.3.

### Fixed
- ekey *Identifier Value* sensor was dropped at startup (shared a unique ID with the user-name sensor).
- SSDP re-offered an already-manually-added SmartHub; now matches on host/IP and adopts the stable ID.

### Changed
- Config flow shows field descriptions and translated abort messages.

### Internal
- Core-submission prep: ruff/mypy aligned with core, all findings fixed, README updated, dead pipeline-option path removed (no functional change).

## v2.7.0

Migrates to habitron_client 1.0.0 (fully async, strict-typed); HbtnComm transport rewritten. No visible change for typical users — ids, states and history are preserved.

### Changed
- Persistent TCP connection per entry; transient reconnects handled inside the library.
- Quality Scale: full Platinum (52 rules); new Tests CI gate (ruff/mypy/pytest) before auto-release.
- Notify entities no longer forward free-text messages — only numeric stored-message ids; non-matching payloads log a warning and skip.

### Fixed
- Media-player Music-Assistant proxy lookup no longer logs a WARNING every 3 s when no MA player is routing (moved to DEBUG).

## v2.6.3

### Fix
- select mode

## v2.6.1 + v2.6.2

### Fix
- Improved support for colors

## v2.6.0

### Fix
- Sensor name from module

## v2.5.10

### Fix
- Find correct apk version

## v2.5.9

### Fix
- Firmware in share
- Missing LEDs

## v2.5.8

### Fix
- Update of sw sc_touch version

## v2.5.7

### Fix
- Improved robustness of webrtc connection

## v2.5.6

### New feature
- Remote reset for Smart Touch

### Fix
- Handling of undefined area indices

## v2.5.5

### New feature
- Battery current for Smart Touch
- Abort recognition

## v2.5.4

### New feature
- Color leds for Smart Touch

### Fix
- Event triggers tested with HA 2024.4

## v2.5.3

# New feature
- Event triggers compatible to HA 2024.4 ff.

## v2.5.2

# New feature
- Improved event triggers for buttons and ekey fingers

## v2.5.1

### New feature
- External climate controller appears as 2nd controller if enabled

## v2.5.0

### New feature
- Additional battery sensors for Smart Touch

## v2.4.9

### Fix
- hvac_modes remain if hvac set to off

## v2.4.8

### Fix
- Set areas for substituted switch entities

## v2.4.7

### Fix
- Correct assignment of areas with German letters ä,ö,ü,ß

## v2.4.6

### Fix
- Analog output only available  for Smart Controllers

## v2.4.5

### New feature
- Climate control mode / controller no can be modified

### Fix
- LED numbering and event

## v2.4.4

### New feature
- Support of analog output for Smart Controllers

## v2.4.3

### Fix
- Forward link to configurator

### Fix
- Changed init sequence for better stability

## v2.4.2

### Fix
- Installation of iconset
- Outdoor temperatures: data format of negative temperatures
