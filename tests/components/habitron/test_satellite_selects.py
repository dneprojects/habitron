"""Tests for the Assistant and VAD sensitivity selects of a panel."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, patch

from habitron_client import Router, Sensor, SetValue, SmartController
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.habitron.const import DOMAIN
from custom_components.habitron.ws_provider.handlers import register_handlers
from homeassistant.components.assist_pipeline import async_get_pipeline
from homeassistant.components.assist_pipeline.const import OPTION_PREFERRED
from homeassistant.components.assist_pipeline.pipeline import KEY_ASSIST_PIPELINE
from homeassistant.components.assist_pipeline.vad import VadSensitivity
from homeassistant.const import ATTR_ENTITY_ID, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

RealSetup = Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]]
STREAM = "touch_4"
PIPELINE_UID = "MOD-T-pipeline"
VAD_UID = "MOD-T-vad_sensitivity"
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
    """Set up a hub with one panel, a second pipeline and the panel client."""
    await real_setup(_router())
    register_handlers(hass)
    preferred = async_get_pipeline(hass)
    await hass.data[KEY_ASSIST_PIPELINE].pipeline_store.async_create_item(
        {
            "conversation_engine": preferred.conversation_engine,
            "conversation_language": preferred.conversation_language,
            "language": preferred.language,
            "name": "Kitchen",
            "stt_engine": None,
            "stt_language": None,
            "tts_engine": None,
            "tts_language": None,
            "tts_voice": None,
            "wake_word_entity": None,
            "wake_word_id": None,
        }
    )
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "habitron/register_stream", "stream_name": STREAM, "version": "1.5.0"}
    )
    assert (await client.receive_json())["success"]
    return client


def _entity_id(hass: HomeAssistant, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("select", DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


async def _select(hass: HomeAssistant, unique_id: str, option: str) -> None:
    await hass.services.async_call(
        "select",
        "select_option",
        {ATTR_ENTITY_ID: _entity_id(hass, unique_id), "option": option},
        blocking=True,
    )


async def _run(hass: HomeAssistant, client: Any) -> dict[str, Any]:
    """Let the panel run the pipeline once and return what it was called with."""
    pipeline = AsyncMock()
    with patch(PIPELINE, new=pipeline):
        await client.send_json_auto_id(
            {"type": "habitron/voice_pipeline_start", "payload": {}}
        )
        await client.send_json_auto_id({"type": "habitron/voice_pipeline_end"})
        while True:
            msg = await asyncio.wait_for(client.receive_json(), 5)
            if msg.get("type") == "habitron/voice_pipeline_finished":
                break
    return pipeline.await_args.kwargs


async def test_selects_on_the_panel_device(hass: HomeAssistant, panel: Any) -> None:
    """Both selects sit on the panel's device with the pipelines and VAD levels."""
    registry = er.async_get(hass)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "MOD-T"), entry.entry_id
    )
    assert device is not None
    for unique_id in (PIPELINE_UID, VAD_UID):
        select = registry.async_get(_entity_id(hass, unique_id))
        assert select.device_id == device.id
        assert select.entity_category is EntityCategory.CONFIG

    pipeline = hass.states.get(_entity_id(hass, PIPELINE_UID))
    assert pipeline.name == "Touch Assistant"
    assert pipeline.state == OPTION_PREFERRED
    assert pipeline.attributes["options"] == [
        OPTION_PREFERRED,
        *sorted([async_get_pipeline(hass).name, "Kitchen"]),
    ]
    vad = hass.states.get(_entity_id(hass, VAD_UID))
    assert vad.name == "Touch Finished speaking detection"
    assert vad.state == VadSensitivity.DEFAULT
    assert set(vad.attributes["options"]) == {vs.value for vs in VadSensitivity}


async def test_chosen_pipeline_is_used(hass: HomeAssistant, panel: Any) -> None:
    """The next panel run uses the chosen pipeline."""
    kitchen = next(
        item
        for item in hass.data[KEY_ASSIST_PIPELINE].pipeline_store.async_items()
        if item.name == "Kitchen"
    )
    await _select(hass, PIPELINE_UID, "Kitchen")

    assert (await _run(hass, panel))["pipeline_id"] == kitchen.id


async def test_preferred_uses_the_preferred_pipeline(
    hass: HomeAssistant, panel: Any
) -> None:
    """Going back to "preferred" leaves the choice to Home Assistant."""
    await _select(hass, PIPELINE_UID, "Kitchen")
    await _select(hass, PIPELINE_UID, OPTION_PREFERRED)

    assert (await _run(hass, panel))["pipeline_id"] is None


@pytest.mark.parametrize("sensitivity", list(VadSensitivity))
async def test_vad_sensitivity_sets_the_silence(
    hass: HomeAssistant, panel: Any, sensitivity: VadSensitivity
) -> None:
    """The chosen sensitivity sets the silence that ends the command."""
    await _select(hass, VAD_UID, sensitivity.value)

    kwargs = await _run(hass, panel)

    assert kwargs["audio_settings"].silence_seconds == VadSensitivity.to_seconds(
        sensitivity
    )
