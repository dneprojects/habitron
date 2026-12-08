"""Assist satellite platform for Habitron integration."""

import asyncio
from collections import deque
import contextlib
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
import logging
import re
from typing import TYPE_CHECKING, Any

from habitron_client import SmartController

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.assist_satellite import (
    DOMAIN as ASSIST_SATELLITE_DOMAIN,
    AssistSatelliteAnnouncement,
    AssistSatelliteAnswer,
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteEntityFeature,
)
from homeassistant.components.stt import AudioChannels, AudioFormats, AudioSampleRates
from homeassistant.components.tts import TextToSpeechCommonOption
from homeassistant.const import Platform
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.translation import async_get_translations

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
# Satellite states; the enum is not exported by assist_satellite.
STATE_LISTENING = "listening"
STATE_RESPONDING = "responding"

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
        _LOGGER.debug("Added %d Habitron assist satellite(s)", len(new_devices))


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
        self._speech_heard = False
        self._language: str | None = None
        self._not_understood: asyncio.Task[None] | None = None
        self.recognition_disabled = False
        self.panel_run: PanelRun | None = None
        # Oldest first: the panel reports the ends in the order it got the URLs.
        self._owed_ends: deque[_OwedEnd] = deque()
        self._wake_words_confirmed: asyncio.Event | None = None
        self._reply_started = False
        self._reply_timeout: CALLBACK_TYPE | None = None
        # Set to end a question the panel never answers.
        self._question: asyncio.Event | None = None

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
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, self.entity_id, self._state_changed
            )
        )

    async def async_will_remove_from_hass(self) -> None:
        """Leave the provider."""
        self._cancel_reply_timeout()
        if self._not_understood is not None:
            self._not_understood.cancel()
        self._provider.unregister_assist_satellite(self)
        await super().async_will_remove_from_hass()

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        """Tell the listening sensor whether the satellite listens."""
        new_state = event.data["new_state"]
        async_dispatcher_send(
            self.hass,
            SIGNAL_SATELLITE_LISTENING.format(self._stream_name),
            new_state is not None and new_state.state == STATE_LISTENING,
        )

    @callback
    def set_idle(self) -> None:
        """Set the state to idle."""
        self.tts_response_finished()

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
        elif self.state == STATE_RESPONDING:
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
        if (question := self._question) is not None:
            self._cancel_reply_timeout()
            self._reply_timeout = async_call_later(
                self.hass, REPLY_TIMEOUT, partial(self._reply_timed_out, question)
            )

    async def async_internal_ask_question(
        self, *args: Any, **kwargs: Any
    ) -> AssistSatelliteAnswer | None:
        """Ask the question, ending it without an answer if the panel never replies."""
        unanswered = self._question = asyncio.Event()
        ask = asyncio.ensure_future(
            super().async_internal_ask_question(*args, **kwargs)
        )
        gave_up = asyncio.ensure_future(unanswered.wait())
        try:
            await asyncio.wait((ask, gave_up), return_when=asyncio.FIRST_COMPLETED)
        finally:
            gave_up.cancel()
            if self._question is unanswered:
                self._question = None
            if not ask.done():
                ask.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await ask
        if ask.cancelled():
            raise HomeAssistantError(
                translation_domain=ASSIST_SATELLITE_DOMAIN, translation_key="no_answer"
            )
        return ask.result()

    @property
    def pending_question(self) -> asyncio.Event | None:
        """Return the question waiting for the panel's reply, if any."""
        return self._question

    @callback
    def reply_started(self) -> None:
        """Note that the panel started a run."""
        self._reply_started = True
        self._cancel_reply_timeout()

    @callback
    def resolve_question(self, question: asyncio.Event | None) -> None:
        """End a question that got no reply, so the action returns."""
        if question is not None and not question.is_set():
            _LOGGER.debug("No reply to the question on panel %s", self._stream_name)
            question.set()

    @callback
    def _reply_timed_out(self, question: asyncio.Event, _now: datetime) -> None:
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
        """Say in the run's language that the speech was not understood."""
        _LOGGER.debug("No text recognized for %s", self._stream_name)
        language = self._language or self.hass.config.language
        strings = await async_get_translations(
            self.hass, language, "exceptions", [DOMAIN]
        )
        await self.async_internal_announce(
            message=strings[f"component.{DOMAIN}.exceptions.not_understood.message"],
            preannounce=False,
        )

    @callback
    def on_pipeline_event(self, event: PipelineEvent) -> None:
        """Stream TTS to the panel and say when speech was not understood."""
        if self.panel_run is not None:
            self.panel_run.on_event(event)
        if event.type == PipelineEventType.RUN_START:
            self._language = (event.data or {}).get("language")
        elif event.type == PipelineEventType.STT_START:
            self._speech_heard = False
        elif event.type == PipelineEventType.STT_VAD_START:
            self._speech_heard = True
        elif event.type == PipelineEventType.ERROR:
            if (event.data or {}).get("code") != "stt-no-text-recognized":
                _LOGGER.error("HbtnAssistSat: Pipeline error occurred: %s", event.data)
            # Silence after the wake word is most likely a false trigger: end
            # quietly. A question ends on its own.
            elif self._speech_heard and self._question is None:
                self._not_understood = self.hass.async_create_task(
                    self.respond_no_text_recognized()
                )
