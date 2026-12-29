"""Habitron WebRTC / WebSocket provider.

This module holds the provider class itself: lifecycle, the message-passing
API (send/broadcast/system command), the WebRTC negotiation and the
snapshot request flow. The voice pipeline lives in ``voice_pipeline`` and
the WebSocket command handlers in ``handlers``; both are wired in via
``async_register_websocket_handlers`` below to keep this module readable.
"""

import asyncio
from dataclasses import dataclass
import logging
import re
from typing import TYPE_CHECKING, Any
import uuid

from habitron_client import Router, SmartController
from webrtc_models import RTCIceCandidateInit

from homeassistant.components.assist_satellite import (
    AssistSatelliteConfiguration,
    AssistSatelliteWakeWord,
)
from homeassistant.components.camera import (
    Camera,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.components.websocket_api import ActiveConnection
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import slugify
from homeassistant.util.hass_dict import HassKey

from ..const import DOMAIN
from .binding import PanelBindings

if TYPE_CHECKING:
    from ..assist_satellite import HbtnAssistSat
    from ..media_player import HbtnMediaPlayer


_LOGGER = logging.getLogger(__name__)

# Every loaded hub has its own provider, but the websocket commands exist once
# per Home Assistant. The handlers therefore look the provider up per request
# in this list instead of holding on to whichever one registered them.
DATA_PROVIDERS: HassKey[list[HabitronWebRTCProvider]] = HassKey(
    f"{DOMAIN}_ws_providers"
)
DATA_HANDLERS_REGISTERED: HassKey[bool] = HassKey(f"{DOMAIN}_ws_handlers")
SIGNAL_CLIENT_CHANGED = f"{DOMAIN}_client_changed_{{}}"
SIGNAL_WAKE_WORDS = f"{DOMAIN}_wake_words_{{}}"
SIGNAL_DEVICE_REPORT = f"{DOMAIN}_device_report_{{}}"


@dataclass(frozen=True)
class WakeWordNets:
    """What a panel app says about the nets behind its wake words."""

    # Net the app ships with; None from older apps.
    base_id: str | None
    # Takes nets trained at home.
    custom: bool


def loaded_providers(hass: HomeAssistant) -> list[HabitronWebRTCProvider]:
    """Return the providers of all currently loaded hubs."""
    return hass.data.get(DATA_PROVIDERS, [])


def _no_client(stream_name: str) -> HomeAssistantError:
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key="webrtc_no_active_client",
        translation_placeholders={"stream_name": stream_name},
    )


def _filter_ipv6_candidates(sdp: str) -> str:
    """Remove IPv6 candidates from an SDP offer."""
    return re.sub(r"a=candidate:.* IP6 .*\r\n", "", sdp)


class HabitronWebRTCProvider:
    """WebRTC and Voice provider that forwards commands to connected Flutter clients."""

    def __init__(
        self,
        hass: HomeAssistant,
        hbtn_rt: Router,
        entry_id: str | None = None,
        *,
        is_addon: bool = False,
    ) -> None:
        """Initialize the provider."""
        self.hass = hass
        self.rtr = hbtn_rt
        self.is_addon = is_addon
        self.bindings = PanelBindings(hass, entry_id)

        # State is managed within the class instance.
        self.active_ws_connections: dict[str, ActiveConnection] = {}
        self.webrtc_futures: dict[str, asyncio.Future[Any]] = {}
        self.webrtc_send_message_callbacks: dict[str, WebRTCSendMessage] = {}
        self.session_to_stream_map: dict[str, str] = {}
        self.pending_candidates: dict[str, list[WebRTCCandidate]] = {}
        self.snapshot_futures: dict[str, dict[str, Any]] = {}
        self.media_players: dict[str, HbtnMediaPlayer] = {}
        self.assist_satellites: dict[str, HbtnAssistSat] = {}
        self.voice_pipelines: dict[str, dict[str, Any]] = {}
        self.wake_words: dict[str, AssistSatelliteConfiguration] = {}
        self.wake_word_nets: dict[str, WakeWordNets] = {}
        hass.data.setdefault(DATA_PROVIDERS, []).append(self)

    async def async_load_bindings(self) -> None:
        """Load the panel user bindings of this hub's panels."""
        await self.bindings.async_load(
            {
                f"{slugify(module.name)}_{module.addr}"
                for module in self.rtr.modules
                if isinstance(module, SmartController) and module.is_touch
            }
        )

    def panel_streams(self) -> dict[str, SmartController]:
        """Return this hub's Smart Controller Touch modules by stream name."""
        return {
            f"{slugify(module.name)}_{module.addr}": module
            for module in self.rtr.modules
            if isinstance(module, SmartController) and module.is_touch
        }

    def module_by_stream(self, stream_name: str) -> SmartController | None:
        """Return the Smart Controller Touch module for a WebRTC stream name."""
        return self.panel_streams().get(stream_name)

    @callback
    def async_close(self) -> None:
        """Detach the provider and release per-entry state."""
        if self in (providers := loaded_providers(self.hass)):
            providers.remove(self)

        for pipeline in self.voice_pipelines.values():
            task = pipeline.get("task")
            if task is not None and not task.done():
                task.cancel()

        self.async_fail_requests()
        self.voice_pipelines.clear()
        self.webrtc_futures.clear()
        self.webrtc_send_message_callbacks.clear()
        self.session_to_stream_map.clear()
        self.pending_candidates.clear()
        self.snapshot_futures.clear()
        self.active_ws_connections.clear()
        self.media_players.clear()
        self.assist_satellites.clear()

    @callback
    def async_set_wake_words(self, stream_name: str, msg: dict[str, Any]) -> None:
        """Store the wake words a panel reported and tell its entities."""
        self.wake_words[stream_name] = AssistSatelliteConfiguration(
            available_wake_words=[
                AssistSatelliteWakeWord(
                    id=word["id"],
                    wake_word=word["name"],
                    trained_languages=word["languages"],
                )
                for word in msg["wake_words"]
            ],
            active_wake_words=msg["active_wake_words"],
            max_active_wake_words=msg["max_active_wake_words"],
        )
        base_id = msg.get("wake_word_base_id")
        self.wake_word_nets[stream_name] = WakeWordNets(
            base_id if isinstance(base_id, str) else None,
            msg.get("wake_word_custom_models") == 1,
        )
        async_dispatcher_send(self.hass, SIGNAL_WAKE_WORDS.format(stream_name))

    def active_wake_word(self, stream_name: str) -> str | None:
        """Return the wake word a panel reacts to, if it reported one."""
        config = self.wake_words.get(stream_name)
        return next(iter(config.active_wake_words), None) if config else None

    def net_panels(self) -> dict[str, str]:
        """Return the connected panels that take nets, with their wake word."""
        return {
            stream_name: wake_word
            for stream_name, nets in self.wake_word_nets.items()
            if nets.custom
            and stream_name in self.active_ws_connections
            and (wake_word := self.active_wake_word(stream_name))
        }

    @callback
    def async_set_connection(
        self, stream_name: str, connection: ActiveConnection | None
    ) -> None:
        """Store or drop a panel's connection and tell its entities."""
        if connection is None:
            self.active_ws_connections.pop(stream_name, None)
        else:
            self.active_ws_connections[stream_name] = connection
        async_dispatcher_send(self.hass, SIGNAL_CLIENT_CHANGED.format(stream_name))

    @callback
    def register_media_player(self, player: HbtnMediaPlayer) -> None:
        """Allow media player entities to register themselves with the provider."""
        self.media_players[player.stream_name] = player
        _LOGGER.debug("Media player registered for stream: %s", player.stream_name)

    @callback
    def unregister_media_player(self, player: HbtnMediaPlayer) -> None:
        """Forget a removed media player entity."""
        if self.media_players.get(player.stream_name) is player:
            del self.media_players[player.stream_name]

    @callback
    def unregister_assist_satellite(self, satellite: HbtnAssistSat) -> None:
        """Forget a removed assist satellite entity."""
        if self.assist_satellites.get(satellite.stream_name) is satellite:
            del self.assist_satellites[satellite.stream_name]

    @callback
    def register_assist_satellite(self, satellite: HbtnAssistSat) -> None:
        """Allow assist satellite entities to register themselves with the provider."""
        self.assist_satellites[satellite.stream_name] = satellite
        _LOGGER.debug(
            "Assist satellite registered for stream: %s", satellite.stream_name
        )

    async def async_send_json_message(
        self, stream_name: str, msg: dict[str, Any]
    ) -> None:
        """Send a structured JSON message to a specific connected client."""
        if not (ws_connection := self.active_ws_connections.get(stream_name)):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="webrtc_no_active_client",
                translation_placeholders={"stream_name": stream_name},
            )
        ws_connection.send_message(msg)

    async def async_broadcast_message(self, msg: dict[str, Any]) -> None:
        """Broadcast a structured JSON message to all connected clients."""
        # Snapshot the dict before iterating: ``send_message`` may
        # synchronously trigger a disconnect callback that mutates
        # ``active_ws_connections``.
        for stream_name, ws_connection in list(self.active_ws_connections.items()):
            _LOGGER.debug(
                "Broadcasting message to stream '%s': %s",
                stream_name,
                msg.get("type"),
            )
            ws_connection.send_message(msg)

    async def async_send_system_command(
        self, stream_id: str, command: str, new_ip: str | None = None
    ) -> bool:
        """Send a system command like 'restart'; False if the panel is not connected."""
        ws_connection = self.active_ws_connections.get(stream_id)
        if not ws_connection:
            return False

        payload = {"type": "habitron/system_command", "command": command}
        if new_ip is not None:
            payload["new_ip"] = new_ip
        ws_connection.send_message(payload)

        _LOGGER.debug("Sent %s command to client %s", command, stream_id)
        return True

    async def async_handle_async_webrtc_offer(
        self,
        camera: Camera,
        offer_sdp: str,
        session_id: str,
        send_message: WebRTCSendMessage,
    ) -> None:
        """Handle an incoming WebRTC offer from Home Assistant."""
        _LOGGER.debug("Received WebRTC offer for session: %s", session_id)
        stream_source = await camera.stream_source()
        if not stream_source:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="webrtc_stream_source_unavailable",
            )

        stream_name = stream_source.replace("habitron://", "")
        if not self.active_ws_connections.get(stream_name):
            _LOGGER.error("No client connected for stream '%s'", stream_name)
            send_message(
                WebRTCError(code="no_client", message="No panel client connected")
            )
            return

        self.session_to_stream_map[session_id] = stream_name
        self.webrtc_send_message_callbacks[session_id] = send_message
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.webrtc_futures[session_id] = fut
        try:
            await self.async_send_json_message(
                stream_name,
                {
                    "type": "habitron/webrtc_offer",
                    "value": _filter_ipv6_candidates(offer_sdp),
                    "session_id": session_id,
                },
            )
            answer_sdp = await asyncio.wait_for(fut, timeout=10)
        except TimeoutError:
            _LOGGER.error("WebRTC answer timed out for session %s", session_id)
            send_message(WebRTCError(code="timeout", message="WebRTC answer timed out"))
            self.async_close_session(session_id)
            return
        except HomeAssistantError as err:
            _LOGGER.error("WebRTC negotiation failed: %s", err)
            send_message(WebRTCError(code="negotiation_failed", message=str(err)))
            self.async_close_session(session_id)
            return
        finally:
            self.webrtc_futures.pop(session_id, None)
        send_message(WebRTCAnswer(answer=answer_sdp))
        # Candidates that arrived before the answer.
        for candidate_obj in self.pending_candidates.pop(session_id, []):
            send_message(candidate_obj)

    @callback
    def async_close_session(self, session_id: str) -> None:
        """Forget a closed WebRTC session."""
        if (fut := self.webrtc_futures.pop(session_id, None)) and not fut.done():
            fut.cancel()
        self.session_to_stream_map.pop(session_id, None)
        self.webrtc_send_message_callbacks.pop(session_id, None)
        self.pending_candidates.pop(session_id, None)

    @callback
    def async_fail_requests(self, stream_name: str | None = None) -> None:
        """Fail open stream and snapshot requests of a panel, or of all, at once."""
        for session_id, stream in list(self.session_to_stream_map.items()):
            if stream_name in (None, stream):
                if (fut := self.webrtc_futures.get(session_id)) and not fut.done():
                    fut.set_exception(_no_client(stream))
                self.async_close_session(session_id)
        for request in self.snapshot_futures.values():
            fut, stream = request["future"], request["stream"]
            if stream_name in (None, stream) and not fut.done():
                fut.set_exception(_no_client(stream))

    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        """Handle an incoming ICE candidate from Home Assistant."""
        stream_name = self.session_to_stream_map.get(session_id)
        if not stream_name or stream_name not in self.active_ws_connections:
            _LOGGER.debug("Ignoring candidate for unknown session: %s", session_id)
            return

        # Forward the candidate to the Flutter client
        await self.async_send_json_message(
            stream_name,
            {
                "type": "habitron/webrtc_candidate",
                "candidate": candidate.candidate,
                "sdp_mid": candidate.sdp_mid,
                "sdp_m_line_index": candidate.sdp_m_line_index,
            },
        )

    async def async_take_snapshot(self, stream_name: str) -> bytes:
        """Request a snapshot from the connected client."""
        if not self.active_ws_connections.get(stream_name):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="webrtc_no_active_client",
                translation_placeholders={"stream_name": stream_name},
            )

        request_id = uuid.uuid4().hex
        fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self.snapshot_futures[request_id] = {"future": fut, "stream": stream_name}
        try:
            await self.async_send_json_message(
                stream_name,
                {"type": "habitron/snapshot_request", "request_id": request_id},
            )
            return await asyncio.wait_for(fut, timeout=5)
        except TimeoutError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="webrtc_snapshot_timeout",
            ) from err
        finally:
            self.snapshot_futures.pop(request_id, None)  # Clean up future

    @callback
    def async_register_websocket_handlers(self) -> None:
        """Register all custom websocket command handlers, once per hass.

        Delegates to the ``handlers`` module so this file stays focused on
        the provider itself and the WebRTC / snapshot flows. The handlers
        serve every loaded provider, so a second hub or a setup retry must
        not register them again.
        """
        if DATA_HANDLERS_REGISTERED in self.hass.data:
            return
        self.hass.data[DATA_HANDLERS_REGISTERED] = True
        # Imported here to break the otherwise-cyclic chain between
        # ``provider`` and ``handlers``: the handlers module needs the
        # provider for type hints and the voice pipeline imports come
        # back here for the helper protocol.
        from .handlers import register_handlers  # noqa: PLC0415

        register_handlers(self.hass)

    def stream_of(self, connection: ActiveConnection) -> str | None:
        """Return the stream name a connection registered here, if any."""
        return next(
            (n for n, c in self.active_ws_connections.items() if c == connection),
            None,
        )
