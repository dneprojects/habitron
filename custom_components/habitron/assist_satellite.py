"""Assist satellite platform for Habitron integration."""

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
import logging
import re
from typing import TYPE_CHECKING

from habitron_client import SmartController

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.assist_satellite import (
    AssistSatelliteAnnouncement,
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteEntityFeature,
)
from homeassistant.components.assist_satellite.entity import AssistSatelliteState  # pylint: disable=home-assistant-component-root-import
from homeassistant.components.stt import AudioChannels, AudioFormats, AudioSampleRates
from homeassistant.components.tts import TextToSpeechCommonOption
from homeassistant.const import Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from ._helpers import hbtn_device_info
from .const import DOMAIN, SIGNAL_SATELLITE_LISTENING
from .coordinator import HabitronConfigEntry, HbtnCoordinator
from .ws_provider import HabitronWebRTCProvider
from .ws_provider.entity import HbtnPanelEntity
from .ws_provider.provider import SIGNAL_WAKE_WORDS

if TYPE_CHECKING:
    from .ws_provider.voice_pipeline import PanelRun

PARALLEL_UPDATES = 1
# Panel app versions from this one report the end of every announcement.
REPORTS_ANNOUNCEMENT_END = (1, 5, 0)
# Upper bounds for the panel to report the end of a playback.
PREANNOUNCE_TIMEOUT = 15
ANNOUNCEMENT_TIMEOUT = 70
WAKE_WORD_TIMEOUT = 5
# Time for the panel to start the reply run of a question.
REPLY_TIMEOUT = 15

_LOGGER = logging.getLogger(__name__)


@dataclass(eq=False)
class _OwedEnd:
    """An announcement the panel still owes its end report."""

    connection: object
    done: asyncio.Event = field(default_factory=asyncio.Event)
    expired: bool = False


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
    _attr_tts_options = {
        TextToSpeechCommonOption.PREFERRED_FORMAT: AudioFormats.WAV.value,
        TextToSpeechCommonOption.PREFERRED_SAMPLE_RATE: (
            AudioSampleRates.SAMPLERATE_16000.value
        ),
        TextToSpeechCommonOption.PREFERRED_SAMPLE_CHANNELS: (
            AudioChannels.CHANNEL_MONO.value
        ),
    }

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
        self.panel_run: PanelRun | None = None
        # Oldest first: the panel reports the ends in the order it got the URLs.
        self._owed_ends: deque[_OwedEnd] = deque()
        self._wake_words_confirmed: asyncio.Event | None = None
        self._reply_started = False
        self._reply_timeout: CALLBACK_TYPE | None = None

    @property
    def pipeline_entity_id(self) -> str | None:
        """Return the panel's Assist pipeline select."""
        return er.async_get(self.hass).async_get_entity_id(
            Platform.SELECT, DOMAIN, f"{self._module.uid}-pipeline"
        )

    @property
    def vad_sensitivity_entity_id(self) -> str | None:
        """Return the panel's VAD sensitivity select."""
        return er.async_get(self.hass).async_get_entity_id(
            Platform.SELECT, DOMAIN, f"{self._module.uid}-vad_sensitivity"
        )

    @property
    def stream_name(self) -> str:
        """Return the stream name used for websocket communication."""
        return self._stream_name

    async def async_added_to_hass(self) -> None:
        """Register with the provider."""
        await super().async_added_to_hass()
        self._provider.register_assist_satellite(self)
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_WAKE_WORDS.format(self._stream_name),
                self._wake_words_updated,
            )
        )

    async def async_will_remove_from_hass(self) -> None:
        """Leave the provider."""
        self._cancel_reply_timeout()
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
    def set_idle(self) -> None:
        """Set the state to idle."""
        self._set_state(AssistSatelliteState.IDLE)

    async def async_stop_run(self) -> None:
        """Cancel the running pipeline and return to idle."""
        await self._cancel_running_pipeline()
        self.set_idle()

    @callback
    def playback_finished(self, connection: object | None = None) -> None:
        """Credit the panel's end report to the oldest announcement owed one."""
        owed = self._owed_ends
        # An expired announcement sent on an earlier connection never gets its end.
        while (
            connection is not None
            and owed
            and owed[0].expired
            and owed[0].connection is not connection
        ):
            owed.popleft()
        if owed:
            owed.popleft().done.set()
        elif self.state == AssistSatelliteState.RESPONDING:
            self.tts_response_finished()

    @property
    def _reports_announcement_end(self) -> bool:
        """Return whether the panel app reports the end of an announcement."""
        version = getattr(self._module, "client_version", None) or ""
        parts = tuple(int(part) for part in re.findall(r"\d+", version)[:3])
        return bool(parts) and parts >= REPORTS_ANNOUNCEMENT_END

    async def _async_play_and_wait(self, url: str, timeout: float) -> None:
        """Play a URL on the panel and wait until it reports the end."""
        owed = _OwedEnd(self._provider.active_ws_connections.get(self._stream_name))
        self._owed_ends.append(owed)
        try:
            await self._async_play(url)
        except BaseException:
            self._owed_ends.remove(owed)
            raise
        try:
            await asyncio.wait_for(owed.done.wait(), timeout)
        except TimeoutError:
            _LOGGER.warning(
                "Panel %s did not report the end of the playback", self._stream_name
            )
        finally:
            # Still queued: its late end report must not end a later announcement.
            owed.expired = not owed.done.is_set()

    async def _async_play(self, url: str) -> None:
        """Send a URL to the panel's announcement player."""
        await self._provider.async_send_json_message(
            self._stream_name,
            {"type": "habitron/voice_play_announcement", "payload": {"url": url}},
        )

    async def async_start_conversation(
        self, start_announcement: AssistSatelliteAnnouncement
    ) -> None:
        """Play the announcement, then let the panel listen for the reply."""
        if start_announcement.media_id:
            await self.async_announce(start_announcement)
        # Same request as the panel's voice button; its run continues this conversation.
        self._reply_started = False
        await self._provider.async_send_json_message(
            self._stream_name,
            {
                "type": "habitron/voice_activate_request",
                "payload": {"entity_id": self.entity_id},
            },
        )
        if (question := self._ask_question_future) is not None:
            self._cancel_reply_timeout()
            self._reply_timeout = async_call_later(
                self.hass, REPLY_TIMEOUT, partial(self._reply_timed_out, question)
            )

    @property
    def pending_question(self) -> asyncio.Future[str | None] | None:
        """Return the question waiting for the panel's reply, if any."""
        return self._ask_question_future

    @callback
    def reply_started(self) -> None:
        """Note that the panel started a run."""
        self._reply_started = True
        self._cancel_reply_timeout()

    @callback
    def resolve_question(self, question: asyncio.Future[str | None] | None) -> None:
        """End a question that got no reply, so the action returns."""
        if question is not None and not question.done():
            _LOGGER.info("No reply to the question on panel %s", self._stream_name)
            question.set_result(None)

    @callback
    def _reply_timed_out(
        self, question: asyncio.Future[str | None], _now: datetime
    ) -> None:
        """End the question if the panel never started its reply run."""
        self._reply_timeout = None
        if not self._reply_started:
            _LOGGER.warning(
                "Panel %s started no reply run within %s s",
                self._stream_name,
                REPLY_TIMEOUT,
            )
            self.resolve_question(question)

    @callback
    def _cancel_reply_timeout(self) -> None:
        if self._reply_timeout is not None:
            self._reply_timeout()
            self._reply_timeout = None

    async def async_announce(self, announcement: AssistSatelliteAnnouncement) -> None:
        """Play the announcement on the panel and wait until it has finished."""
        media_player = self._provider.media_players.get(self._stream_name)
        if media_player is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="panel_player_missing"
            )
        preannounce_url = (
            await media_player.process_media_id(announcement.preannounce_media_id)
            if announcement.preannounce_media_id
            else None
        )
        url = await media_player.process_media_id(announcement.media_id)
        if self._reports_announcement_end:
            if preannounce_url:
                await self._async_play_and_wait(preannounce_url, PREANNOUNCE_TIMEOUT)
            await self._async_play_and_wait(url, ANNOUNCEMENT_TIMEOUT)
            return
        # Older panel apps report no end of an announcement.
        if preannounce_url:
            await self._async_play(preannounce_url)
            await asyncio.sleep(0.2)
        await self._async_play(url)

    @callback
    def async_get_configuration(self) -> AssistSatelliteConfiguration:
        """Return the wake words the panel reported, if it did."""
        return self._provider.wake_words.get(
            self._stream_name, AssistSatelliteConfiguration([], [], 1)
        )

    async def async_set_configuration(
        self, config: AssistSatelliteConfiguration
    ) -> None:
        """Activate a wake word on the panel and wait for its confirmation."""
        confirmed = self._wake_words_confirmed = asyncio.Event()
        try:
            await self._provider.async_send_json_message(
                self._stream_name,
                {
                    "type": "habitron/set_wake_words",
                    "payload": {"active_wake_words": config.active_wake_words},
                },
            )
            await asyncio.wait_for(confirmed.wait(), WAKE_WORD_TIMEOUT)
        except TimeoutError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="wake_word_not_confirmed"
            ) from err
        finally:
            if self._wake_words_confirmed is confirmed:
                self._wake_words_confirmed = None
        active = self.async_get_configuration().active_wake_words
        if config.active_wake_words and config.active_wake_words[0] not in active:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="wake_word_rejected",
                translation_placeholders={"wake_word": config.active_wake_words[0]},
            )

    @callback
    def _wake_words_updated(self) -> None:
        """Confirm a pending change and show the panel's wake words."""
        if self._wake_words_confirmed is not None:
            self._wake_words_confirmed.set()
        self.async_write_ha_state()

    async def respond_no_text_recognized(self) -> None:
        """Handle 'no text recognized' scenario."""
        _LOGGER.warning(
            "HbtnAssistSat: respond_no_text_recognized called for %s", self._stream_name
        )
        await self.async_internal_announce(
            message="Das habe ich nicht verstanden.", preannounce=False
        )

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

    @callback
    def on_pipeline_event(self, event: PipelineEvent) -> None:
        """Stream TTS to the panel and retry when nothing was understood."""
        if self.panel_run is not None:
            self.panel_run.on_event(event)
        if event.type == PipelineEventType.TTS_START:
            self._not_recognized = False
        elif event.type == PipelineEventType.ERROR:
            _LOGGER.error("HbtnAssistSat: Pipeline error occurred: %s", event.data)
            if (
                event.data
                and event.data.get("code") == "stt-no-text-recognized"
                # A question ends on its own; asking again would cancel it.
                and self._ask_question_future is None
            ):
                # First miss asks again, the second one gives up.
                retry = not self._not_recognized
                self._not_recognized = retry
                self.hass.async_create_task(
                    self.not_recognized_retry()
                    if retry
                    else self.respond_no_text_recognized()
                )
            else:
                self._not_recognized = False
