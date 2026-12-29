"""Assist voice pipeline runs for the Habitron panels.

``run_voice_pipeline`` feeds a panel's audio into its assist satellite, which
runs the pipeline through Home Assistant's satellite API; ``PanelRun`` streams
the resulting TTS audio back to the panel.
"""

import asyncio
import base64
from collections.abc import AsyncIterator
import logging
import struct
from typing import TYPE_CHECKING

from homeassistant.components import tts
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.websocket_api import ActiveConnection
from homeassistant.core import Context, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send

from ..smart_training.const import SIGNAL_VOICE_RUN

if TYPE_CHECKING:
    from .provider import HabitronWebRTCProvider


_LOGGER = logging.getLogger(__name__)

# 44-byte WAV header for 16-bit 16 kHz mono PCM, sent ahead of the panel audio.
_WAV_HEADER = struct.pack(
    "<4sI4s4sIHHIIHH4sI",
    b"RIFF",
    0,
    b"WAVE",
    b"fmt ",
    16,
    1,
    1,
    16000,
    16000 * 2,
    2,
    16,
    b"data",
    0,
)
PLAYBACK_TIMEOUT = 30


async def _audio_stream(
    audio_queue: asyncio.Queue[bytes | None],
) -> AsyncIterator[bytes]:
    """Yield the panel's audio chunks until the end marker."""
    yield _WAV_HEADER
    while (chunk := await audio_queue.get()) is not None:
        yield chunk


class PanelRun:
    """Streams one pipeline run's TTS audio to its panel."""

    def __init__(self, provider: HabitronWebRTCProvider, stream_name: str) -> None:
        """Initialize the run."""
        self.provider = provider
        self.stream_name = stream_name
        self.tts_task: asyncio.Task[None] | None = None
        # Outcome for the panel's wake word clips; None while unknown.
        self.text_recognized: bool | None = None
        self.intent_recognized: bool | None = None

    @callback
    def on_event(self, event: PipelineEvent) -> None:
        """Note the run's outcome and stream the TTS audio once produced."""
        data = event.data or {}
        if event.type == PipelineEventType.STT_START:
            self.text_recognized = False
            self.intent_recognized = False
        elif event.type == PipelineEventType.STT_END:
            text = data.get("stt_output", {}).get("text") or ""
            self.text_recognized = bool(text.strip())
        elif event.type == PipelineEventType.INTENT_END:
            response = data.get("intent_output", {}).get("response", {})
            self.intent_recognized = response.get("response_type") not in (
                None,
                "error",
            )
        elif (
            event.type == PipelineEventType.TTS_END
            and event.data
            and (tts_output := event.data.get("tts_output"))
            and (token := tts_output.get("token"))
        ):
            self.tts_task = self.provider.hass.async_create_task(
                self._stream_tts(token)
            )

    async def _stream_tts(self, token: str) -> None:
        """Send the TTS audio to the panel in base64 chunks."""
        try:
            if (stream := tts.async_get_stream(self.provider.hass, token)) is None:
                _LOGGER.error("Could not find TTS stream for token %s", token)
                return
            async for chunk in stream.async_stream_result():
                if chunk:
                    await self.provider.async_send_json_message(
                        self.stream_name,
                        {
                            "type": "habitron/voice_tts_chunk",
                            "payload": base64.b64encode(chunk).decode("utf-8"),
                        },
                    )
            # An empty payload ends the TTS stream.
            await self.provider.async_send_json_message(
                self.stream_name, {"type": "habitron/voice_tts_chunk", "payload": ""}
            )
        except Exception:
            _LOGGER.exception("Error streaming TTS to client")


async def run_voice_pipeline(
    provider: HabitronWebRTCProvider,
    connection: ActiveConnection,
    stream_name: str,
    context: Context,
    audio_queue: asyncio.Queue[bytes | None],
    playback_finished_event: asyncio.Event,
) -> None:
    """Run the panel's audio through its assist satellite.

    The caller creates the queue, the event and the task handle and stores
    them in ``provider.voice_pipelines`` before this runs.
    """
    last_err = ""
    question: asyncio.Event | None = None
    run = PanelRun(provider, stream_name)
    satellite = provider.assist_satellites.get(stream_name)
    async_dispatcher_send(provider.hass, SIGNAL_VOICE_RUN, True)
    try:
        if satellite is None:
            _LOGGER.warning("No assist satellite for stream '%s'", stream_name)
            last_err = "satellite_unavailable"
            return
        satellite.panel_run = run
        question = satellite.pending_question
        satellite.reply_started()
        try:
            await satellite.async_accept_pipeline_from_satellite(
                _audio_stream(audio_queue), context=context
            )
        except asyncio.CancelledError:
            if (task := asyncio.current_task()) is not None and task.cancelling():
                _LOGGER.info("Voice pipeline cancelled for stream '%s'", stream_name)
                # Cancelling this run cancelled the satellite's pipeline too.
                satellite.set_idle()
                raise
            # The satellite itself replaced the run, e.g. for an announcement.
            return
        if run.tts_task:
            await run.tts_task
            if (entry := provider.voice_pipelines.get(stream_name)) is not None and (
                entry["task"] is asyncio.current_task()
            ):
                # Only playback is left: a new run on the panel may take over.
                entry["awaiting_playback"] = True
            try:
                await asyncio.wait_for(
                    playback_finished_event.wait(), timeout=PLAYBACK_TIMEOUT
                )
            except TimeoutError:
                _LOGGER.warning(
                    "Client did not confirm TTS playback for stream %s", stream_name
                )
    except Exception as err:
        _LOGGER.exception(
            "Unexpected error in voice pipeline for stream '%s'", stream_name
        )
        last_err = str(err)
    finally:
        async_dispatcher_send(provider.hass, SIGNAL_VOICE_RUN, False)
        if run.tts_task is not None and not run.tts_task.done():
            run.tts_task.cancel()
        if satellite is not None:
            if satellite.panel_run is run:
                satellite.panel_run = None
            # A question this run did not answer must not wait forever.
            satellite.resolve_question(question)
        # A newer run for this stream may already own the entry; the panel
        # has moved on to it, so this run reports nothing.
        entry = provider.voice_pipelines.get(stream_name)
        if entry is None or entry["task"] is asyncio.current_task():
            provider.voice_pipelines.pop(stream_name, None)
            connection.send_message(
                {
                    "type": "habitron/voice_pipeline_finished",
                    "error": last_err,
                    "text_recognized": run.text_recognized,
                    "intent_recognized": run.intent_recognized,
                }
            )
