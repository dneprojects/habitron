"""Assist satellite platform for Habitron integration."""

import asyncio
import logging

from habitron_client import SmartController

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.assist_satellite import (
    AssistSatelliteAnnouncement,
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteEntityFeature,
    AssistSatelliteWakeWord,
)
from homeassistant.components.assist_satellite.entity import AssistSatelliteState  # pylint: disable=home-assistant-component-root-import
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from ._helpers import hbtn_device_info
from .const import DOMAIN, SIGNAL_SATELLITE_LISTENING
from .coordinator import HabitronConfigEntry, HbtnCoordinator
from .ws_provider import HabitronWebRTCProvider
from .ws_provider.entity import HbtnPanelEntity

PARALLEL_UPDATES = 1

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Habitron assist satellite entities."""
    coordinator: HbtnCoordinator = entry.runtime_data
    hbtn_rt = coordinator.router

    if not coordinator.ws_provider:
        _LOGGER.error(
            "WebRTC provider not available on the coordinator for assist_satellite"
        )
        return

    provider: HabitronWebRTCProvider = coordinator.ws_provider
    new_devices = [
        HbtnAssistSat(hbt_module, provider)
        for hbt_module in hbtn_rt.modules
        if isinstance(hbt_module, SmartController)
        and hbt_module.mod_type == "Smart Controller Touch"
    ]

    if new_devices:
        async_add_entities(new_devices)
        _LOGGER.info("Added %d Habitron assist satellite(s)", len(new_devices))


class HbtnAssistSat(HbtnPanelEntity, AssistSatelliteEntity):
    """Representation of a Habitron client as an assist satellite."""

    _attr_has_entity_name = True
    _attr_translation_key = "voice"

    def __init__(
        self,
        module: SmartController,
        provider: HabitronWebRTCProvider,
    ) -> None:
        """Initialize the assist satellite."""
        self._module: SmartController = module
        self._provider = provider
        self._stream_name: str = module.stream_name
        self._attr_unique_id = f"{self._module.uid}_assist_satellite"
        self._attr_device_info = hbtn_device_info(self._module.uid)
        self._attr_supported_features = (
            AssistSatelliteEntityFeature.ANNOUNCE
            | AssistSatelliteEntityFeature.START_CONVERSATION
        )
        self._not_recognized = False
        self.recognition_disabled = False

    @property
    def stream_name(self) -> str:
        """Return the stream name used for websocket communication."""
        return self._stream_name

    async def async_added_to_hass(self) -> None:
        """Register with the provider."""
        await super().async_added_to_hass()
        self._provider.register_assist_satellite(self)

    async def async_will_remove_from_hass(self) -> None:
        """Leave the provider."""
        self._provider.unregister_assist_satellite(self)
        await super().async_will_remove_from_hass()

    @callback
    def _set_state(self, state: AssistSatelliteState) -> None:
        """Set the state and tell the listening sensor."""
        super()._set_state(state)
        async_dispatcher_send(
            self.hass,
            SIGNAL_SATELLITE_LISTENING.format(self._stream_name),
            state == AssistSatelliteState.LISTENING,
        )

    @callback
    def set_listening(self) -> None:
        """Set the state to listening."""
        _LOGGER.debug("HbtnAssistSat: set_listening called for %s", self._stream_name)
        self._set_state(AssistSatelliteState.LISTENING)

    @callback
    def set_processing(self) -> None:
        """Set the state to processing."""
        _LOGGER.debug("HbtnAssistSat: set_processing called for %s", self._stream_name)
        self._set_state(AssistSatelliteState.PROCESSING)

    @callback
    def set_responding(self) -> None:
        """Set the state to responding."""
        _LOGGER.debug("HbtnAssistSat: set_responding called for %s", self._stream_name)
        self._set_state(AssistSatelliteState.RESPONDING)

    @callback
    def set_idle(self) -> None:
        """Set the state to idle."""
        _LOGGER.debug("HbtnAssistSat: set_idle called for %s", self._stream_name)
        self._set_state(AssistSatelliteState.IDLE)

    async def async_start_conversation(
        self, start_announcement: AssistSatelliteAnnouncement
    ) -> None:
        """Handle start conversation action."""
        _LOGGER.debug(
            "Sending start streaming command to client: %s", self._stream_name
        )
        if start_announcement:
            await self.async_announce(start_announcement)
        await self._provider.async_send_json_message(
            self._stream_name,
            {
                "type": "habitron/voice_start_streaming",
                "payload": {"entity_id": self.entity_id},
            },
        )

    async def async_announce(self, announcement: AssistSatelliteAnnouncement) -> None:
        """Sends an announcement to the device.."""
        _LOGGER.debug("Sending media URL to Flutter client: %s", announcement.media_id)
        media_player = self._provider.media_players.get(self._stream_name)
        if media_player is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="panel_player_missing"
            )
        if announcement.preannounce_media_id:
            media_url = await media_player.process_media_id(
                announcement.preannounce_media_id
            )
            await self._provider.async_send_json_message(
                self._stream_name,
                {
                    "type": "habitron/voice_play_announcement",
                    "payload": {"url": media_url},
                },
            )
            await asyncio.sleep(0.2)

        media_url = await media_player.process_media_id(announcement.media_id)
        await self._provider.async_send_json_message(
            self._stream_name,
            {
                "type": "habitron/voice_play_announcement",
                "payload": {"url": media_url},
            },
        )

    # The following methods are required by the base class but can be minimal
    # if your device doesn't support on-device wake word or VAD configuration.
    @callback
    def async_get_configuration(self) -> AssistSatelliteConfiguration:
        """Return the current pipeline configuration for this satellite."""
        wake_word = AssistSatelliteWakeWord("ok_home", "OK, home", ["de"])
        return AssistSatelliteConfiguration([wake_word], ["OK, home"], 1)

    async def async_set_configuration(
        self, config: AssistSatelliteConfiguration
    ) -> None:
        """Set the pipeline configuration for this satellite."""

    async def respond_no_text_recognized(self) -> None:
        """Handle 'no text recognized' scenario."""
        _LOGGER.warning(
            "HbtnAssistSat: respond_no_text_recognized called for %s", self._stream_name
        )
        await self.async_internal_announce(
            message="Das habe ich nicht verstanden.", preannounce=False
        )
        self.set_idle()

    async def not_recognized_retry(self) -> None:
        """Handle 'not recognized' retry scenario."""
        _LOGGER.warning(
            "HbtnAssistSat: not_recognized_retry called for %s", self._stream_name
        )
        await self.async_internal_announce(message="Wie, bitte?", preannounce=False)
        await asyncio.sleep(1.5)
        await self._provider.async_send_json_message(
            self._stream_name,
            {
                "type": "habitron/voice_activate_request",
                "payload": {"entity_id": self.entity_id},
            },
        )

    def on_pipeline_event(self, event: PipelineEvent) -> None:
        """Handle custom actions based on pipeline events."""
        # Standard state changes done by _internal_on_pipeline_event of base class
        _LOGGER.debug("HbtnAssistSat: on_pipeline_event received: %s", event.type)

        if event.type == PipelineEventType.INTENT_START:
            self.set_processing()
        elif event.type == PipelineEventType.TTS_START:
            self.set_responding()
            self._not_recognized = False
        if event.type == PipelineEventType.RUN_END:
            _LOGGER.debug(
                "HbtnAssistSat: Pipeline run ended. Notifying client %s to finish",
                self._stream_name,
            )
        elif event.type == PipelineEventType.ERROR:
            _LOGGER.error("HbtnAssistSat: Pipeline error occurred: %s", event.data)
            if event.data and event.data.get("code") == "stt-no-text-recognized":
                if self._not_recognized:
                    self._not_recognized = not self._not_recognized
                    _LOGGER.info(
                        "No text recognized error, triggering TTS announcement"
                    )
                    self.hass.async_create_task(self.respond_no_text_recognized())
                else:
                    self._not_recognized = not self._not_recognized
                    _LOGGER.info(
                        "No text recognized error, triggering TTS announcement and retry"
                    )
                    self.hass.async_create_task(self.not_recognized_retry())
            else:
                self.set_idle()
                self._not_recognized = False
