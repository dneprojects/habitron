"""Panel voice runs through the real Assist pipeline, as the panel drives them."""

import asyncio
import base64
from collections.abc import AsyncIterable, Awaitable, Callable
import json
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
from habitron_client import Router, Sensor, SetValue, SmartController
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    mock_config_flow,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.habitron.ws_provider.handlers import register_handlers
from homeassistant.components import stt, tts, voice_support
from homeassistant.components.assist_pipeline import (
    async_get_pipeline,
    async_update_pipeline,
)
from homeassistant.components.voice_support.client import AudioRun
from homeassistant.config_entries import ConfigEntry, ConfigFlow
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.setup import async_setup_component

RealSetup = Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]]
STREAM = "touch_4"
CHUNK = bytes(3200)  # 100 ms of 16 kHz 16-bit mono audio
TRANSCRIPT = "what time is it"


class FakeStt(stt.SpeechToTextEntity):
    """Reads the stream to its end, as the Wyoming STT does."""

    _attr_name = "Fake STT"
    _attr_unique_id = "fake_stt"

    def __init__(self) -> None:
        """Initialize."""
        self.received = 0
        self.calls = 0
        self.text = TRANSCRIPT

    @property
    def supported_languages(self) -> list[str]:
        """Return the languages."""
        return ["en"]

    @property
    def supported_formats(self) -> list[stt.AudioFormats]:
        """Return the formats."""
        return [stt.AudioFormats.WAV]

    @property
    def supported_codecs(self) -> list[stt.AudioCodecs]:
        """Return the codecs."""
        return [stt.AudioCodecs.PCM]

    @property
    def supported_bit_rates(self) -> list[stt.AudioBitRates]:
        """Return the bit rates."""
        return [stt.AudioBitRates.BITRATE_16]

    @property
    def supported_sample_rates(self) -> list[stt.AudioSampleRates]:
        """Return the sample rates."""
        return [stt.AudioSampleRates.SAMPLERATE_16000]

    @property
    def supported_channels(self) -> list[stt.AudioChannels]:
        """Return the channels."""
        return [stt.AudioChannels.CHANNEL_MONO]

    async def async_process_audio_stream(
        self, metadata: stt.SpeechMetadata, stream: AsyncIterable[bytes]
    ) -> stt.SpeechResult:
        """Read until the stream ends, then answer."""
        self.calls += 1
        async for chunk in stream:
            self.received += len(chunk)
        return stt.SpeechResult(self.text, stt.SpeechResultState.SUCCESS)


class FakeTts(tts.TextToSpeechEntity):
    """Answers every message with a short WAV."""

    _attr_name = "Fake TTS"
    _attr_unique_id = "fake_tts"

    @property
    def default_language(self) -> str:
        """Return the default language."""
        return "en"

    @property
    def supported_languages(self) -> list[str]:
        """Return the languages."""
        return ["en"]

    @property
    def supported_options(self) -> list[str]:
        """Accept the satellite's audio preferences."""
        return [
            tts.ATTR_PREFERRED_FORMAT,
            tts.ATTR_PREFERRED_SAMPLE_RATE,
            tts.ATTR_PREFERRED_SAMPLE_CHANNELS,
        ]

    def get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> tts.TtsAudioType:
        """Return the audio."""
        return "wav", b"RIFF" + bytes(100)


class _Message:
    type = aiohttp.WSMsgType.TEXT

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def json(self) -> dict[str, Any]:
        return self._data


class FakeVoiceApp:
    """The voice_support app: ends the command after a set amount of audio."""

    def __init__(self, start_ms: int = 300, end_ms: int = 1500) -> None:
        """Initialize."""
        self.start_ms = start_ms
        self.end_ms = end_ms
        self.runs: list[AudioRun] = []

    async def async_start_run(
        self,
        hass: HomeAssistant,
        request: voice_support.AudioRunRequest,
        audio: AsyncIterable[bytes],
    ) -> AudioRun:
        """Open a run over a fake websocket."""
        run = AudioRun(hass, _FakeSocket(self), audio, verifies_wake_word=False)
        self.runs.append(run)
        return run


class _FakeSocket:
    def __init__(self, app: FakeVoiceApp) -> None:
        self._app = app
        self._sent = 0
        self._events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._said: set[str] = set()
        self.closed = False

    async def send_bytes(self, data: bytes) -> None:
        self._sent += len(data)
        ms = self._sent // 32
        if ms >= self._app.start_ms and "start" not in self._said:
            self._said.add("start")
            self._events.put_nowait(
                {"type": "stt-vad-start", "timestamp": self._app.start_ms}
            )
        if ms >= self._app.end_ms and "end" not in self._said:
            self._said.add("end")
            self._events.put_nowait(
                {"type": "stt-vad-end", "timestamp": self._app.end_ms}
            )

    async def send_json(self, data: dict[str, Any]) -> None:
        json.dumps(data)

    async def close(self) -> None:
        self.closed = True
        self._events.put_nowait(None)
        # Closing a real websocket takes a round trip.
        await asyncio.sleep(0.01)

    def __aiter__(self) -> _FakeSocket:
        return self

    async def __anext__(self) -> _Message:
        if (event := await self._events.get()) is None:
            raise StopAsyncIteration
        return _Message(event)


@pytest.fixture
async def engines(hass: HomeAssistant) -> FakeStt:
    """Provide fake STT and TTS entities."""
    fake_stt = FakeStt()

    async def _setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
        await hass.config_entries.async_forward_entry_setups(
            entry, [Platform.STT, Platform.TTS]
        )

    async def _stt_entry(
        hass: HomeAssistant,
        entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        async_add_entities([fake_stt])

    async def _tts_entry(
        hass: HomeAssistant,
        entry: ConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        async_add_entities([FakeTts()])

    mock_integration(hass, MockModule("fakevoice", async_setup_entry=_setup_entry))
    mock_platform(hass, "fakevoice.stt", MockPlatform(async_setup_entry=_stt_entry))
    mock_platform(hass, "fakevoice.tts", MockPlatform(async_setup_entry=_tts_entry))
    mock_platform(hass, "fakevoice.config_flow")
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "stt", {})
    assert await async_setup_component(hass, "tts", {})
    entry = MockConfigEntry(domain="fakevoice")
    entry.add_to_hass(hass)
    with mock_config_flow("fakevoice", ConfigFlow):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return fake_stt


def _router() -> Router:
    module = SmartController(
        uid="MOD-T",
        addr=4,
        typ=b"\x01\x04",
        name="Touch",
        mod_type="Smart Controller Touch",
    )
    module.sensors = [Sensor(name=f"S{i}", nmbr=i, type=2, value=0) for i in range(4)]
    module.setvalues = [SetValue(name=f"T{i}", nmbr=i, value=20.0) for i in range(2)]
    router = Router(uid="rt_1")
    router.modules = [module]
    return router


@pytest.fixture
async def panel(
    hass: HomeAssistant,
    engines: FakeStt,
    real_setup: RealSetup,
    hass_ws_client: WebSocketGenerator,
) -> Any:
    """Set up the hub and the pipeline, and connect the panel."""
    await real_setup(_router())
    register_handlers(hass)
    await async_update_pipeline(
        hass,
        async_get_pipeline(hass),
        stt_engine="stt.fake_stt",
        stt_language="en",
        tts_engine="tts.fake_tts",
        tts_language="en",
    )
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "habitron/register_stream", "stream_name": STREAM, "version": "1.5.2"}
    )
    assert (await client.receive_json())["success"]
    return client


async def _receive(client: Any, msg_type: str, payload: str | None = None) -> dict:
    while True:
        msg = await asyncio.wait_for(client.receive_json(), 10)
        if msg.get("type") == msg_type and (
            payload is None or msg.get("payload") == payload
        ):
            return msg


async def _speak(client: Any, seconds: float = 3.0) -> None:
    """Start a run and stream audio, as the panel does after its wake word."""
    await client.send_json_auto_id(
        {
            "type": "habitron/voice_pipeline_start",
            "payload": {"sample_rate": 16000, "sample_width": 2, "channels": 1},
        }
    )
    for _ in range(int(seconds * 10)):
        await client.send_json_auto_id(
            {
                "type": "habitron/voice_audio_chunk",
                "payload": base64.b64encode(CHUNK).decode(),
            }
        )
        await asyncio.sleep(0)


async def _answer_and_finish(client: Any, end_first: bool) -> dict:
    """Wait for the spoken answer, report it played and return the end message."""
    if end_first:
        await client.send_json_auto_id({"type": "habitron/voice_pipeline_end"})
    await _receive(client, "habitron/voice_tts_chunk", payload="")
    await client.send_json_auto_id({"type": "habitron/tts_playback_finished"})
    if not end_first:
        await client.send_json_auto_id({"type": "habitron/voice_pipeline_end"})
    return await _receive(client, "habitron/voice_pipeline_finished")


@pytest.mark.parametrize("voice_app", [False, True], ids=["plain", "voice-support"])
async def test_run_reaches_the_answer(
    hass: HomeAssistant, panel: Any, engines: FakeStt, voice_app: bool
) -> None:
    """The command ends, STT answers and the panel gets the spoken reply."""
    app = FakeVoiceApp()
    with (
        patch.object(voice_support, "async_start_run", new=app.async_start_run)
        if voice_app
        else patch.object(voice_support, "async_start_run", return_value=None)
    ):
        await _speak(panel)
        finished = await _answer_and_finish(panel, end_first=not voice_app)

    assert finished["error"] == ""
    assert engines.calls == 1
    assert engines.received > 0
    assert finished["text_recognized"] is True
    assert finished["intent_recognized"] is True


@pytest.fixture
def voice_app() -> Any:
    """Route runs through a fake voice_support app, like the user's setup."""
    app = FakeVoiceApp()
    with patch.object(voice_support, "async_start_run", new=app.async_start_run):
        yield app


async def _full_run(client: Any) -> dict:
    await _speak(client)
    return await _answer_and_finish(client, end_first=False)


@pytest.mark.usefixtures("voice_app")
async def test_runs_back_to_back(
    hass: HomeAssistant, panel: Any, engines: FakeStt
) -> None:
    """A second run after a finished one works the same."""
    for _ in range(2):
        assert (await _full_run(panel))["error"] == ""
    assert engines.calls == 2


@pytest.mark.usefixtures("voice_app")
async def test_run_after_an_aborted_run(
    hass: HomeAssistant, panel: Any, engines: FakeStt
) -> None:
    """A run aborted while listening leaves nothing that blocks the next one."""
    await panel.send_json_auto_id(
        {"type": "habitron/voice_pipeline_start", "payload": {}}
    )
    await panel.send_json_auto_id(
        {
            "type": "habitron/voice_audio_chunk",
            "payload": base64.b64encode(CHUNK).decode(),
        }
    )
    await asyncio.sleep(0.05)
    await panel.send_json_auto_id({"type": "habitron/voice_pipeline_abort"})
    await _receive(panel, "habitron/voice_pipeline_finished")

    assert (await _full_run(panel))["error"] == ""
    assert engines.calls == 2


@pytest.mark.usefixtures("voice_app")
async def test_run_while_the_previous_playback_is_pending(
    hass: HomeAssistant, panel: Any, engines: FakeStt
) -> None:
    """A wake word during the previous answer's playback starts a new run."""
    await _speak(panel)
    await _receive(panel, "habitron/voice_tts_chunk", payload="")

    # The panel starts the next run without reporting the playback end first.
    assert (await _full_run(panel))["error"] == ""
    assert engines.calls == 2


def _ask(hass: HomeAssistant) -> asyncio.Task:
    return hass.async_create_task(
        hass.services.async_call(
            "assist_satellite",
            "ask_question",
            {
                "entity_id": "assist_satellite.house_touch_voice",
                "question_media_id": "http://example.com/question.mp3",
                "preannounce": False,
                "answers": [
                    {"id": "yes", "sentences": ["ja", "klar"]},
                    {"id": "no", "sentences": ["nein"]},
                ],
            },
            blocking=True,
            return_response=True,
        )
    )


async def _answer_question(client: Any) -> None:
    """Play the question, then speak the reply as the panel does."""
    await _receive(client, "habitron/voice_play_announcement")
    await client.send_json_auto_id({"type": "habitron/tts_playback_finished"})
    await _receive(client, "habitron/voice_activate_request")
    await _speak(client)


@pytest.mark.usefixtures("voice_app")
async def test_ask_question_gets_the_reply(
    hass: HomeAssistant, panel: Any, engines: FakeStt
) -> None:
    """The spoken reply answers the question."""
    engines.text = "klar"
    call = _ask(hass)
    await _answer_question(panel)

    response = await asyncio.wait_for(call, 10)

    assert response["id"] == "yes"
    assert response["sentence"] == "klar"
    assert hass.states.get("assist_satellite.house_touch_voice").state == "idle"


@pytest.mark.usefixtures("voice_app")
async def test_ask_question_without_understood_reply_returns(
    hass: HomeAssistant, panel: Any, engines: FakeStt
) -> None:
    """A reply STT does not understand ends the question instead of hanging."""
    engines.text = ""
    call = _ask(hass)
    await _answer_question(panel)

    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(call, 10)
    assert hass.states.get("assist_satellite.house_touch_voice").state == "idle"
