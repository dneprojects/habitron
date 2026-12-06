"""End-to-end tests of the panel's assist satellite through the websocket API."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import Router, Sensor, SetValue, SmartController
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.habitron import assist_satellite
from custom_components.habitron.const import DOMAIN
from custom_components.habitron.ws_provider.handlers import register_handlers
from homeassistant.components.assist_pipeline import (
    PipelineEvent,
    PipelineEventType,
    PipelineStage,
)
from homeassistant.components.assist_satellite import AssistSatelliteAnnouncement
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

RealSetup = Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]]
STREAM = "touch_4"
PIPELINE = (
    "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream"
)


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
    real_setup: RealSetup,
    hass_ws_client: WebSocketGenerator,
) -> Any:
    """Set up a hub with one panel and connect the panel's websocket client."""
    await real_setup(_router())
    register_handlers(hass)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "habitron/register_stream", "stream_name": STREAM, "version": "1.5.0"}
    )
    assert (await client.receive_json())["success"]
    return client


def _satellite(hass: HomeAssistant) -> assist_satellite.HbtnAssistSat:
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    return entry.runtime_data.ws_provider.assist_satellites[STREAM]


def _entity_id(hass: HomeAssistant, domain: str, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


async def _receive(client: Any, msg_type: str) -> dict[str, Any]:
    """Return the next message of a type, skipping results and others."""
    while True:
        msg = await asyncio.wait_for(client.receive_json(), 5)
        if msg.get("type") == msg_type:
            return msg


async def _send(client: Any, msg_type: str, **data: Any) -> None:
    await client.send_json_auto_id({"type": f"habitron/{msg_type}", **data})


def _announcement(url: str = "http://example.com/a.mp3") -> AssistSatelliteAnnouncement:
    return AssistSatelliteAnnouncement(
        message="",
        media_id=url,
        original_media_id=url,
        tts_token=None,
        media_id_source="url",
    )


async def test_start_conversation_continues_in_the_reply(
    hass: HomeAssistant, panel: Any
) -> None:
    """Listening starts after the announcement; the reply keeps the context."""
    satellite = _satellite(hass)
    provider = satellite._provider
    sent: list[str] = []
    send = provider.async_send_json_message

    async def _spy(stream_name: str, msg: dict[str, Any]) -> None:
        sent.append(msg["type"])
        await send(stream_name, msg)

    pipeline = AsyncMock()
    agent = MagicMock(conversation_engine="conversation.llm")
    with (
        patch(PIPELINE, new=pipeline),
        patch(
            "homeassistant.components.assist_satellite.entity.async_get_pipeline",
            return_value=agent,
        ),
        patch.object(provider, "async_send_json_message", new=_spy),
    ):
        call = hass.async_create_task(
            hass.services.async_call(
                "assist_satellite",
                "start_conversation",
                {
                    "entity_id": satellite.entity_id,
                    "start_media_id": "http://example.com/question.mp3",
                    "extra_system_prompt": "Ask about the lights",
                    "preannounce": False,
                },
                blocking=True,
            )
        )
        played = await _receive(panel, "habitron/voice_play_announcement")
        assert played["payload"]["url"] == "http://example.com/question.mp3"
        await asyncio.sleep(0.05)
        assert not call.done()
        assert sent == ["habitron/voice_play_announcement"]
        await _send(panel, "tts_playback_finished")
        await _receive(panel, "habitron/voice_activate_request")
        await call
        conversation_id = satellite._conversation_id

        await _send(panel, "voice_pipeline_start", payload={})
        await _send(panel, "voice_pipeline_end")
        await _receive(panel, "habitron/voice_pipeline_finished")

    kwargs = pipeline.await_args.kwargs
    assert conversation_id is not None
    assert kwargs["conversation_id"] == conversation_id
    assert kwargs["conversation_extra_system_prompt"] == "Ask about the lights"
    assert kwargs["satellite_id"] == satellite.entity_id


async def test_announce_waits_for_the_panel(hass: HomeAssistant, panel: Any) -> None:
    """An announcement ends only when the panel has played it."""
    satellite = _satellite(hass)
    task = hass.async_create_task(
        satellite.async_internal_announce(
            media_id="http://example.com/a.mp3", preannounce=False
        )
    )
    await _receive(panel, "habitron/voice_play_announcement")
    await asyncio.sleep(0.01)
    assert not task.done()
    assert hass.states.get(satellite.entity_id).state == "responding"

    await _send(panel, "tts_playback_finished")
    await task

    assert hass.states.get(satellite.entity_id).state == "idle"


async def test_announce_times_out(hass: HomeAssistant, panel: Any) -> None:
    """A panel that never reports the end does not block the announcement."""
    satellite = _satellite(hass)
    with patch.object(assist_satellite, "ANNOUNCEMENT_TIMEOUT", 0.01):
        await satellite.async_announce(_announcement())
    await _receive(panel, "habitron/voice_play_announcement")


async def test_late_end_report_does_not_end_the_next_announcement(
    hass: HomeAssistant, panel: Any
) -> None:
    """The panel's late report for a timed-out announcement ends only that one."""
    satellite = _satellite(hass)
    with patch.object(assist_satellite, "ANNOUNCEMENT_TIMEOUT", 0.01):
        await satellite.async_announce(_announcement())
    await _receive(panel, "habitron/voice_play_announcement")

    task = hass.async_create_task(satellite.async_announce(_announcement()))
    await _receive(panel, "habitron/voice_play_announcement")
    await _send(panel, "tts_playback_finished")
    await asyncio.sleep(0.05)
    assert not task.done()

    await _send(panel, "tts_playback_finished")
    await task


async def test_announce_needs_a_connected_panel(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """Announcing on a disconnected panel fails with a translated error."""
    await real_setup(_router())
    with pytest.raises(HomeAssistantError) as err:
        await _satellite(hass).async_announce(_announcement())
    assert err.value.translation_key == "webrtc_no_active_client"


async def test_states_come_from_the_pipeline(hass: HomeAssistant, panel: Any) -> None:
    """The base class drives the state; the listening sensor follows it."""
    satellite = _satellite(hass)
    listening = _entity_id(hass, "binary_sensor", "MOD-T_listening_status")
    seen: list[tuple[str, str]] = []

    async def _pipeline(_hass: HomeAssistant, **kwargs: Any) -> None:
        for event_type in (
            PipelineEventType.STT_START,
            PipelineEventType.INTENT_START,
            PipelineEventType.TTS_START,
            PipelineEventType.RUN_END,
        ):
            kwargs["event_callback"](PipelineEvent(event_type))
            await hass.async_block_till_done()
            seen.append(
                (
                    hass.states.get(satellite.entity_id).state,
                    hass.states.get(listening).state,
                )
            )

    with patch(PIPELINE, new=_pipeline):
        await _send(panel, "voice_pipeline_start", payload={})
        await _send(panel, "voice_pipeline_end")
        await _receive(panel, "habitron/voice_pipeline_finished")

    assert seen == [
        ("listening", STATE_ON),
        ("processing", STATE_OFF),
        ("responding", STATE_OFF),
        ("responding", STATE_OFF),
    ]
    await _send(panel, "tts_playback_finished")
    await _receive(panel, "result")
    assert hass.states.get(satellite.entity_id).state == "idle"


async def test_abort_then_start(hass: HomeAssistant, panel: Any) -> None:
    """An aborted run frees the panel for the next one."""
    satellite = _satellite(hass)
    calls = 0
    started = asyncio.Event()

    async def _pipeline(_hass: HomeAssistant, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        kwargs["event_callback"](PipelineEvent(PipelineEventType.STT_START))
        started.set()
        if calls == 1:
            await asyncio.Event().wait()

    with patch(PIPELINE, new=_pipeline):
        await _send(panel, "voice_pipeline_start", payload={})
        await started.wait()
        assert hass.states.get(satellite.entity_id).state == "listening"
        await _send(panel, "voice_pipeline_abort")
        await _receive(panel, "habitron/voice_pipeline_finished")
        assert hass.states.get(satellite.entity_id).state == "idle"

        started.clear()
        await _send(panel, "voice_pipeline_start", payload={})
        await started.wait()
        await _send(panel, "voice_pipeline_end")
        await _receive(panel, "habitron/voice_pipeline_finished")

    assert calls == 2


async def test_ask_question_returns_the_reply(hass: HomeAssistant, panel: Any) -> None:
    """ask_question gets the text the panel's reply run recognized."""
    satellite = _satellite(hass)
    stages: list[Any] = []

    async def _pipeline(_hass: HomeAssistant, **kwargs: Any) -> None:
        stages.append(kwargs["end_stage"])
        kwargs["event_callback"](
            PipelineEvent(
                PipelineEventType.STT_END, {"stt_output": {"text": "Yes please"}}
            )
        )
        kwargs["event_callback"](PipelineEvent(PipelineEventType.RUN_END))

    with patch(PIPELINE, new=_pipeline):
        call = hass.async_create_task(
            hass.services.async_call(
                "assist_satellite",
                "ask_question",
                {
                    "entity_id": satellite.entity_id,
                    "question_media_id": "http://example.com/question.mp3",
                    "preannounce": False,
                },
                blocking=True,
                return_response=True,
            )
        )
        await _receive(panel, "habitron/voice_play_announcement")
        await _send(panel, "tts_playback_finished")
        await _receive(panel, "habitron/voice_activate_request")
        await _send(panel, "voice_pipeline_start", payload={})
        response = await call

    assert response["sentence"] == "Yes please"
    assert stages == [PipelineStage.STT]


def _ask(hass: HomeAssistant, satellite: assist_satellite.HbtnAssistSat) -> Any:
    return hass.async_create_task(
        hass.services.async_call(
            "assist_satellite",
            "ask_question",
            {
                "entity_id": satellite.entity_id,
                "question_media_id": "http://example.com/question.mp3",
                "preannounce": False,
            },
            blocking=True,
            return_response=True,
        )
    )


async def test_question_without_reply_run_returns(
    hass: HomeAssistant, panel: Any
) -> None:
    """A panel that starts no reply run does not leave the question hanging."""
    satellite = _satellite(hass)
    with patch.object(assist_satellite, "REPLY_TIMEOUT", 0.05):
        call = _ask(hass, satellite)
        await _receive(panel, "habitron/voice_play_announcement")
        await _send(panel, "tts_playback_finished")
        await _receive(panel, "habitron/voice_activate_request")

        with pytest.raises(HomeAssistantError):
            await asyncio.wait_for(call, 5)
    assert hass.states.get(satellite.entity_id).state == "idle"


async def test_question_with_refused_reply_run_returns(
    hass: HomeAssistant, panel: Any
) -> None:
    """A reply start refused because a run is still in progress ends the question."""
    satellite = _satellite(hass)
    provider = satellite._provider
    stale = asyncio.Event()
    provider.voice_pipelines[STREAM] = {
        "task": hass.async_create_task(stale.wait()),
        "queue": asyncio.Queue(),
        "playback_event": asyncio.Event(),
    }
    with patch.object(assist_satellite, "REPLY_TIMEOUT", 0.05):
        call = _ask(hass, satellite)
        await _receive(panel, "habitron/voice_play_announcement")
        await _send(panel, "tts_playback_finished")
        await _receive(panel, "habitron/voice_activate_request")
        await _send(panel, "voice_pipeline_start", payload={})

        with pytest.raises(HomeAssistantError):
            await asyncio.wait_for(call, 5)
    stale.set()
    assert hass.states.get(satellite.entity_id).state == "idle"


async def test_question_reply_run_without_text_returns(
    hass: HomeAssistant, panel: Any
) -> None:
    """A reply run that ends without a transcript ends the question."""
    satellite = _satellite(hass)

    async def _cancelled(_hass: HomeAssistant, **kwargs: Any) -> None:
        # The run ends without STT_END or RUN_END reaching the satellite.
        raise asyncio.CancelledError

    with patch(PIPELINE, new=_cancelled):
        call = _ask(hass, satellite)
        await _receive(panel, "habitron/voice_play_announcement")
        await _send(panel, "tts_playback_finished")
        await _receive(panel, "habitron/voice_activate_request")
        await _send(panel, "voice_pipeline_start", payload={})

        with pytest.raises(HomeAssistantError):
            await asyncio.wait_for(call, 5)
    assert hass.states.get(satellite.entity_id).state == "idle"
