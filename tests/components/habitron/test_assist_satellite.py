"""Tests for the Habitron assist_satellite platform."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import SmartController
import pytest

from custom_components.habitron import assist_satellite
from custom_components.habitron.assist_satellite import HbtnAssistSat, async_setup_entry
from homeassistant.components.assist_pipeline import PipelineEventType

# AssistSatelliteState is only exposed on the .entity module, mirroring the
# integration source's own import.
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError


def _make_touch_module(uid: str = "MOD-T", version: str = "1.5.0") -> MagicMock:
    mod = MagicMock(spec=SmartController)
    mod.uid = uid
    mod.client_version = version
    mod.name = "Touch 1"
    mod.mod_type = "Smart Controller Touch"
    mod.stream_name = "touch_1_5"
    return mod


def _make_provider() -> MagicMock:
    p = MagicMock()
    p.async_send_json_message = AsyncMock()
    p.assist_satellites = {}
    # The media player is registered with the provider (keyed by stream name);
    # the satellite reaches it from there for announcements.
    player = MagicMock()
    player.process_media_id = AsyncMock(side_effect=lambda media: f"http://{media}")
    p.media_players = {"touch_1_5": player}
    return p


def _make_sat(
    hass: HomeAssistant | None = None, version: str = "1.5.0"
) -> HbtnAssistSat:
    """Construct an HbtnAssistSat with all dependencies stubbed."""
    fake_hass = hass if hass is not None else MagicMock()
    sat = HbtnAssistSat(_make_touch_module(version=version), _make_provider())
    sat.hass = fake_hass
    sat.entity_id = "assist_satellite.touch_1"
    return sat


def _panel_reports_playback_end(sat: HbtnAssistSat) -> None:
    """Make the panel report the end of every playback right away."""
    sat._provider.async_send_json_message = AsyncMock(
        side_effect=lambda *_args: sat.playback_finished()
    )


def test_assist_sat_init_seeds_attrs() -> None:
    """__init__ wires unique id, device info and supported features."""
    sat = _make_sat()
    assert sat.unique_id == "MOD-T_assist_satellite"
    assert ("habitron", "MOD-T") in sat._attr_device_info.identifiers
    assert sat.stream_name == "touch_1_5"
    assert sat.recognition_disabled is False


async def test_async_start_conversation_without_announcement() -> None:
    """Without a start_announcement, only the start_streaming WS message is sent."""
    sat = _make_sat()
    sat.async_announce = AsyncMock()
    await sat.async_start_conversation(MagicMock(media_id=""))
    sat.async_announce.assert_not_awaited()
    sat._provider.async_send_json_message.assert_awaited()


async def test_async_start_conversation_with_announcement_runs_both() -> None:
    """A non-None announcement is also forwarded to ``async_announce``."""
    sat = _make_sat()
    sat.async_announce = AsyncMock()
    announcement = MagicMock()
    await sat.async_start_conversation(announcement)
    sat.async_announce.assert_awaited_with(announcement)


def _announcement(preannounce: str | None = "pre") -> MagicMock:
    announcement = MagicMock()
    announcement.preannounce_media_id = preannounce
    announcement.media_id = "main"
    return announcement


def _sent_urls(sat: HbtnAssistSat) -> list[str]:
    return [
        call.args[1]["payload"]["url"]
        for call in sat._provider.async_send_json_message.await_args_list
    ]


async def test_async_announce_without_preannounce_sends_main_url() -> None:
    """An announcement without a preannounce only emits a single WS message."""
    sat = _make_sat()
    _panel_reports_playback_end(sat)
    await sat.async_announce(_announcement(preannounce=None))
    assert _sent_urls(sat) == ["http://main"]


@pytest.mark.parametrize("version", ["unknown", "", "1.4.9"])
async def test_old_app_gets_both_urls_without_waiting(version: str) -> None:
    """An app that reports no announcement end gets both URLs at once."""
    sat = _make_sat(version=version)
    with patch("asyncio.sleep", new=AsyncMock()) as sleep:
        await sat.async_announce(_announcement())
    assert _sent_urls(sat) == ["http://pre", "http://main"]
    sleep.assert_awaited_once_with(0.2)
    assert not sat._owed_ends


@pytest.mark.parametrize("version", ["1.5.0", "1.10.2"])
async def test_new_app_is_waited_for_per_url(version: str) -> None:
    """From app 1.5.0 each URL waits for its own end report, in order."""
    sat = _make_sat(version=version)
    task = asyncio.ensure_future(sat.async_announce(_announcement()))
    await asyncio.sleep(0)
    assert _sent_urls(sat) == ["http://pre"]

    sat.playback_finished()
    await asyncio.sleep(0)
    assert _sent_urls(sat) == ["http://pre", "http://main"]
    assert not task.done()

    sat.playback_finished()
    await task
    assert not sat._owed_ends


async def test_late_end_report_counts_for_the_expired_announcement(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An end report after the timeout belongs to the expired URLs, not the next."""
    sat = _make_sat()
    with (
        patch.object(assist_satellite, "PREANNOUNCE_TIMEOUT", 0.01),
        patch.object(assist_satellite, "ANNOUNCEMENT_TIMEOUT", 0.01),
    ):
        await sat.async_announce(_announcement())
    assert caplog.text.count("did not report the end of the playback") == 2

    task = asyncio.ensure_future(sat.async_announce(_announcement(preannounce=None)))
    await asyncio.sleep(0)
    sat.playback_finished()
    sat.playback_finished()
    await asyncio.sleep(0)
    assert not task.done()

    sat.playback_finished()
    await task
    assert not sat._owed_ends


async def test_reconnected_panel_drops_ends_owed_on_the_old_connection() -> None:
    """End reports lost with the old connection do not hold up new announcements."""
    sat = _make_sat()
    old, new = object(), object()
    sat._provider.active_ws_connections = {"touch_1_5": old}
    with patch.object(assist_satellite, "ANNOUNCEMENT_TIMEOUT", 0.01):
        await sat.async_announce(_announcement(preannounce=None))

    sat._provider.active_ws_connections = {"touch_1_5": new}
    task = asyncio.ensure_future(sat.async_announce(_announcement(preannounce=None)))
    await asyncio.sleep(0)
    sat.playback_finished(new)
    await task
    assert not sat._owed_ends


async def test_end_report_after_reconnect_ends_the_running_announcement() -> None:
    """A panel that reconnects while playing still ends the announcement it plays."""
    sat = _make_sat()
    old, new = object(), object()
    sat._provider.active_ws_connections = {"touch_1_5": old}
    task = asyncio.ensure_future(sat.async_announce(_announcement(preannounce=None)))
    await asyncio.sleep(0)

    sat.playback_finished(new)
    await task
    assert not sat._owed_ends


async def test_unsent_announcement_owes_no_end() -> None:
    """A URL that never reached the panel is not waited for later."""
    sat = _make_sat()
    sat._provider.async_send_json_message = AsyncMock(
        side_effect=HomeAssistantError("no panel")
    )
    with pytest.raises(HomeAssistantError):
        await sat.async_announce(_announcement(preannounce=None))
    assert not sat._owed_ends


async def test_async_announce_without_player_raises() -> None:
    """Without the panel's media player the announcement fails visibly."""
    sat = _make_sat()
    sat._provider.media_players = {}
    with pytest.raises(HomeAssistantError) as err:
        await sat.async_announce(MagicMock())
    assert err.value.translation_key == "panel_player_missing"


async def test_configuration_is_empty_until_the_panel_reports() -> None:
    """Without reported wake words the configuration offers none."""
    sat = _make_sat()
    sat._provider.wake_words = {}
    config = sat.async_get_configuration()
    assert config.available_wake_words == []
    assert config.active_wake_words == []


def _make_pipeline_event(event_type: object, data: dict | None = None) -> MagicMock:
    event = MagicMock()
    event.type = event_type
    event.data = data or {}
    return event


@pytest.mark.parametrize(
    ("language", "message"),
    [
        pytest.param("de", "Das habe ich nicht verstanden.", id="de"),
        pytest.param("en", "Sorry, I did not understand that.", id="en"),
        pytest.param("fr", "Sorry, I did not understand that.", id="fallback"),
    ],
)
async def test_not_understood_in_the_runs_language(
    hass: HomeAssistant, language: str, message: str
) -> None:
    """The reply is spoken in the language of the pipeline run."""
    sat = _make_sat(hass)
    sat.async_internal_announce = AsyncMock()
    sat.on_pipeline_event(
        _make_pipeline_event(PipelineEventType.RUN_START, {"language": language})
    )

    await sat.respond_no_text_recognized()

    sat.async_internal_announce.assert_awaited_once_with(
        message=message, preannounce=False
    )


def test_on_pipeline_event_reaches_the_panel_run() -> None:
    """Pipeline events go to the run streaming to the panel."""
    sat = _make_sat()
    sat.panel_run = MagicMock()
    event = _make_pipeline_event(PipelineEventType.TTS_END)
    sat.on_pipeline_event(event)
    sat.panel_run.on_event.assert_called_once_with(event)


def test_on_pipeline_event_run_end_logs_only() -> None:
    """RUN_END events just log; the entity state isn't touched."""

    sat = _make_sat()
    sat.set_idle = MagicMock()
    sat.on_pipeline_event(_make_pipeline_event(PipelineEventType.RUN_END))
    sat.set_idle.assert_not_called()


STT_START = _make_pipeline_event(PipelineEventType.STT_START)
SPEECH = _make_pipeline_event(PipelineEventType.STT_VAD_START)
NO_TEXT = _make_pipeline_event(
    PipelineEventType.ERROR, {"code": "stt-no-text-recognized"}
)


@pytest.mark.parametrize(
    ("events", "question", "announcements"),
    [
        ([STT_START, SPEECH, NO_TEXT], False, 1),
        ([STT_START, NO_TEXT], False, 0),
        ([STT_START, SPEECH, STT_START, NO_TEXT], False, 0),
        ([STT_START, SPEECH, NO_TEXT], True, 0),
        (
            [STT_START, SPEECH, _make_pipeline_event(PipelineEventType.ERROR)],
            False,
            0,
        ),
    ],
    ids=["speech", "silence", "new-run", "question", "other-error"],
)
def test_unrecognized_speech_is_answered_once(
    events: list[MagicMock], question: bool, announcements: int
) -> None:
    """Only speech without text gets 'not understood'; nothing listens again."""
    sat = _make_sat()
    sat._ask_question_future = MagicMock() if question else None
    sat.hass.async_create_task = MagicMock(side_effect=lambda coro: coro.close())
    for event in events:
        sat.on_pipeline_event(event)
    assert sat.hass.async_create_task.call_count == announcements
    sat._provider.async_send_json_message.assert_not_called()


# ---------- async_setup_entry ----------


async def test_async_setup_entry_creates_satellite_per_touch_module(
    hass: HomeAssistant,
) -> None:
    """async_setup_entry adds one HbtnAssistSat per Smart Controller Touch."""
    touch = _make_touch_module()
    other = MagicMock()
    other.mod_type = "Smart Controller"
    provider = _make_provider()
    coordinator = MagicMock()
    coordinator.router.modules = [touch, other]
    coordinator.ws_provider = provider

    entry = MagicMock()
    entry.runtime_data = coordinator

    added: list = []
    await async_setup_entry(hass, entry, added.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry
    assert len(added) == 1
    assert isinstance(added[0], HbtnAssistSat)


async def test_async_setup_entry_short_circuits_without_provider(
    hass: HomeAssistant,
) -> None:
    """No WS provider → no entities and an error log."""
    touch = _make_touch_module()
    coordinator = MagicMock()
    coordinator.router.modules = [touch]
    coordinator.ws_provider = None

    entry = MagicMock()
    entry.runtime_data = coordinator

    added: list = []
    await async_setup_entry(hass, entry, added.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry
    assert added == []


async def test_provider_registration_follows_entity_lifecycle() -> None:
    """The satellite registers on add and leaves the provider on removal."""
    sat = _make_sat()
    with (
        patch(
            "homeassistant.helpers.entity.Entity.async_added_to_hass",
            new=AsyncMock(),
        ),
        patch(
            "homeassistant.helpers.entity.Entity.async_will_remove_from_hass",
            new=AsyncMock(),
        ),
        patch("custom_components.habitron.ws_provider.entity.async_dispatcher_connect"),
    ):
        await sat.async_added_to_hass()
        sat._provider.register_assist_satellite.assert_called_once_with(sat)
        await sat.async_will_remove_from_hass()
    sat._provider.unregister_assist_satellite.assert_called_once_with(sat)


async def test_removal_cancels_a_pending_reply(hass: HomeAssistant) -> None:
    """A 'not understood' still waiting for the panel ends with the entity."""
    sat = _make_sat(hass)
    sat.respond_no_text_recognized = AsyncMock(side_effect=asyncio.Event().wait)
    for event in (STT_START, SPEECH, NO_TEXT):
        sat.on_pipeline_event(event)
    await asyncio.sleep(0)

    with patch(
        "homeassistant.helpers.entity.Entity.async_will_remove_from_hass",
        new=AsyncMock(),
    ):
        await sat.async_will_remove_from_hass()
    await asyncio.sleep(0)

    assert sat._not_understood.cancelled()
