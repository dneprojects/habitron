"""WebSocket command handlers for the Habitron WebRTC provider.

Exposes ``register_handlers(hass)`` which registers every ``habitron/*``
websocket command with Home Assistant, once. The commands are global, but
each hub has its own provider; every handler therefore resolves the provider
per request -- through the connection a client registered, or for
``register_stream`` through the hub that owns the module.
"""

import asyncio
import base64
import logging
from typing import TYPE_CHECKING, Any

import probatio
from webrtc_models import RTCIceCandidateInit

from homeassistant.components import websocket_api
from homeassistant.components.camera import WebRTCCandidate
from homeassistant.components.websocket_api import ActiveConnection
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send

from ..const import DOMAIN
from .provider import SIGNAL_CLIENT_CHANGED, SIGNAL_DEVICE_REPORT, loaded_providers
from .voice_pipeline import run_voice_pipeline
from .wake_word_samples import SAMPLE_ID_PATTERN, sample_folder, store_sample

if TYPE_CHECKING:
    from .provider import HabitronWebRTCProvider


_LOGGER = logging.getLogger(__name__)

_WAKE_WORD = probatio.Schema(
    {
        probatio.Required("id"): probatio.All(str, probatio.Length(min=1)),
        probatio.Required("name"): str,
        probatio.Optional("languages", default=list): [str],
    },
    extra=probatio.REMOVE_EXTRA,
)
# Panel apps from 1.5.2 report their wake words; all three come together.
WAKE_WORDS_FIELDS = {
    probatio.Inclusive("wake_words", "wake_words"): [_WAKE_WORD],
    probatio.Inclusive("active_wake_words", "wake_words"): [str],
    probatio.Optional("max_active_wake_words", default=1): probatio.All(
        int, probatio.Range(min=0)
    ),
}

# Bounds the buffered audio when the pipeline stalls.
AUDIO_QUEUE_SIZE = 256


def _snapshot_failed() -> HomeAssistantError:
    """Return the error for a snapshot the panel could not deliver."""
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key="webrtc_snapshot_failed"
    )


@callback
def register_handlers(hass: HomeAssistant) -> None:  # noqa: C901
    """Register every Habitron WebSocket command handler on ``hass``.

    The decorator chain ``@websocket_command(...) @async_response`` is what
    registers the command name against the inner function; the surrounding
    ``register_handlers`` call is what actually attaches the handlers to
    ``hass.data``.
    """
    _LOGGER.info("Registering all Habitron WebSocket command handlers")
    # Streams already warned about, so a retrying panel does not flood the log.
    unknown_streams: set[str] = set()

    def _client_or_send_error(
        connection: ActiveConnection, msg: dict[str, Any]
    ) -> tuple[HabitronWebRTCProvider, str] | None:
        """Return the provider and stream a connection registered, or reject it."""
        for provider in loaded_providers(hass):
            if stream_name := provider.stream_of(connection):
                if not provider.bindings.allows(stream_name, connection.user):
                    _LOGGER.info(
                        "Refused '%s' for panel %s: bound to another user",
                        msg.get("type", "unknown"),
                        stream_name,
                    )
                    _send_not_allowed(connection, msg["id"], stream_name)
                    return None
                return provider, stream_name

        _LOGGER.warning(
            "Received command '%s' from unknown client %s, forcing reconnect",
            msg.get("type", "unknown"),
            connection,
        )
        # Send error to Dart to trigger _forceDisconnect()
        connection.send_error(
            msg["id"], "unregistered", "Client not registered. Please reconnect"
        )
        return None

    def _send_not_allowed(
        connection: ActiveConnection, msg_id: int, panel: str
    ) -> None:
        """Refuse a user the panel is not bound to."""
        connection.send_error(
            msg_id,
            "panel_user_not_allowed",
            f"Panel {panel} is bound to another Home Assistant user",
            translation_key="panel_user_not_allowed",
            translation_domain=DOMAIN,
            translation_placeholders={"panel": panel},
        )

    @callback
    def _async_on_ws_disconnect(
        provider: HabitronWebRTCProvider,
        stream_name: str,
        connection: ActiveConnection,
    ) -> None:
        """Handle client disconnection and clean up resources."""
        # A reconnect may already have replaced this connection.
        if provider.active_ws_connections.get(stream_name) is not connection:
            return
        _LOGGER.info("Client for stream '%s' disconnected", stream_name)
        provider.async_set_connection(stream_name, None)

        # Cancel any ongoing voice pipeline for this client
        if pipeline_data := provider.voice_pipelines.pop(stream_name, None):
            if not pipeline_data["task"].done():
                pipeline_data["task"].cancel()

        # Clean up any related WebRTC futures and state
        sessions_to_delete = [
            s for s, sn in provider.session_to_stream_map.items() if sn == stream_name
        ]
        for session_id in sessions_to_delete:
            if fut := provider.webrtc_futures.pop(session_id, None):
                if not fut.done():
                    fut.set_exception(HomeAssistantError("Client disconnected"))
            provider.webrtc_send_message_callbacks.pop(session_id, None)
            provider.session_to_stream_map.pop(session_id, None)
            provider.pending_candidates.pop(session_id, None)

    # --- WebSocket Command Handlers ---
    @websocket_api.websocket_command(
        {
            probatio.Required("type"): "habitron/voice_pipeline_status",
            probatio.Required("disabled"): bool,
        }
    )
    @websocket_api.async_response
    async def handle_voice_pipeline_status(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle request from client to start the voice pipeline."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client

        # Ignore if pipeline already running for this client
        if stream_name in provider.voice_pipelines:
            _LOGGER.debug(
                "Ignoring voice_pipeline_status for %s (already running)",
                stream_name,
            )
            # Still send a result so the client isn't waiting indefinitely
            connection.send_result(msg["id"])
            return

        disabled = msg["disabled"]  # Get the disabled status
        _LOGGER.info(
            "Received voice_pipeline_status for %s: disabled=%s",
            stream_name,
            disabled,
        )
        sat_entity = provider.assist_satellites.get(stream_name)
        if sat_entity:
            sat_entity.recognition_disabled = disabled
            sat_entity.set_idle()  # Reset state to IDLE on status change
        else:
            _LOGGER.warning(
                "No assist_satellite found for stream '%s' to update recognition_disabled",
                stream_name,
            )
        connection.send_result(msg["id"])

    @websocket_api.websocket_command(
        {
            probatio.Required("type"): "habitron/voice_pipeline_start",
            probatio.Required(
                "payload"
            ): dict,  # audio format from the panel, unused (always 16 kHz mono)
        }
    )
    @websocket_api.async_response
    async def handle_voice_pipeline_start(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle request from client to start the voice pipeline."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client

        # A run that only waits for the panel's playback gives way.
        if (previous := provider.voice_pipelines.get(stream_name)) and previous.get(
            "awaiting_playback"
        ):
            previous["playback_event"].set()
            del provider.voice_pipelines[stream_name]
        # Ignore if pipeline already running for this client
        if stream_name in provider.voice_pipelines:
            _LOGGER.info(
                "Ignoring voice_pipeline_start for %s: a run is still in progress",
                stream_name,
            )
            # Still send a result so the client isn't waiting indefinitely
            connection.send_result(msg["id"])
            return

        # Prepare per-pipeline state and start the task atomically:
        # we want voice_pipelines[stream_name] to be visible to the
        # first ``handle_voice_audio_chunk`` call, even if it arrives
        # before the task body runs.
        context = connection.context(msg)
        audio_queue: asyncio.Queue[bytes | None] = asyncio.Queue(AUDIO_QUEUE_SIZE)
        playback_finished_event = asyncio.Event()
        task = provider.hass.async_create_background_task(
            run_voice_pipeline(
                provider,
                connection,
                stream_name,
                context,
                audio_queue,
                playback_finished_event,
            ),
            name=f"habitron_voice_pipeline_{stream_name}",
        )
        provider.voice_pipelines[stream_name] = {
            "queue": audio_queue,
            "task": task,
            "playback_event": playback_finished_event,
        }
        # Send result back to client immediately to confirm start request received
        connection.send_result(msg["id"])

    @websocket_api.websocket_command(
        {
            probatio.Required("type"): "habitron/voice_audio_chunk",
            probatio.Required("payload"): str,  # base64 encoded string
        }
    )
    @websocket_api.async_response
    async def handle_voice_audio_chunk(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle incoming audio chunks from the client."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client

        # Find the running pipeline and its audio queue
        if not (pipeline_data := provider.voice_pipelines.get(stream_name)):
            # _LOGGER.warning("Received audio chunk for inactive pipeline: %s", stream_name)
            return  # Ignore chunks if pipeline isn't running

        # Put the decoded audio data into the queue
        if queue := pipeline_data.get("queue"):
            try:
                queue.put_nowait(base64.b64decode(msg["payload"]))
            except TypeError, ValueError:
                _LOGGER.error("Failed to decode base64 audio chunk for %s", stream_name)
            except asyncio.QueueFull:
                if not pipeline_data.get("dropping"):
                    pipeline_data["dropping"] = True
                    _LOGGER.warning(
                        "Audio queue full for %s, dropping chunks", stream_name
                    )
        # No result message is sent back for chunks to minimize overhead

    @websocket_api.websocket_command(
        {probatio.Required("type"): "habitron/voice_pipeline_abort"}
    )
    @websocket_api.async_response
    async def handle_voice_pipeline_abort(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle explicit abort from client on timeout."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client

        _LOGGER.info("Client forced voice pipeline abort for %s", stream_name)
        # Cancel task if running
        if pipeline_data := provider.voice_pipelines.pop(stream_name, None):
            if not pipeline_data["task"].done():
                pipeline_data["task"].cancel()

        # Reset satellite state to IDLE
        if satellite := provider.assist_satellites.get(stream_name):
            satellite.set_idle()

        connection.send_result(msg["id"])

    @websocket_api.websocket_command(
        {probatio.Required("type"): "habitron/voice_pipeline_end"}
    )
    @websocket_api.async_response
    async def handle_voice_pipeline_end(
        _: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle signal from client that audio streaming is finished."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client

        if not (pipeline_data := provider.voice_pipelines.get(stream_name)):
            _LOGGER.debug(
                "Ignoring voice_pipeline_end for inactive pipeline: %s",
                stream_name,
            )
            connection.send_result(msg["id"])  # Still acknowledge
            return

        # Put None into the queue to signal the end of the audio stream
        if queue := pipeline_data.get("queue"):
            _LOGGER.debug(
                "Received end signal, putting None in audio queue for %s",
                stream_name,
            )
            # A full queue would block here: the run no longer reads its audio.
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(None)
        connection.send_result(msg["id"])  # Acknowledge command

    @websocket_api.websocket_command(
        {probatio.Required("type"): "habitron/tts_playback_finished"}
    )
    @websocket_api.async_response
    async def handle_tts_playback_finished(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle signal from client that TTS playback has finished."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client

        # Find the running pipeline and trigger its wait event
        if pipeline_data := provider.voice_pipelines.get(stream_name):
            if event := pipeline_data.get("playback_event"):
                _LOGGER.debug(
                    "Setting playback_finished_event for stream %s", stream_name
                )
                event.set()

        if satellite := provider.assist_satellites.get(stream_name):
            satellite.playback_finished(connection)

        connection.send_result(msg["id"])  # Acknowledge command

    @websocket_api.websocket_command(
        probatio.All(
            # Extra keys allowed, so newer panel apps can still register.
            probatio.Schema(
                {
                    probatio.Required("type"): "habitron/register_stream",
                    probatio.Required("stream_name"): str,
                    probatio.Required("version"): str,
                    **WAKE_WORDS_FIELDS,
                },
                extra=probatio.ALLOW_EXTRA,
            )
        )
    )
    @websocket_api.async_response
    async def handle_register_stream(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle client registering its stream name."""
        stream_name = msg["stream_name"]
        client_version = msg.get("version") or "unknown"
        providers = loaded_providers(hass)
        # Only the hub that owns the module serves the panel. Until it has
        # loaded, the panel is refused and retries on its own.
        owner = next(
            (
                (provider, module)
                for provider in providers
                if (module := provider.module_by_stream(stream_name))
            ),
            None,
        )
        if owner is None:
            # Normal while hubs are still loading, e.g. right after a restart.
            loading = any(
                entry.state is not ConfigEntryState.LOADED
                for entry in hass.config_entries.async_entries(
                    DOMAIN, include_ignore=False, include_disabled=False
                )
            )
            if not loading and stream_name not in unknown_streams:
                unknown_streams.add(stream_name)
                _LOGGER.warning(
                    "Panel '%s' matches no SC Touch module %s; check the module "
                    "name and address set in the panel app",
                    stream_name,
                    sorted(name for p in providers for name in p.panel_streams()),
                )
            connection.send_error(
                msg["id"], "not_ready", f"No loaded Habitron hub has '{stream_name}'"
            )
            return
        unknown_streams.discard(stream_name)
        provider, module = owner
        panel = module.name
        if not provider.bindings.allows(stream_name, connection.user):
            _LOGGER.warning(
                "Panel '%s' refused for user %s, it is bound to another user",
                stream_name,
                connection.user.name,
            )
            await provider.bindings.async_report_refused(
                stream_name, panel, connection.user
            )
            _send_not_allowed(connection, msg["id"], panel)
            return
        await provider.bindings.async_bind(stream_name, connection.user.id)
        # A client that re-registers under another hub must not linger in
        # the one it came from.
        for other in providers:
            if (
                other is not provider
                and other.active_ws_connections.get(stream_name) is connection
            ):
                other.async_set_connection(stream_name, None)
        if client_version != "unknown":
            # Only a version the client actually names is worth keeping: a
            # re-registration that omits it must not wipe what an earlier one
            # reported.
            module.client_version = client_version
        if existing_conn := provider.active_ws_connections.get(stream_name):
            if existing_conn != connection:
                _LOGGER.warning(
                    "Stream '%s' re-registered by new client, disconnecting old one",
                    stream_name,
                )
        provider.async_set_connection(stream_name, connection)
        if "wake_words" in msg:
            provider.async_set_wake_words(stream_name, msg)
        # Register disconnect handler
        connection.subscriptions[msg["id"]] = lambda: _async_on_ws_disconnect(
            provider, stream_name, connection
        )
        connection.send_result(msg["id"])  # Acknowledge registration
        _LOGGER.info(
            "Client registered stream '%s', app version %s",
            stream_name,
            client_version,
        )

    @websocket_api.websocket_command(
        {
            probatio.Required("type"): "habitron/webrtc_answer",
            probatio.Required("session_id"): str,
            probatio.Required("sdp"): probatio.Any(str, None),
            probatio.Required("stream_name"): probatio.Any(str, None),
        }
    )
    @websocket_api.async_response
    async def handle_webrtc_answer(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle the WebRTC answer SDP from the client."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, _ = client

        session_id = msg["session_id"]
        # Find the corresponding future and set the result
        if (fut := provider.webrtc_futures.get(session_id)) and not fut.done():
            _LOGGER.debug("Received WebRTC answer for session %s", session_id)
            if (sdp := msg["sdp"]) is None:
                # The panel could not answer: fail now instead of at the timeout.
                fut.set_exception(HomeAssistantError("Panel sent no answer"))
            else:
                fut.set_result(sdp)
        else:
            _LOGGER.warning(
                "Received WebRTC answer for unknown or completed session %s",
                session_id,
            )
        connection.send_result(msg["id"])  # Acknowledge

    @websocket_api.websocket_command(
        {
            probatio.Required("type"): "habitron/webrtc_candidate",
            probatio.Required("session_id"): str,
            probatio.Optional("candidate", default=None): probatio.Any(str, None),
            probatio.Optional("sdp_mid", default=None): probatio.Any(str, None),
            probatio.Optional("sdp_m_line_index", default=None): probatio.Any(
                int, None
            ),
        }
    )
    @websocket_api.async_response
    async def handle_webrtc_candidate(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle an ICE candidate received from the client."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, _ = client

        session_id = msg["session_id"]
        send_message = provider.webrtc_send_message_callbacks.get(session_id)
        candidate_init = RTCIceCandidateInit(
            candidate=msg["candidate"],
            sdp_mid=msg["sdp_mid"],
            sdp_m_line_index=msg["sdp_m_line_index"],
        )
        candidate = WebRTCCandidate(candidate=candidate_init)

        # If the HA-side send_message callback is ready, send immediately
        if send_message:
            _LOGGER.debug(
                "Forwarding WebRTC candidate for session %s to HA", session_id
            )
            send_message(candidate)
        # Otherwise, store it temporarily until the answer is processed
        elif session_id in provider.session_to_stream_map:
            _LOGGER.debug("Queueing WebRTC candidate for session %s", session_id)
            provider.pending_candidates.setdefault(session_id, []).append(candidate)
        connection.send_result(msg["id"])  # Acknowledge

    @websocket_api.websocket_command(
        {
            probatio.Required("type"): "habitron/snapshot_result",
            probatio.Required("request_id"): str,
            probatio.Optional("data"): str,  # Base64 encoded image data
            probatio.Optional("error"): str,  # Error message if snapshot failed
        }
    )
    @websocket_api.async_response
    async def handle_snapshot_result(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle the snapshot result (image data or error) from the client."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, _ = client

        request_id = msg["request_id"]
        # Find the corresponding future
        if (data := provider.snapshot_futures.get(request_id)) and not data[
            "future"
        ].done():
            if error_msg := msg.get("error"):
                # Set exception if client reported an error
                _LOGGER.error(
                    "Snapshot request %s failed on client: %s",
                    request_id,
                    error_msg,
                )
                data["future"].set_exception(_snapshot_failed())
            elif "data" in msg:
                # Decode base64 data and set result
                try:
                    snapshot_data = base64.b64decode(msg["data"])
                    _LOGGER.debug(
                        "Received snapshot data for request %s (%d bytes)",
                        request_id,
                        len(snapshot_data),
                    )
                    data["future"].set_result(snapshot_data)
                except (TypeError, ValueError) as e:
                    _LOGGER.error(
                        "Failed to decode snapshot data for request %s: %s",
                        request_id,
                        e,
                    )
                    data["future"].set_exception(_snapshot_failed())
            else:
                # No data and no error - treat as failure
                _LOGGER.error(
                    "Snapshot result for request %s missing data and error",
                    request_id,
                )
                data["future"].set_exception(_snapshot_failed())
        else:
            _LOGGER.warning(
                "Received snapshot result for unknown or completed request %s",
                request_id,
            )
        connection.send_result(msg["id"])  # Acknowledge

    @websocket_api.websocket_command(
        {
            probatio.Required("type"): "habitron/call_announcement",
            probatio.Required("message"): str,  # message to announce
        }
    )
    @websocket_api.async_response
    async def handle_call_announcement(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Announce message from client."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client

        # Extract the message text from the payload
        message_text = msg.get("message")
        if not message_text:
            # Handle missing message text
            _LOGGER.warning(
                "Received call_announcement from %s with no message", stream_name
            )
            connection.send_result(
                msg["id"], {"success": False, "error": "No message provided"}
            )
            return

        # Find the corresponding satellite entity for this stream
        satellite = provider.assist_satellites.get(stream_name)
        if not satellite:
            # Handle missing satellite entity
            _LOGGER.warning(
                "Received call_announcement for stream '%s', but no satellite entity is registered",
                stream_name,
            )
            connection.send_result(
                msg["id"], {"success": False, "error": "Satellite not registered"}
            )
            return

        # Call the satellite's internal announce method to trigger TTS
        try:
            _LOGGER.debug(
                "Triggering internal announcement for %s: '%s'",
                stream_name,
                message_text,
            )
            # This helper method generates the TTS audio and then calls
            # satellite.async_announce() to send the media URL to the client.
            await satellite.async_internal_announce(
                message=message_text, preannounce=True
            )
            # Send success result to the client
            connection.send_result(msg["id"])
        except HomeAssistantError:
            _LOGGER.exception("Error processing call_announcement for %s", stream_name)
            connection.send_result(
                msg["id"], {"success": False, "error": "announcement_failed"}
            )

    @websocket_api.websocket_command(
        {
            probatio.Required("type"): "habitron/update_media_state",
            probatio.Required("state"): str,  # e.g., "playing", "paused", "idle"
            probatio.Optional("attributes"): dict,  # e.g., {"volume_level": 0.5}
        }
    )
    @websocket_api.async_response
    async def handle_update_media_state(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle media player state updates pushed from the client."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client

        # Find the corresponding media player entity and update its state
        if player := provider.media_players.get(stream_name):
            _LOGGER.debug(
                "Updating state for %s from client: %s", player.name, msg["state"]
            )
            player.update_from_client(msg["state"], msg.get("attributes", {}))
            connection.send_result(msg["id"])  # Acknowledge update
        else:
            _LOGGER.warning(
                "Received media state update for unregistered player: %s",
                stream_name,
            )
            connection.send_result(
                msg["id"], {"success": False, "error": "Player not registered"}
            )

    @websocket_api.websocket_command(
        {probatio.Required("type"): "habitron/media_next_track"}
    )
    @websocket_api.async_response
    async def handle_media_next_track(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle skip to next track command triggered from the client UI."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client

        success = False
        if player := provider.media_players.get(stream_name):
            _LOGGER.debug("Forwarding next_track command to player %s", player.name)
            try:
                await player.async_media_next_track()
                success = True
            except Exception:
                _LOGGER.exception(
                    "Error calling async_media_next_track for %s", player.name
                )

        connection.send_result(msg["id"], {"success": success})

    @websocket_api.websocket_command(
        {probatio.Required("type"): "habitron/media_previous_track"}
    )
    @websocket_api.async_response
    async def handle_media_previous_track(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle skip to previous track command triggered from the client UI."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client

        success = False
        if player := provider.media_players.get(stream_name):
            _LOGGER.debug("Forwarding previous_track command to player %s", player.name)
            try:
                await player.async_media_previous_track()
                success = True
            except Exception:
                _LOGGER.exception(
                    "Error calling async_media_previous_track for %s", player.name
                )

        connection.send_result(msg["id"], {"success": success})

    @websocket_api.websocket_command(
        {
            probatio.Required("type"): "habitron/report_state",
            probatio.Required("payload"): dict,
        }
    )
    @websocket_api.async_response
    async def handle_report_state(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Handle device state reports (battery, temp, etc.) from client."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client

        payload = msg["payload"]
        _LOGGER.debug("Received device state report for %s: %s", stream_name, payload)

        module = provider.module_by_stream(stream_name)
        if module and (fw_version := payload.get("version")):
            # Only the reports that carry a version update it. The regular
            # battery/temperature reports do not, and defaulting here used to
            # overwrite the version the client gave at registration -- which is
            # what left the app update entity sitting on "0.0.0".
            module.client_version = fw_version
            async_dispatcher_send(hass, SIGNAL_CLIENT_CHANGED.format(stream_name))

        # A dispatcher signal, not a bus event: the recorder stores every bus event.
        async_dispatcher_send(hass, SIGNAL_DEVICE_REPORT.format(stream_name), payload)

        connection.send_result(msg["id"])

    @websocket_api.websocket_command(
        probatio.All(
            probatio.Schema(
                {
                    probatio.Required("type"): "habitron/wake_words",
                    **WAKE_WORDS_FIELDS,
                },
                extra=probatio.ALLOW_EXTRA,
            )
        )
    )
    @websocket_api.async_response
    async def handle_wake_words(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Store the wake words the panel reports."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        provider, stream_name = client
        if "wake_words" in msg:
            provider.async_set_wake_words(stream_name, msg)
        connection.send_result(msg["id"])

    @websocket_api.websocket_command(
        probatio.All(
            probatio.Schema(
                {
                    probatio.Required("type"): "habitron/wake_word_sample",
                    probatio.Required("sample_id"): probatio.Match(SAMPLE_ID_PATTERN),
                    probatio.Required("meta"): dict,
                    probatio.Required("audio"): str,
                },
                extra=probatio.ALLOW_EXTRA,
            )
        )
    )
    @websocket_api.async_response
    async def handle_wake_word_sample(
        hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
    ) -> None:
        """Keep a wake word clip the panel's user chose to share."""
        if not (client := _client_or_send_error(connection, msg)):
            return
        _provider, stream_name = client
        try:
            audio = base64.b64decode(msg["audio"], validate=True)
        except ValueError:
            connection.send_error(
                msg["id"], websocket_api.ERR_INVALID_FORMAT, "audio is not base64"
            )
            return
        try:
            await hass.async_add_executor_job(
                store_sample,
                sample_folder(hass, stream_name),
                msg["sample_id"],
                msg["meta"],
                audio,
            )
        except OSError as err:
            _LOGGER.warning(
                "Could not store wake word clip of %s: %s", stream_name, err
            )
            connection.send_error(msg["id"], "storage_failed", str(err))
            return
        connection.send_result(msg["id"])

    # --- REGISTRATION OF ALL HANDLERS ---
    websocket_api.async_register_command(hass, handle_register_stream)
    websocket_api.async_register_command(hass, handle_webrtc_answer)
    websocket_api.async_register_command(hass, handle_webrtc_candidate)
    websocket_api.async_register_command(hass, handle_call_announcement)
    websocket_api.async_register_command(hass, handle_snapshot_result)
    websocket_api.async_register_command(hass, handle_update_media_state)
    websocket_api.async_register_command(hass, handle_voice_pipeline_status)
    websocket_api.async_register_command(hass, handle_voice_pipeline_start)
    websocket_api.async_register_command(hass, handle_voice_audio_chunk)
    websocket_api.async_register_command(hass, handle_voice_pipeline_abort)
    websocket_api.async_register_command(hass, handle_voice_pipeline_end)
    websocket_api.async_register_command(hass, handle_media_next_track)
    websocket_api.async_register_command(hass, handle_media_previous_track)
    websocket_api.async_register_command(hass, handle_tts_playback_finished)
    websocket_api.async_register_command(hass, handle_wake_word_sample)
    websocket_api.async_register_command(hass, handle_report_state)
    websocket_api.async_register_command(hass, handle_wake_words)
