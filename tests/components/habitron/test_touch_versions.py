"""Versions of an SC Touch panel: module firmware and Touch app."""

import base64
from collections import deque
from collections.abc import Awaitable, Callable
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from habitron_client import Router, SmartController, async_build_system
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.habitron.const import DOMAIN
from custom_components.habitron.update import SCTouchAppUpdate
from custom_components.habitron.ws_provider.handlers import register_handlers
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

RealSetup = Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]]
_RECORDING = Path(__file__).parent / "fixtures" / "anon_recording.json"
TOUCH_FIRMWARE = "SCT V6.0 03 06/2026"


class _Replay:
    """Answer the system build from the recorded hub responses."""

    def __init__(self, recording: dict[str, Any]) -> None:
        self._queues: dict[str, deque[dict[str, Any]]] = {}
        for call in recording["calls"]:
            self._queues.setdefault(call["method"], deque()).append(call)
        self._last: dict[str, dict[str, Any]] = {}

    def __getattr__(self, name: str) -> Any:
        async def _replay(*args: Any, **kwargs: Any) -> Any:
            if queue := self._queues.get(name):
                self._last[name] = queue.popleft()
            entry = self._last[name]
            payload = base64.b64decode(entry["bytes_b64"])
            return (payload, entry["crc"]) if entry["kind"] == "bytes_crc" else payload

        return _replay


async def _recorded_router() -> Router:
    recording = json.loads(_RECORDING.read_text(encoding="utf-8"))
    return await async_build_system(_Replay(recording), b_uid=recording["b_uid"])


def _touch(router: Router) -> SmartController:
    return next(
        module
        for module in router.modules
        if isinstance(module, SmartController)
        and module.mod_type == "Smart Controller Touch"
    )


async def _setup(
    hass: HomeAssistant, real_setup: RealSetup, firmware: bytes = b""
) -> tuple[SmartController, AsyncMock]:
    """Set up the recorded installation; the hub answers firmware reads."""
    router = await _recorded_router()
    _entry, client = await real_setup(router)
    client.handle_firmware = AsyncMock(return_value=(firmware, 7))
    module = _touch(router)
    await _firmware_entity(hass, module).coordinator.async_refresh()
    await hass.async_block_till_done()
    return module, client


def _firmware_entity(hass: HomeAssistant, module: SmartController) -> Any:
    entity_id = _entity_id(hass, f"{module.uid}_firmware_update")
    return hass.data["entity_components"]["update"].get_entity(entity_id)


@pytest.fixture
async def touch(hass: HomeAssistant, real_setup: RealSetup) -> SmartController:
    """Set up the recorded installation and return its SC Touch module."""
    module, _client = await _setup(hass, real_setup)
    register_handlers(hass)
    return module


def _entity_id(hass: HomeAssistant, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("update", DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


async def test_recorded_touch_reports_its_firmware(touch: SmartController) -> None:
    """The bus reports the touch controller firmware in the settings block."""
    assert touch.sw_version == TOUCH_FIRMWARE
    assert touch.stream_name == "xxxx_10"


async def test_firmware_without_hub_file_is_up_to_date(
    hass: HomeAssistant, touch: SmartController
) -> None:
    """Without a newer file on the hub the firmware shows its version, not unknown."""
    state = hass.states.get(_entity_id(hass, f"{touch.uid}_firmware_update"))
    assert state.state == STATE_OFF
    assert state.attributes["installed_version"] == TOUCH_FIRMWARE
    assert state.attributes["latest_version"] == TOUCH_FIRMWARE


async def test_firmware_offers_a_newer_hub_file(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A newer firmware file on the hub shows as an update."""
    module, _client = await _setup(
        hass, real_setup, f"{TOUCH_FIRMWARE}\nSCT V6.1 01 09/2026".encode()
    )

    await _firmware_entity(hass, module).coordinator.async_read_target(module)
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id(hass, f"{module.uid}_firmware_update"))
    assert state.state == STATE_ON
    assert state.attributes["latest_version"] == "SCT V6.1 01 09/2026"


async def test_app_version_shows_when_the_panel_registers(
    hass: HomeAssistant, touch: SmartController, hass_ws_client: WebSocketGenerator
) -> None:
    """The panel's app version shows right away, without waiting for the poll."""
    entity_id = _entity_id(hass, f"{touch.uid}_app_update")
    assert hass.states.get(entity_id).state == STATE_UNKNOWN

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "habitron/register_stream",
            "stream_name": "xxxx_10",
            "version": "1.5.2",
        }
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert touch.client_version == "1.5.2"
    assert state.state == STATE_OFF
    assert state.attributes["installed_version"] == "1.5.2"
    assert state.attributes["latest_version"] == "1.5.2"


async def _register(hass: HomeAssistant, client: Any, version: str) -> None:
    await client.send_json_auto_id(
        {
            "type": "habitron/register_stream",
            "stream_name": "xxxx_10",
            "version": version,
        }
    )
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()


async def test_registering_panel_searches_the_apks(
    hass: HomeAssistant, touch: SmartController, hass_ws_client: WebSocketGenerator
) -> None:
    """A panel that registers sees an APK copied since the last poll at once."""
    entity_id = _entity_id(hass, f"{touch.uid}_app_update")
    with patch.object(
        SCTouchAppUpdate,
        "scan_firmware_dirs_blocking",
        return_value=("1.5.3", "sctouch_v1.5.3.apk", Path(hass.config.path())),
    ) as scan:
        client = await hass_ws_client(hass)
        await _register(hass, client, "1.5.2")
        await _register(hass, client, "1.5.2")
        await client.send_json_auto_id(
            {"type": "habitron/report_state", "payload": {"version": "1.5.2"}}
        )
        assert (await client.receive_json())["success"]
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert scan.call_count == 1
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "1.5.2"
    assert state.attributes["latest_version"] == "1.5.3"


async def test_app_offers_a_newer_apk(
    hass: HomeAssistant, touch: SmartController
) -> None:
    """A newer APK in the firmware directory shows as an app update."""
    touch.client_version = "1.5.2"
    entity_id = _entity_id(hass, f"{touch.uid}_app_update")
    assert await async_setup_component(hass, "homeassistant", {})

    with patch.object(
        SCTouchAppUpdate,
        "scan_firmware_dirs_blocking",
        return_value=("1.6.0", "sctouch_1.6.0.apk", Path(hass.config.path())),
    ):
        await hass.services.async_call(
            "homeassistant", "update_entity", {"entity_id": entity_id}, blocking=True
        )

    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes["installed_version"] == "1.5.2"
    assert state.attributes["latest_version"] == "1.6.0"
