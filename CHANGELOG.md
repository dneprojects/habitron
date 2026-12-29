# Latest changes

User-facing release notes. For the detailed technical changelog see
[`developer_doc.md`](developer_doc.md).

## v3.5.5b3
- Beta. Needs habitron_client 2.11.0.
- New: a new wake word model from Smart Training can be used at once, with the previous one running along as a check (needs a Smart Training app and a panel app with support for it).

## v3.5.5b2
- Beta. Needs habitron_client 2.11.0.
- Fixed: Smart Training showed a Smart Touch of a second SmartHub under the name of a module of the SmartHub app.

## v3.5.5b1
- Beta. Needs habitron_client 2.11.0.
- New: the Smart Training app runs only while the installation has a Smart Controller Touch; if you stop it yourself, it stays stopped.
- New: with Smart Training, the wake word clips of the Smart Touch panels go to the app, and the panels get the wake word models trained from them (panel app with support for it).
- New: Smart Training pauses during voice commands and backups.

## v3.5.4
- Needs habitron_client 2.10.1.
- Fixed: color LEDs keep their last color over a restart of Home Assistant, even if the module reports none.
- Fixed: corner LEDs that are off no longer show as on for some seconds when the ambient light changes.
- Fixed: the repair dialog of an unreachable module that is alone on its channel did not open.

## v3.5.3
- Needs habitron_client 2.10.0.
- New: ekey sensor "Access" shows whether a press was granted, the user is disabled, the finger is not released or unknown.
- Fixed: a finger that is not released for its user showed as a disabled user with a negative finger value.
- Changed: per-user ekey events fire only for a granted press; the finger event carries the outcome as `access`, the user is no longer negative.

## v3.5.2
- Needs habitron_client 2.9.0.
- New: the SmartHub reloads the integration after configuration changes (SmartHub with reload support; a remote SmartHub needs an administrator's token).

## v3.5.2b1
- Beta. Needs habitron_client 2.9.0.
- New: the SmartHub reloads the integration after configuration changes (SmartHub with reload support; a remote SmartHub needs an administrator's token).

## v3.5.1
- Needs habitron_client 2.8.0.
- Changed: every module shows its product name as device model (e.g. Smart Controller Compact, Smart Dim, Smart Com E).

## v3.5.1b1
- Beta. Needs habitron_client 2.8.0.
- Changed: every module shows its product name as device model (e.g. Smart Controller Compact, Smart Dim, Smart Com E).

## v3.5.0
- New: SC Touch panels learn from their wake word runs and can store their wake word clips in `config/habitron/wakeword` (SC Touch app 1.5.6 or later).
- Changed: a voice run without recognized text no longer asks again; "not understood" is spoken in the assistant's language.
- Changed: translated names for unnamed outputs, sensors, covers, SMS targets and the panels' battery and temperature sensors; entity IDs and own names stay.
- Changed: host and token are changed with "Reconfigure" only; the token is hidden and can be removed.
- Fixed: the Smart Controller Mini climate entity showed air quality as humidity.
- Fixed: climate and setpoint number stay in step.
- Fixed: panel battery and temperature reports filled the recorder database.
- Fixed: camera streams and snapshots with incomplete or missing panel answers.
- Fixed: missing setup texts and rooms of disabled entities.

## v3.4.10b6
- Beta. Changed: sensors, outputs, covers and SMS targets without a name on the bus get translated names, e.g. "Ausgang 3", "Strom Kanal 2", "Spannung 24V"; temperature, humidity and illuminance take Home Assistant's own name. Entity IDs and names set by the user stay.
- Beta. Changed: host and token are changed with "Reconfigure" only; the options keep the SC Touch users. The token is hidden, an empty field keeps it, "Remove token" deletes it.
- Beta. Changed: failed panel commands (announcement, media state, next/previous track) answer with a regular Home Assistant error.

## v3.4.10b5
- Beta. Changed: the panel's battery and temperature sensors have translated names, e.g. "Akkustand" instead of "Battery Level".
- Beta. Changed: the hub's log level selects are listed under configuration.
- Beta. Changed: the ekey user sensor shows Home Assistant's own "unknown" for a person who is not enrolled or a reader error, instead of the English words.
- Beta. Changed: newly added devices without a bus area, and the hub, are no longer put into an English "House" area.
- Beta. Changed: the voice satellite uses only public Home Assistant interfaces, so Home Assistant updates are less likely to break it.
- Beta. Fixed: changing a setpoint on the climate entity or its setpoint number updates the other one at once.
- Beta. Fixed: a camera snapshot or stream start ends at once when the panel disconnects or the integration reloads, instead of waiting for its timeout.
- Beta. Changed: the hub's CPU frequency shows in GHz with one decimal on new installations.
- Beta. Changed: routine panel, media and camera messages log at debug level instead of info.

## v3.4.10b4
- Beta. Fixed: the climate entity of a Smart Controller Mini no longer shows air quality as humidity.
- Beta. Fixed: English texts were missing for module health, and several setup texts showed raw `[%key:…]` references.
- Beta. Fixed: the dialog for a discovered SmartHub has a title and text.
- Beta. Fixed: reconfiguring a hub reloads it once instead of twice.
- Beta. Fixed: an entity that starts disabled still gets its own room, and a deleted entity keeps the user's room when it comes back.
- Beta. Fixed: "Mirror started" on the router updates without a module change.
- Beta. Fixed: panel battery and temperature reports no longer fill the recorder database.
- Beta. Fixed: a camera stream no longer fails when the panel leaves out ICE fields, and ends at once when the panel sends no answer.
- Beta. Fixed: the end of a voice command always reaches a full audio queue.
- Beta. Changed: "not understood" is spoken in the language of the voice assistant.

## v3.4.10b3
- Beta. Changed: wake word near misses (SC Touch app 1.5.10) are kept in their own subfolder `near_miss` with their own limit of 500, so they never push out real triggers.

## v3.4.10b2
- Beta. Changed: a voice run without recognized text no longer listens again with "Wie, bitte?"; after silence it ends quietly, after unrecognized speech it says "Das habe ich nicht verstanden."

## v3.4.10b1
- Beta. New: at the end of a voice run, an SC Touch panel learns whether text and an intent were recognized, for its wake word clips (SC Touch app 1.5.6).
- New: an SC Touch panel can store its wake word clips in `config/habitron/wakeword`, at most 500 per panel, when enabled in the app (SC Touch app 1.5.7).

## v3.4.9
- Needs Home Assistant 2026.12 and habitron_client 2.7.4; SC Touch app 1.5.2 or later needs this version.
- New: the integration pairs itself with the Smart Hub app and signs every command; a repair notice appears when the hub refuses the commands or is too old to pair.
- Changed: event type `long_press` is now `long_press_start`; input device triggers are replaced by the button triggers "Button pressed", "Button held" and "Button hold ended", existing automations keep working.
- Changed: button events use the Home Assistant standard names ("Single press", "Long press start", "Long press end").
- Changed: Habitron actions such as hub or module restart need an admin.
- New: an SC Touch panel accepts its bound user, an admin or the "Panel user" of the hub options; another user raises a repair notice with "Confirm" and "Decline".
- New: "Release panel bindings" in the hub options removes a panel's bound user.
- New: per panel selects "Assistant", "Finished speaking detection" and "Wake word" for the voice satellite.
- Fixed: "ask question" and "start conversation" listen for the reply; announcements wait until the panel has played them.
- New: repair notice "Router system error" listing the module faults, e.g. "19 Office: F1".
- Changed: a hub is identified by its LAN MAC; another hub at the stored address is not taken over.
- Changed: translated entity names; entity ids stay.
- Changed: the SC Touch app update looks for a newer APK as soon as a panel connects.
- Changed: "Smart Touch system command" fails for an unknown device or a panel that is not connected.
- Fixed: wrong or unknown states after a start, stale hub readings, and panels without voice after a start with two hubs.
- Fixed: set temperature dropped the half degree, the microphone switch never reached its panel, a repeated ekey finger did not fire.
- Fixed: module firmware update cleared the installed version, deleted HA areas came back, diagnostics showed the hub MAC.

## v3.4.9b16
- Beta. Added: "Release panel bindings" in the hub options removes a panel's bound user.

## v3.4.9b15
- Beta. Changed: with a panel user set in the hub options, a panel's bound user is still accepted, and other users raise the repair notice.

## v3.4.9b14
- Beta. Changed: button events use the Home Assistant standard names ("Single press", "Long press start", "Long press end"); finger names are capitalized.

## v3.4.9b13
- Beta. Changed: "Smart Touch system command" fails for an unknown device or a panel that is not connected instead of reporting success.

## v3.4.9b12
- Beta. Fixed: the repair notice about a panel's other user stays no longer once the panel's own user is back.
- Changed: the repair notice for a panel's new user offers "Confirm" and "Decline" and quotes the names; declined users are not reported again until a restart.

## v3.4.9b11
- Beta. Fixed: a late end report of a timed-out announcement no longer cuts the next announcement short.
- Changed: the repair notice "Router system error" no longer advises a router restart, which does not help with module faults.
- Fixed: with two hubs, a panel that connected while its hub was still loading stayed without voice, announcements and app version until the app was restarted.
- Changed: when an SC Touch panel connects, the app update looks for a newer APK at once instead of at the next 15 min check.

## v3.4.9b10
- Beta. Fixed: "ask question" and "start conversation" on an SC Touch panel did not listen for the reply.
- Fixed: "ask question" no longer hangs when the panel does not reply; it returns no answer after 15 s.
- Fixed: SC Touch firmware and app updates showed "unknown" instead of the installed version.

## v3.4.9b9
- Beta. Needed for SC Touch app 1.5.2; older integration versions refuse it.
- New: per panel selects "Assistant" and "Finished speaking detection" for the voice satellite.
- New: wake word select per panel (SC Touch app 1.5.2 or later), also in the voice assistant settings.

## v3.4.9b8
- Beta. Fixed: with a router system error the module faults were read every 10 s, which switched the router out of operate mode each time; they are now read once per fault.

## v3.4.9b7
- Beta. Needs habitron_client 2.7.4.
- Changed: the repair notice "Router system error" lists the module faults, e.g. "19 Office: F1".
- Changed: announcements wait until the panel has played them, with SC Touch app 1.5.0 or later.
- Fixed: announcements took 60 s and a second one failed.
- Fixed: a wake word while an answer was still playing was ignored.

## v3.4.9b6
- Beta. Needs habitron_client 2.7.3.
- Fixed: false repair notice "Router system error".
- Changed: voice satellite: start conversation keeps the context, ask question works, announcements wait until played.
- Note: automations with Habitron device triggers for inputs (short/long press) must use the triggers "Button pressed", "Button held" or "Button hold ended".

## v3.4.9b5
- Beta. Changed: Habitron actions such as hub or module restart need an admin; `update_entity` also allows the owner of the configured token.
- Changed: an SC Touch panel only accepts the HA user it was first connected with, an admin, or the new option "Panel user"; a different user raises a repair notice.
- Changed: device triggers only for ekey fingers; use the button triggers for inputs.
- Changed: translated entity names; entity ids stay.
- Changed: the GSM notify entity keeps its id when the number changes.
- Fixed: set temperature dropped the half degree.
- Fixed: the microphone switch never reached its panel.
- Fixed: wrong states after a start (covers, dimmers, colour light, analog outputs, contacts, rain and router sensors).
- Fixed: a repeated ekey finger did not fire, and a reload replayed the last finger.
- Fixed: a reconnecting panel lost its connection, voice runs and camera sessions were not cleaned up.
- Fixed: module firmware update cleared the installed version and showed success on failure.
- Fixed: bus errors in actions show a translated message.
- Fixed: deleted HA areas came back after a restart.
- Fixed: diagnostics showed the hub MAC in router and module ids.
- Fixed: repair notices about a changed unit or state class of counter, timeout, ekey and status sensors; they are resolved 15 minutes after a start.

## v3.4.9b4
- Beta. Fixed: setup failed with "incomplete module inventory" when a Smart Hub up to 3.6.8 reported exactly 23 or 46 modules. Needs habitron_client 2.7.2.
- Fixed: the status poll no longer overwrites the press code of a pulse input.

## v3.4.9b3
- Beta. Needs Home Assistant 2026.12.
- Changed: event type `long_press` is now `long_press_start`, for the new button triggers; automations on the event type need the new name.
- Changed: the device triggers "short pressed" and "long press released" are no longer offered, use the button triggers; existing automations keep working.
- Changed: a hub is identified by its LAN MAC; another hub at the stored address is not taken over.
- Changed: translated sensor names; memory and disk usage are diagnostic sensors.
- Changed: the statistics of status, ekey, timeout and logic sensors are deleted once.
- New: repair notice for a router system error.
- Fixed: sensors showed unknown after a start, hub readings went stale, CPU frequency showed Hz.
- Fixed: the setup form finds Smart Hub apps on the network again.

## v3.4.9b2
- Beta. Fixed: the connection error of a hub showed no cause and filled the log with translation errors.

## v3.4.9b1
- Beta. New: the integration pairs itself with the Smart Hub app on the same machine and signs every command; a repair notice appears when the hub refuses the commands or is too old to pair. Needs habitron_client 2.6.0.

## v3.4.8
- New: the Smart Energy Agent add-on connects itself via discovery and appears as its own device SEA, with sensors for tariff, cheap windows, electricity traffic light, next PV window and one per strategy.
- New: switches for the eight SEA strategies and a select for the SEA control level.
- Fixed: the SC Touch app update failed with 404 on the panel when the firmware folder changed after the HA start, and found the APK of a Smart Hub app only after reloading the integration.
- Changed: one SC Touch app is offered to the panels at every hub of a Home Assistant, the newest of the Smart Hub app and the folder `habitron/firmware`.

## v3.4.8b10
- Beta. Fixed: the SC Touch app update finds the APK of a Smart Hub app without reloading the integration, also when the hub reports its app name only after the start.
- Beta. Changed: one SC Touch app is offered to the panels at every hub of a Home Assistant, the newest of the Smart Hub app and the folder `habitron/firmware`.

## v3.4.8b9
- Beta. Fixed: the SC Touch app update failed with 404 on the panel when the firmware folder changed after the HA start.

## v3.4.8b8
- Beta. New: SEA sensors "Strom-Ampel", "Nächstes PV-Fenster" and "Ende PV-Fenster".

## v3.4.8b7
- Beta. The SEA client now lives in habitron_client 2.5.0.
- Changed: the SEA cheap-window sensors are no longer hidden at a fixed price; they show unknown.
- Removed: the SEA sensor "Regelung"; the select of the same name remains.
- Removed: the takeover of entities from 3.4.8b1.

## v3.4.8b6
- Beta. New: switches for the eight SEA strategies and a select for the SEA control level.

## v3.4.8b5
- Beta. New: one SEA sensor per strategy (off, prerequisite missing, ready, acting) for automations.

## v3.4.8b4
- Beta. New: SEA sensor "Tarif"; at a fixed price the two cheap-window sensors are hidden.

## v3.4.8b3
- Beta. Fixed: only 3 of the 15 SEA entities appeared; the entities from 3.4.8b1 now move to the SEA device and keep their ids.

## v3.4.8b2
- Beta. New: the Smart Energy Agent add-on connects itself via discovery and pushes its values to the device SEA.
- Removed: the `habitron.sea_update` service of 3.4.8b1.

## v3.4.8b1
- Beta. New: the Smart Energy Agent add-on appears as its own device with registered entities (service `habitron.sea_update`).

## v3.4.7
- Fixed: the Smart Nature wind no longer floods the history in calm weather.
- Fixed: hub, router and module links work when the add-on is hidden from the sidebar.
- Error messages no longer contain raw error text.

## v3.4.7b1
- Beta. Fixed: the Smart Nature wind sensor wrote thousands of states a day in calm weather, many of them tiny numbers like 1e-251. It now settles at 0 and only records real changes (habitron_client 2.4.1).
- Fixed: if the SmartHub runs as an add-on that is not shown in the sidebar, the links from the hub, router and module devices led nowhere. They now open the add-on through its app page.
- Error messages when the SmartHub cannot be reached no longer end in raw, untranslated error text; the details stay in the log.

## v3.4.6
- Devices show the Habitron product names as their model: Smart In 24 and 230, Smart Out R and T, Smart IO Mini, and Smart Com E, G and M for the ekey, GSM and M-Bus interfaces. Hardware variants keep their -1 or -2. Only the shown name changes; devices, entities and automations stay as they are.
- The documentation now installs through the Home Assistant Marketplace; the manual installation is gone.

## v3.4.5
- Fixed: with a second hub set up, or after the hub was briefly gone during startup, a SmartController Touch could lose its player and camera although it kept connecting: play, pause and volume ended in "no client for stream", the video in "no client connected", while speech went on working. Its commands reached the wrong hub's connection handling. They now always reach the hub the panel belongs to, and only that hub offers its camera.
- Fixed: on Home Assistant 2026.11 the SmartController Touch connection (player, camera, speech) failed to load with an import error. It works again, and still does on older Home Assistant versions.
- The ekey "Identifier Name" and "Finger Name" sensors show their fingerprint icon again instead of the default sensor icon.

## v3.4.5b1
- Beta. Fixed: with a second hub set up, or after the hub was briefly gone during startup, a SmartController Touch could lose its player and camera although it kept connecting: play, pause and volume ended in "no client for stream", the video in "no client connected", while speech went on working. Its commands reached the wrong hub's connection handling. They now always reach the hub the panel belongs to, and only that hub offers its camera.

## v3.4.4
- A Smart Controller now shows and changes the mode of **its own** group. It always said "Group 0" because on most installations every module sits in group 0 -- assign a controller to a group at the router and it follows that one, for the group mode, the alarm and day/night alike.
- A controller that is in group 0 no longer gets those three entities at all: they only repeated what the router already carries. If your installation had them, they are removed on the next start.
- The day/night selector is no longer filed under diagnostics and no longer disabled by default. A group's day/night need not follow group 0's, so it is something to operate, not to inspect. This also applies to the router's own.
- The diagnostics download now names each module's group.

## v3.4.4b1
- Beta. A Smart Controller now shows and changes the mode of **its own** group. It always said "Group 0" because on most installations every module sits in group 0 -- assign a controller to a group at the router and it follows that one, for the group mode, the alarm and day/night alike.
- A controller that is in group 0 no longer gets those three entities at all: they only repeated what the router already carries. If your installation had them, they are removed on the next start.
- The day/night selector is no longer filed under diagnostics and no longer disabled by default. A group's day/night need not follow group 0's, so it is something to operate, not to inspect. This also applies to the router's own.
- The diagnostics download now names each module's group.

## v3.4.3
- Removed: the five services that wrote configuration and status to file -- `save_module_smc`, `save_module_smg`, `save_router_smr`, `save_module_status` and `save_router_status`. They saved into a folder inside the integration's own directory, which is replaced wholesale on every update, so nothing kept there survived. If you call one of them from an automation or script, that call now fails.
- Links to the hub, the router and each module work from outside the house as well. They were built with the local address and port of Home Assistant hard-coded, so opening a device page over a remote (Nabu Casa) URL -- or behind HTTPS, a reverse proxy or a changed port -- led nowhere.
- Fixed: a module list the hub could not read was taken for "these modules are gone", and the devices were removed with their entities until the next successful read. That could happen after a hub restart or while the bus was busy. Such an answer is now recognised and the setup is retried instead; Home Assistant restores the devices with their names, areas and history.
- Fixed: every answer from the hub is now checked against its checksum. It was sent along all this time and never verified, and the two bytes were read in the wrong order -- so a garbled answer from the bus behind the hub could pass as data.
- Fixed: the hub's own readings -- CPU load and frequency, memory, disk, CPU temperature -- kept showing their last value when the hub stopped answering the query behind them. They now report themselves unavailable while that query fails, and come back on their own once it answers. Your modules were always unaffected.
- Fixed: if the hub failed to answer while the bus was being read, its event server could stay switched off across every setup retry, leaving the hub silent until it was restarted. It is now switched back on in every case.
- Fixed: events pushed by the hub were discarded unless the address it stamps them with matched exactly the one the integration had connected to, so a hub answering on a different interface or configured by host name had its pushes dropped. Every spelling that legitimately names the hub is now accepted.
- Fixed: the router firmware update addressed the wrong target. Reading a firmware version and installing one disagreed about how to address the router and the modules, so one of the two was always wrong.
- Fixed: while nobody had presented a finger, the ekey user sensor showed the literal text `None`, which reads like a name and cannot be translated. It is now simply unknown, as the finger sensor next to it has always been.
- The two hub percentage sensors are now labelled "Memory usage" and "Disk usage". They always reported *used* space, so the old "free" labels said the opposite of what the value means. Entity ids are unchanged, and a name you set yourself is kept.
- Internal, and nothing you should notice: the integration no longer has a command layer, a SmartHub class or an ekey decoding of its own -- the update coordinator owns the connection and the device model, and `habitron_client` handles the wire. A module is addressed by its own address on the bus. Please report anything that stopped reacting.
- Uses habitron_client 2.4.0.

## v3.4.3b7
- Beta. Fixed: if the hub failed to answer while the integration was reading the bus, its event server could stay switched off. Home Assistant would keep retrying the setup, and every attempt found the hub in that state, so a hub that had only stumbled once stayed silent until it was restarted. The event server is now switched back on in every case.

## v3.4.3b6
- Beta. The fingerprint reader's raw values are now resolved by `habitron_client` instead of by this integration. Nothing about the states changes, with one exception below -- the names, the "Error" and "Unknown" markers and the "-disabled" suffix are the same strings as before.
- Fixed: while nobody had presented a finger, the ekey user sensor showed the literal text `None`, which reads like a name and cannot be translated. It is now simply unknown, as the finger sensor next to it has always been. A freshly started entity no longer claims `None` either.
- Uses habitron_client 2.4.0.

## v3.4.3b5
- Beta. Fixed: the hub's own readings -- CPU load and frequency, memory, disk, CPU temperature -- kept showing their last value when the hub stopped answering the query behind them. Nothing said the value had gone stale, so it was indistinguishable from a live one. They now report themselves unavailable while that query fails, and come back on their own once it answers. Your modules are unaffected: their failures were always reported.
- Fixed: a module list the hub could not read was taken for "these modules are gone", and the devices were removed -- with their entities -- until the next successful read. That could happen after a hub restart or while the bus was busy. Such an answer is now recognised and the setup is retried instead. Nothing is lost when it happens: Home Assistant restores the devices with their names, areas and history.
- Fixed: every answer from the hub is now checked against its checksum. It was sent along all this time and never verified, and the two bytes were read in the wrong order -- so a garbled answer from the bus behind the hub could pass as data.
- Uses habitron_client 2.3.1.

## v3.4.3b4
- Beta. The last piece of the restructuring, and nothing about it should be visible: the integration no longer has a command layer of its own. Every command goes straight to `habitron_client`, which as of 2.3.0 knows the last few wire details the integration still had to encode itself. Please report anything that stopped reacting.
- Removed: the five services that wrote configuration and status to file -- `save_module_smc`, `save_module_smg`, `save_router_smr`, `save_module_status` and `save_router_status`. They saved into a `data` folder inside the integration's own directory, which is replaced wholesale on every update, so nothing kept there survived for long. If you call one of them from an automation or script, that call now fails.
- Fixed: events pushed by the hub were discarded unless the address it stamps them with matched exactly the one the integration had connected to. A hub answering on a different interface, or one configured by host name, therefore had its pushes dropped and its entities only caught up on the next poll. Every spelling that legitimately names the hub is now accepted.
- Uses habitron_client 2.3.0.

## v3.4.3b3
- Beta. A module is now addressed by its own address on the bus. It used to be that address plus 100, a leftover from a time when several routers were planned; every command had to undo it again. Nothing about your setup changes -- devices, entities and their history keep their ids -- but please report anything that stops reacting.
- Fixed: the router firmware update addressed the wrong target. Reading a firmware version and installing one disagreed about how to address the router and the modules, so one of the two was always wrong.
- Uses habitron_client 2.2.0.

## v3.4.3b2
- Beta. Internal restructuring, no change in behaviour that you should notice: the integration's own SmartHub class is gone and the update coordinator now owns the connection and the device model, matching the version being prepared for Home Assistant core. Please report anything that stopped working.
- The two hub percentage sensors are now labelled "Memory usage" and "Disk usage". They always reported *used* space, so the old "free" labels said the opposite of what the value means. Entity ids are unchanged, and a name you set yourself is kept.

## v3.4.3b1
- Beta. Links to the hub, the router and each module now work from outside the house as well. They were built with the local address and port of Home Assistant hard-coded, so opening a device page over a remote (Nabu Casa) URL -- or behind HTTPS, a reverse proxy or a changed port -- led nowhere. The link is now stored relative and resolved against whatever address you are using.
- Uses habitron_client 2.1.1.

## v3.4.2
- Fixed: the SC Touch app version showed as "0.0.0" even though the app had reported its version. The regular status reports a Smart Touch sends (battery, temperature) carry no version, and the placeholder written for them overwrote the version reported when the app connected -- which also made the app update entity claim an update was available.
- The log line for a connecting Smart Touch now names the app version it reports, so a missing version can be told apart from an overwritten one.

## v3.4.1
- A stored message reaches the display again. Picking one by name, or by the number in front of it in the messages list, now sends its text; the id command used before is acknowledged by the SmartHub but never carried out, so nothing appeared. Verified on the Smart Controllers.
- The displayed-message field now carries the same icon as the "Message" notify target.

## v3.4.1b1
- Beta. A stored message reaches the display again. Picking one by name, or by the number in front of it in the messages list, now sends its text; the id command used before is acknowledged by the SmartHub but never carried out, so nothing appeared.
- The displayed-message field now carries the same icon as the "Message" notify target.

## v3.4.0
- The messages stored in a module are visible again. Each module with stored messages gets a "Messages list" you can page through without sending anything, and the "Message" notify target is back -- it had been dropped when the free-text field arrived, and with it the only way to trigger a stored message. The list starts on its first entry, and remembers your choice across a restart.
- The displayed-message field now takes a stored message's name or the number shown in front of it in the list, as well as free text, and afterwards shows what was actually sent. Two new actions, "Send selected message" and "Clear sent message", work on the notify target.
- SMS messages accept the same input: a name, ignoring spacing, or the number from the list. Previously only an exactly matching name worked.
- Fixed: a module's messages were listed once for every language configured on it, so each entry appeared two or more times. On a GSM module the area name appeared in the list as an extra message that does not exist.
- Fixed: the old, unused "Messages" entity was not replaced by the new one but left standing beside it. Both are matched up on the next start and the leftover is removed.
- The diagnostics download lists each module's stored messages by number and name, so it is possible to check what a module actually offers.

## v3.4.0b3
- Beta. Fixed: a module's messages were listed once per language configured on it, so every entry appeared twice or more. Requires habitron_client 2.0.18.

## v3.4.0b2
- Beta. Fixed: the old, unused "Messages" entity was not replaced by the new one but left standing beside it. Both are matched up on the next start and the leftover is removed.
- The messages list now sits with the module's normal entities instead of under "Configuration", where it was easy to miss.
- The diagnostics download lists each module's stored messages by number and name, so it is possible to check what a module actually offers.

## v3.4.0b1
- Beta. The messages stored in a module are visible again. Each module with stored messages gets a "Messages list" you can page through without sending anything, and the "Message" notify target is back -- it had been dropped when the free-text field arrived, and with it the only way to trigger a stored message.
- The displayed-message field now takes a stored message's name or the number shown in front of it in the list, as well as free text, and afterwards shows what was actually sent. Two new actions, "Send selected message" and "Clear sent message", work on the notify target.
- SMS messages accept the same input: a name, ignoring spacing, or the number from the list. Previously only an exactly matching name worked.

## v3.3.1b2
- Beta. Fixed: the second climate controller of a module kept an unused entity from an older version. Its identifier contained a misspelling that was corrected long ago, and since the identifier was built from the name back then, the correction left the old entity behind. It is cleaned up on the next start.

## v3.3.1b1
- Beta. Fixed: SMS entities whose phone number is not purely numeric -- an international number with a "+", or a number stored under a name -- were not carried over by the 3.3.0 rename. The old entity stayed behind unused while a new one appeared next to it. They are matched up again on the next start, and the leftover is removed. If an entity from an older version is ever left behind again, the log now says so by name instead of passing over it quietly.

## v3.3.0
- Every entity's internal identifier moves to the scheme the upcoming Home Assistant core integration uses, so an installation can switch between the two without its entities being created a second time. Your entities keep their names, history, customisations and automations -- nothing has to be set up again.
- Fixed: the directory for the SC Touch app update is created automatically now. It previously had to be made by hand, and until then every check wrote "Firmware directory not found" into the log -- on installations that do not use that feature at all.

## v3.3.0b1
- Beta. Every entity's internal identifier moves to the scheme the upcoming Home Assistant core integration uses, so an installation can switch between the two without its entities being created a second time. Your entities, their names, history and automations are carried over unchanged -- nothing needs to be set up again. After the update the log shows once how many identifiers were rewritten; on the next start that number must be 0. Please report it if it is not.

## v3.2.7
- Fixed: with a SmartHub that does **not** run as an add-on of this Home Assistant, the access token sent to the hub was unusable, so the hub could not push any events. Whether the hub is an add-on is now taken from the hub's own report instead of from this machine, which got it wrong for every Home Assistant OS or supervised installation talking to a standalone hub.

## v3.2.6
- Home Assistant 2026.8 or newer is now required. The integration looked up its own hub device through a call that Home Assistant has deprecated, which wrote a warning into the log on every start; it now uses the replacement introduced in 2026.8. Nothing changes for your devices or entities.
- This version also carries the v3.2.5 fix listed below. v3.2.5 was prepared but never published as a release, so it reaches you here.
- Internal maintenance: the linter is pinned to the version Home Assistant core uses. Nothing changes for you.

## v3.2.5
- Fixed: if the hub cannot read the router's lists (areas, global flags, collective commands), Home Assistant now waits and retries instead of setting the system up without them. Previously an unreadable list was treated as an empty one, so the flag and collective-command entities silently disappeared until the next reload. Requires SmartHub 3.5.7.

## v3.2.4
- Fixed: if Home Assistant has more than one network address (for example LAN and WLAN, or a VPN), entering any of them when adding the hub is now recognised as "this machine". Previously only one address was recognised, so the hub could be stored under an address that stops working when it changes, or be added a second time. Existing entries are unaffected.
- Internal maintenance: adopted the current Home Assistant device API and moved a bus detail into the library. Nothing changes for you -- no entity is renamed, removed or re-created.

## v3.2.3
- The hub's own diagnostic values (CPU, memory, disk, log levels) are read more robustly: a value the hub reports in an unexpected form no longer interrupts the update cycle, so the other entities keep their values instead of all going unavailable for a moment.

## v3.2.2
- Fixed: a manually assigned area on a Habitron *device* is no longer overwritten on every reload/restart. The area from the router is now only suggested when a device is first created, so your own assignment sticks -- the same behaviour the entities already had since v3.1.9. If the router's area list is incomplete or missing, your devices are left alone instead of all being moved into a new "House" area.

## v3.2.1
- Internal preparation for the Home Assistant core version of this integration: both now derive the hub's internal id in exactly the same way, so a future switch keeps your devices, entities and their history. Nothing changes in this release — no entity is renamed, removed or re-created.

## v3.2.0
- The hub address is now stored under Home Assistant's standard `host` key instead of an integration-specific one, matching what the Home Assistant core version of this integration expects. Existing configurations are converted automatically — nothing to re-enter.
- Removed a leftover `update_interval` value from the stored configuration; the polling interval has been a fixed value for a long time and this entry was no longer read.

## v3.1.11
- Fixed: covers whose automatic switch-off is turned off at the router no longer get switched off anyway, 255 seconds after reaching the end position.

## v3.1.10
- Fixed: the colour LEDs of the Smart Controller Touch and Mini (ambient and the four corners) no longer come back almost black after being switched off. Turning one on without picking a colour now restores the colour and brightness it had before.

## v3.1.9
- Fixed: a manually set area on an analog input, dimmer, cover, output switch or button event is no longer reset on every reload/restart. The bus-provided area is now applied only when the entity is first created, so your own area choice sticks.

## v3.1.8
- Fixed: hub discovery no longer briefly freezes Home Assistant while it looks up the local IP address.
- Hubs without host diagnostics (anything other than a Raspberry-Pi-based SmartHub) no longer make a useless status request every 10 seconds.

## v3.1.7
- Fixed: Smart Controller, Mini and IO2 modules now expose their status sensor again (their status diagnostic had no internal name, so it was skipped). Other modules' status sensors now show the actual module status instead of an unrelated value.

## v3.1.6
- Fixed: the router current, voltage and timeout sensors now actually refresh when their value changes on an otherwise quiet bus. v3.1.5 read the fresh values but the entities did not yet show them.

## v3.1.5
- Fixed: the router's own sensors (currents, voltages, channel timeouts, system-OK) and the health repair could stay frozen while the bus was otherwise quiet — they now update on every poll.
- Fixed: the eKey finger-number sensor now updates immediately on a finger event instead of lagging until the next poll.

## v3.1.4
- Fixed: a hub added by host name (rather than by IP) failed to connect on setup — name resolution was broken. IP-based hubs were unaffected.
- Fixed: the SmartHub CPU, memory and disk sensors no longer briefly show 0 before the first reading; they stay "unknown" until real values arrive.
- Fixed: a hub that answers but reports no name no longer creates an entry with a blank title — it falls back to the host address.
- Fixed: short LAN host names such as `pi` or `hub` can now be entered; whether a host works is left to the connection test.
- Fixed: a hub already added by name is no longer offered as a duplicate when it is later discovered by IP.
- A briefly offline hub can now be retried from the discovery confirmation instead of aborting the whole flow.

## v3.1.3
- Module-fault repairs can now be ignored in every case; unreachable room controllers no longer offer a channel power cycle.

## v3.1.2
- Maintenance release — no functional or behavioral changes; repository history cleanup only.

## v3.1.1
- New: per-module health sensor and a repair with one-click recovery (module restart, or channel power cycle when the module is unreachable) for SmartHub operate-mode faults.
- Fixed: room-controller sensors (air quality, illuminance, humidity) keep their original entity IDs again — a 3.1.0 change had renamed them (e.g. prefixed the area).
- Fixed: setting a colour LED to a colour without a brightness now lights it at the matching level — an off LED stayed dark and dimmed colours could come out too dark.

## v3.1.0
- New: hub actions (restart, save, …) can target a specific SmartHub in multi-hub setups.
- ⚠ eKey finger-name sensor: state values changed (the displayed label stays localized).
- Fixed APK upload to the SC Touch.
- Fixed entity area assignment.
- Improved robustness and HACS compatibility.

## v3.0.2
- Fixed recurring update errors and garbled hub diagnostics.

## v3.0.1
- Fixed update errors caused by a garbled hub diagnostics response.

## v3.0.0
- Internal: device model and bus protocol moved into the `habitron_client` library; no visible change intended.
- Fixed Smart Controller Mini colour LEDs, recovery after a hub reboot, garbled router firmware version, duplicate discovery, and entities briefly going unavailable.

## v3.0.0b2
- Fixed Smart Controller Mini colour LED state.

## v3.0.0b1
- Internal: structural refactor (parsing moved into the library); no visible change. Beta.

## v2.10.3
- Fixed a spurious "invalid event type" warning on button/finger release.

## v2.10.2
- Transient bus timeouts no longer log an error traceback.

## v2.10.1
- Fixed air-quality warning, Smart Touch corner LED labels, and a spurious startup error.

## v2.10.0
- New: each display module gets a `text` entity to show free text on its display.
- ⚠ Breaking: the per-module notify entity is replaced by that `text` entity (GSM/SMS notify unchanged).

## v2.9.0
- New: `notify.<module>` sends free text to a module's display.

## v2.8.0
- Fixed ekey Identifier Value sensor and SSDP re-offering an already-added hub.
- Config flow shows field descriptions and translated abort messages.

## v2.7.0
- Migrated to the fully async `habitron_client` library; no visible change for typical users.
- Notify entities now accept only numeric stored-message ids (free text dropped).
- Fixed media-player log spam when no Music Assistant player is routing.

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
