"""Tests for the Habitron voice pipeline runs (``ws_provider.voice_pipeline``)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.habitron.ws_provider import voice_pipeline
from custom_components.habitron.ws_provider.voice_pipeline import (
    PanelRun,
    _audio_stream,
    run_voice_pipeline,
)
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType

STREAM = "touch_1"


def _provider(satellite: MagicMock | None = None) -> MagicMock:
    provider = MagicMock()
    provider.async_send_json_message = AsyncMock()
    provider.hass.async_create_task = MagicMock(
        side_effect=lambda coro: asyncio.ensure_future(coro)
    )
    provider.assist_satellites = {STREAM: satellite} if satellite else {}
    provider.voice_pipelines = {}
    return provider


def _satellite(accept: object = None) -> MagicMock:
    satellite = MagicMock()
    satellite.panel_run = None
    satellite.async_accept_pipeline_from_satellite = AsyncMock(side_effect=accept)
    satellite.async_stop_run = AsyncMock()
    return satellite


async def _run(
    provider: MagicMock,
    connection: MagicMock,
    playback: asyncio.Event | None = None,
) -> None:
    await run_voice_pipeline(
        provider,
        connection,
        STREAM,
        MagicMock(),
        asyncio.Queue(),
        playback or asyncio.Event(),
    )


def _finished(connection: MagicMock) -> dict:
    msg = connection.send_message.call_args.args[0]
    assert msg["type"] == "habitron/voice_pipeline_finished"
    return msg


def _tts_end() -> PipelineEvent:
    return PipelineEvent(
        type=PipelineEventType.TTS_END, data={"tts_output": {"token": "tts-token"}}
    )


async def test_run_goes_through_the_satellite_and_finishes() -> None:
    """The run feeds the satellite and ends with the finished message."""
    satellite = _satellite()
    provider = _provider(satellite)
    provider.voice_pipelines[STREAM] = {"task": asyncio.current_task()}
    connection = MagicMock()

    await _run(provider, connection)

    satellite.async_accept_pipeline_from_satellite.assert_awaited_once()
    assert _finished(connection)["error"] == ""
    assert STREAM not in provider.voice_pipelines
    assert satellite.panel_run is None


async def test_run_keeps_a_newer_runs_state() -> None:
    """A superseded run leaves the newer run's entry and reports nothing."""
    provider = _provider(_satellite())
    newer = {"task": MagicMock()}
    provider.voice_pipelines[STREAM] = newer
    connection = MagicMock()
    await _run(provider, connection)
    assert provider.voice_pipelines[STREAM] is newer
    connection.send_message.assert_not_called()


async def test_run_without_satellite_reports_it() -> None:
    """Without a satellite entity the run ends with an error."""
    connection = MagicMock()
    await _run(_provider(), connection)
    assert _finished(connection)["error"] == "satellite_unavailable"


async def test_run_reports_unexpected_errors() -> None:
    """A failing pipeline is reported in the finished message."""
    connection = MagicMock()
    await _run(_provider(_satellite(RuntimeError("oops"))), connection)
    assert "oops" in _finished(connection)["error"]


async def test_cancelled_run_stops_the_satellite_run() -> None:
    """Cancelling the run cancels the satellite's pipeline and propagates."""
    started = asyncio.Event()

    async def _block(*args: object, **kwargs: object) -> None:
        started.set()
        await asyncio.Event().wait()

    satellite = _satellite(_block)
    connection = MagicMock()
    task = asyncio.ensure_future(_run(_provider(satellite), connection))
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    satellite.async_stop_run.assert_awaited_once()
    _finished(connection)


async def test_run_replaced_by_the_satellite_ends_quietly() -> None:
    """A pipeline the satellite cancelled itself ends the run without stopping it."""
    satellite = _satellite(asyncio.CancelledError)
    connection = MagicMock()
    await _run(_provider(satellite), connection)
    satellite.async_stop_run.assert_not_awaited()
    assert _finished(connection)["error"] == ""


async def test_audio_stream_yields_header_then_chunks() -> None:
    """The audio stream starts with a WAV header and ends at the marker."""
    queue: asyncio.Queue[bytes | None] = asyncio.Queue()
    for item in (b"a", b"b", None):
        queue.put_nowait(item)
    chunks = [chunk async for chunk in _audio_stream(queue)]
    assert chunks[0].startswith(b"RIFF")
    assert chunks[1:] == [b"a", b"b"]


class _FakeStream:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def async_stream_result(self):
        for chunk in self._chunks:
            yield chunk


async def test_tts_end_streams_audio_to_the_panel() -> None:
    """TTS audio goes to the panel in chunks, ended by an empty one."""
    provider = _provider()
    run = PanelRun(provider, STREAM)
    with patch.object(
        voice_pipeline.tts, "async_get_stream", return_value=_FakeStream([b"x"])
    ):
        run.on_event(_tts_end())
        await run.tts_task
    payloads = [
        c.args[1]["payload"] for c in provider.async_send_json_message.call_args_list
    ]
    assert payloads == ["eA==", ""]


@pytest.mark.parametrize(
    "get_stream",
    [
        pytest.param({"return_value": None}, id="missing-stream"),
        pytest.param({"side_effect": RuntimeError("boom")}, id="error"),
    ],
)
async def test_tts_problems_are_logged(get_stream: dict) -> None:
    """A missing or failing TTS stream sends nothing and does not raise."""
    provider = _provider()
    run = PanelRun(provider, STREAM)
    with patch.object(voice_pipeline.tts, "async_get_stream", **get_stream):
        run.on_event(_tts_end())
        await run.tts_task
    provider.async_send_json_message.assert_not_awaited()


async def test_other_events_start_no_tts() -> None:
    """Only TTS_END with a token starts streaming."""
    run = PanelRun(_provider(), STREAM)
    run.on_event(PipelineEvent(type=PipelineEventType.TTS_END, data={}))
    run.on_event(PipelineEvent(type=PipelineEventType.STT_START))
    assert run.tts_task is None


def _speaking_satellite() -> MagicMock:
    satellite = _satellite()

    async def _speak(*args: object, **kwargs: object) -> None:
        satellite.panel_run.on_event(_tts_end())

    satellite.async_accept_pipeline_from_satellite.side_effect = _speak
    return satellite


async def test_run_waits_for_the_panels_playback() -> None:
    """After TTS the run ends only once the panel finished playing."""
    satellite = _speaking_satellite()
    playback = asyncio.Event()
    connection = MagicMock()
    with patch.object(
        voice_pipeline.tts, "async_get_stream", return_value=_FakeStream([])
    ):
        task = asyncio.ensure_future(_run(_provider(satellite), connection, playback))
        await asyncio.sleep(0.01)
        assert not task.done()
        playback.set()
        await task
    _finished(connection)


async def test_run_stops_waiting_for_playback_after_timeout() -> None:
    """A panel that never confirms playback does not keep the run alive."""
    connection = MagicMock()
    with (
        patch.object(
            voice_pipeline.tts, "async_get_stream", return_value=_FakeStream([])
        ),
        patch.object(voice_pipeline, "PLAYBACK_TIMEOUT", 0.01),
    ):
        await _run(_provider(_speaking_satellite()), connection)
    _finished(connection)


async def test_cancel_stops_tts_streaming() -> None:
    """Cancelling the run also cancels the TTS streaming task."""
    satellite = _satellite()
    entered = asyncio.Event()

    class _Endless:
        async def async_stream_result(self):
            entered.set()
            await asyncio.Event().wait()
            yield b""

    async def _speak_then_block(*args: object, **kwargs: object) -> None:
        satellite.panel_run.on_event(_tts_end())
        await asyncio.Event().wait()

    satellite.async_accept_pipeline_from_satellite.side_effect = _speak_then_block
    provider = _provider(satellite)
    with patch.object(voice_pipeline.tts, "async_get_stream", return_value=_Endless()):
        task = asyncio.ensure_future(_run(provider, MagicMock()))
        await entered.wait()
        tts_task = satellite.panel_run.tts_task
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    await asyncio.sleep(0)
    assert tts_task.cancelled()


def _event(event_type: PipelineEventType, data: dict | None = None) -> PipelineEvent:
    return PipelineEvent(type=event_type, data=data)


def _stt_end(text: str) -> PipelineEvent:
    return _event(PipelineEventType.STT_END, {"stt_output": {"text": text}})


def _intent_end(response_type: str) -> PipelineEvent:
    return _event(
        PipelineEventType.INTENT_END,
        {"intent_output": {"response": {"response_type": response_type}}},
    )


STT_START = _event(PipelineEventType.STT_START)


@pytest.mark.parametrize(
    ("events", "text_recognized", "intent_recognized"),
    [
        ([], None, None),
        ([STT_START], False, False),
        ([STT_START, _stt_end("  ")], False, False),
        ([STT_START, _stt_end("Licht an")], True, False),
        ([STT_START, _stt_end("Licht an"), _intent_end("action_done")], True, True),
        ([STT_START, _stt_end("Wie spät?"), _intent_end("query_answer")], True, True),
        ([STT_START, _stt_end("Bla"), _intent_end("error")], True, False),
    ],
    ids=["no-run", "stt-only", "blank", "text", "action", "answer", "no-intent"],
)
async def test_run_reports_its_outcome(
    events: list[PipelineEvent],
    text_recognized: bool | None,
    intent_recognized: bool | None,
) -> None:
    """The finished message says whether text and intent were recognized."""

    async def _pipeline(*args: object, **kwargs: object) -> None:
        for event in events:
            satellite.panel_run.on_event(event)

    satellite = _satellite(_pipeline)
    connection = MagicMock()
    await _run(_provider(satellite), connection)

    finished = _finished(connection)
    assert finished["text_recognized"] is text_recognized
    assert finished["intent_recognized"] is intent_recognized
