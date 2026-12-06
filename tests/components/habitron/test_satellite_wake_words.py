"""Tests for the wake words a panel reports and the Wake word select."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, patch

from habitron_client import Router, Sensor, SetValue, SmartController
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.habitron import assist_satellite
from custom_components.habitron.const import DOMAIN
from custom_components.habitron.ws_provider.handlers import register_handlers
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

RealSetup = Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]]
STREAM = "touch_4"
SELECT_UID = "MOD-T-wake_word"
WAKE_WORDS = [
    {"id": "hey_smarty", "name": "Hey Smarty", "languages": ["de", "en"]},
    {"id": "smart_touch", "name": "Smart Touch", "languages": ["de", "en"]},
]
REPORT = {
    "wake_words": WAKE_WORDS,
    "active_wake_words": ["smart_touch"],
    "max_active_wake_words": 1,
}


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
async def setup(hass: HomeAssistant, real_setup: RealSetup) -> None:
    """Set up a hub with one panel and the panel's websocket commands."""
    await real_setup(_router())
    register_handlers(hass)


async def _register(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, **fields: Any
) -> tuple[Any, dict[str, Any]]:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "habitron/register_stream",
            "stream_name": STREAM,
            "version": "1.5.2",
            **fields,
        }
    )
    return client, await client.receive_json()


@pytest.fixture
async def panel(
    hass: HomeAssistant, setup: None, hass_ws_client: WebSocketGenerator
) -> Any:
    """Connect a panel app that reports its wake words."""
    client, result = await _register(hass, hass_ws_client, **REPORT)
    assert result["success"]
    return client


def _select_id(hass: HomeAssistant) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("select", DOMAIN, SELECT_UID)
    assert entity_id is not None
    return entity_id


def _satellite(hass: HomeAssistant) -> assist_satellite.HbtnAssistSat:
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    return entry.runtime_data.ws_provider.assist_satellites[STREAM]


async def _receive(client: Any, msg_type: str) -> dict[str, Any]:
    while True:
        msg = await asyncio.wait_for(client.receive_json(), 5)
        if msg.get("type") == msg_type:
            return msg


def _select_option(hass: HomeAssistant, option: str) -> asyncio.Task:
    return hass.async_create_task(
        hass.services.async_call(
            "select",
            "select_option",
            {ATTR_ENTITY_ID: _select_id(hass), "option": option},
            blocking=True,
        )
    )


@pytest.mark.usefixtures("setup")
async def test_old_app_registers_without_wake_words(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """An app without wake words still registers; the select stays unavailable."""
    _client, result = await _register(hass, hass_ws_client)

    assert result["success"]
    assert hass.states.get(_select_id(hass)).state == STATE_UNAVAILABLE
    config = _satellite(hass).async_get_configuration()
    assert config.available_wake_words == []
    assert config.active_wake_words == []


async def test_reported_wake_words(hass: HomeAssistant, panel: Any) -> None:
    """The satellite configuration and the select show the reported models."""
    config = _satellite(hass).async_get_configuration()
    assert [
        (w.id, w.wake_word, w.trained_languages) for w in config.available_wake_words
    ] == [
        ("hey_smarty", "Hey Smarty", ["de", "en"]),
        ("smart_touch", "Smart Touch", ["de", "en"]),
    ]
    assert config.active_wake_words == ["smart_touch"]
    assert config.max_active_wake_words == 1

    state = hass.states.get(_select_id(hass))
    assert state.state == "smart_touch"
    assert state.attributes["options"] == ["hey_smarty", "smart_touch"]
    assert state.name == "Touch Wake word"
    entry = er.async_get(hass).async_get(_select_id(hass))
    assert entry.entity_category is EntityCategory.CONFIG


async def test_selecting_activates_on_the_panel(
    hass: HomeAssistant, panel: Any
) -> None:
    """Selecting sends set_wake_words and follows the panel's confirmation."""
    call = _select_option(hass, "hey_smarty")

    request = await _receive(panel, "habitron/set_wake_words")
    assert request["payload"] == {"active_wake_words": ["hey_smarty"]}
    assert not call.done()
    await panel.send_json_auto_id(
        {"type": "habitron/wake_words", **REPORT, "active_wake_words": ["hey_smarty"]}
    )
    await call

    assert hass.states.get(_select_id(hass)).state == "hey_smarty"
    assert _satellite(hass).async_get_configuration().active_wake_words == [
        "hey_smarty"
    ]


async def test_unconfirmed_selection_raises(hass: HomeAssistant, panel: Any) -> None:
    """A panel that does not confirm in time fails the selection."""
    with (
        patch.object(assist_satellite, "WAKE_WORD_TIMEOUT", 0.05),
        pytest.raises(HomeAssistantError) as err,
    ):
        await _select_option(hass, "hey_smarty")
    assert err.value.translation_key == "wake_word_not_confirmed"
    assert hass.states.get(_select_id(hass)).state == "smart_touch"


async def test_refused_selection_raises(hass: HomeAssistant, panel: Any) -> None:
    """A panel that reports its unchanged state fails the selection."""
    call = _select_option(hass, "hey_smarty")
    await _receive(panel, "habitron/set_wake_words")
    await panel.send_json_auto_id({"type": "habitron/wake_words", **REPORT})

    with pytest.raises(HomeAssistantError) as err:
        await call
    assert err.value.translation_key == "wake_word_rejected"


async def test_change_on_the_panel_updates_ha(hass: HomeAssistant, panel: Any) -> None:
    """A selection made on the panel shows up in the select and configuration."""
    await panel.send_json_auto_id(
        {"type": "habitron/wake_words", **REPORT, "active_wake_words": ["hey_smarty"]}
    )
    assert (await panel.receive_json())["success"]

    assert hass.states.get(_select_id(hass)).state == "hey_smarty"
    assert _satellite(hass).async_get_configuration().active_wake_words == [
        "hey_smarty"
    ]


@pytest.mark.usefixtures("setup")
async def test_unknown_fields_are_tolerated(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Extra fields, also inside a wake word, do not break the registration."""
    words = [{**WAKE_WORDS[0], "sensitivity": 0.5}]
    _client, result = await _register(
        hass,
        hass_ws_client,
        wake_words=words,
        active_wake_words=["hey_smarty"],
        future_field=True,
    )

    assert result["success"]
    config = _satellite(hass).async_get_configuration()
    assert [w.id for w in config.available_wake_words] == ["hey_smarty"]


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param(
            {"wake_words": [{"name": "No id"}], "active_wake_words": []}, id="no-id"
        ),
        pytest.param({"active_wake_words": ["smart_touch"]}, id="active-alone"),
        pytest.param({**REPORT, "max_active_wake_words": -1}, id="negative-max"),
    ],
)
@pytest.mark.usefixtures("setup")
async def test_invalid_wake_words_are_refused(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, fields: dict[str, Any]
) -> None:
    """Malformed wake word fields are refused and store nothing."""
    _client, result = await _register(hass, hass_ws_client, **fields)

    assert result["error"]["code"] == "invalid_format"
    assert _satellite(hass).async_get_configuration().available_wake_words == []


@pytest.mark.usefixtures("panel")
async def test_wake_words_need_the_registered_connection(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Another connection cannot change a panel's wake words."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "habitron/wake_words", **REPORT, "active_wake_words": ["hey_smarty"]}
    )

    assert (await client.receive_json())["error"]["code"] == "unregistered"
    assert hass.states.get(_select_id(hass)).state == "smart_touch"
