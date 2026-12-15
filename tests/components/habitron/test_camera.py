"""Tests for the Habitron camera platform."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

from habitron_client import Router, SmartController
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.habitron.camera import HbtnCam, async_setup_entry
from custom_components.habitron.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

TOUCH = "Smart Controller Touch"


def _make_touch_module(uid: str = "MOD-T", stream: str = "touch_1") -> MagicMock:
    mod = MagicMock()
    mod.uid = uid
    mod.name = "Touch 1"
    mod.mod_type = "Smart Controller Touch"
    mod.typ = b"\x01\x04"
    mod.stream_name = stream
    return mod


def _make_provider() -> MagicMock:
    provider = MagicMock()
    provider.async_take_snapshot = AsyncMock(return_value=b"jpeg-bytes")
    provider.async_handle_async_webrtc_offer = AsyncMock()
    provider.async_on_webrtc_candidate = AsyncMock()
    return provider


def test_hbtn_cam_unique_id_and_device_info() -> None:
    """HbtnCam exposes module-scoped unique id and device identifier."""
    mod = _make_touch_module()
    cam = HbtnCam(mod, 0, _make_provider())
    assert cam.unique_id == "MOD-T_camera"
    assert ("habitron", "MOD-T") in cam._attr_device_info.identifiers
    assert cam.translation_key == "camera"
    assert cam.has_entity_name is True


async def test_hbtn_cam_stream_source_returns_habitron_uri() -> None:
    """``stream_source`` returns the habitron:// URL for the stream name."""
    mod = _make_touch_module()
    cam = HbtnCam(mod, 0, _make_provider())
    assert await cam.stream_source() == "habitron://touch_1"


async def test_hbtn_cam_async_camera_image_returns_snapshot() -> None:
    """``async_camera_image`` forwards to the provider's snapshot helper."""
    mod = _make_touch_module()
    provider = _make_provider()
    cam = HbtnCam(mod, 0, provider)
    img = await cam.async_camera_image()
    assert img == b"jpeg-bytes"
    provider.async_take_snapshot.assert_awaited_with(stream_name="touch_1")


async def test_hbtn_cam_async_camera_image_returns_none_when_off() -> None:
    """When the camera is off, ``async_camera_image`` returns None without calling."""
    mod = _make_touch_module()
    provider = _make_provider()
    cam = HbtnCam(mod, 0, provider)
    cam._attr_is_on = False
    img = await cam.async_camera_image()
    assert img is None
    provider.async_take_snapshot.assert_not_awaited()


async def test_hbtn_cam_async_camera_image_propagates_provider_error() -> None:
    """Provider failures propagate so HA can surface them to the user."""
    mod = _make_touch_module()
    provider = _make_provider()
    provider.async_take_snapshot = AsyncMock(side_effect=RuntimeError("boom"))
    cam = HbtnCam(mod, 0, provider)
    with pytest.raises(RuntimeError, match="boom"):
        await cam.async_camera_image()


async def test_hbtn_cam_async_turn_on_sets_state() -> None:
    """async_turn_on flips _attr_is_on and writes the state."""
    mod = _make_touch_module()
    cam = HbtnCam(mod, 0, _make_provider())
    cam._attr_is_on = False
    cam.async_write_ha_state = MagicMock()
    await cam.async_turn_on()
    assert cam._attr_is_on is True
    cam.async_write_ha_state.assert_called()


async def test_hbtn_cam_async_turn_off_sets_state() -> None:
    """async_turn_off flips _attr_is_on and writes the state."""
    mod = _make_touch_module()
    cam = HbtnCam(mod, 0, _make_provider())
    cam.async_write_ha_state = MagicMock()
    await cam.async_turn_off()
    assert cam._attr_is_on is False
    cam.async_write_ha_state.assert_called()


async def test_hbtn_cam_handle_webrtc_offer_forwards_to_provider() -> None:
    """A WebRTC offer is forwarded to the provider with all positional args."""
    mod = _make_touch_module()
    provider = _make_provider()
    cam = HbtnCam(mod, 0, provider)
    send_message = MagicMock()
    await cam.async_handle_async_webrtc_offer("sdp", "sess-1", send_message)
    provider.async_handle_async_webrtc_offer.assert_awaited_with(
        camera=cam,
        offer_sdp="sdp",
        session_id="sess-1",
        send_message=send_message,
    )


async def test_hbtn_cam_handle_webrtc_offer_raises_when_off() -> None:
    """A WebRTC offer on an off camera raises a translated error."""
    mod = _make_touch_module()
    cam = HbtnCam(mod, 0, _make_provider())
    cam._attr_is_on = False
    with pytest.raises(HomeAssistantError) as err:
        await cam.async_handle_async_webrtc_offer("sdp", "sess-1", MagicMock())
    assert err.value.translation_key == "camera_off"


def test_hbtn_cam_close_session_releases_provider_state() -> None:
    """Closing a WebRTC session frees the provider's session state."""
    provider = _make_provider()
    cam = HbtnCam(_make_touch_module(), 0, provider)
    cam.close_webrtc_session("sess-1")
    provider.async_close_session.assert_called_once_with("sess-1")


def test_hbtn_cam_available_follows_panel_connection() -> None:
    """The camera is only available while its panel is connected."""
    provider = _make_provider()
    provider.active_ws_connections = {}
    cam = HbtnCam(_make_touch_module(), 0, provider)
    assert cam.available is False
    provider.active_ws_connections["touch_1"] = MagicMock()
    assert cam.available is True


async def test_hbtn_cam_async_on_webrtc_candidate_forwards() -> None:
    """ICE candidates are forwarded to the provider."""
    mod = _make_touch_module()
    provider = _make_provider()
    cam = HbtnCam(mod, 0, provider)
    candidate = MagicMock()
    await cam.async_on_webrtc_candidate("sess-1", candidate)
    provider.async_on_webrtc_candidate.assert_awaited_with("sess-1", candidate)


async def test_async_setup_entry_adds_camera_for_touch_module(
    hass: HomeAssistant,
) -> None:
    """async_setup_entry adds one HbtnCam per Smart Controller Touch."""
    touch = _make_touch_module()
    other = MagicMock()
    other.mod_type = "Smart Controller XL-2"
    other.typ = b"\x01\x02"
    coordinator = MagicMock()
    coordinator.router.modules = [touch, other]
    coordinator.ws_provider = _make_provider()

    entry = MagicMock()
    entry.runtime_data = coordinator

    added: list = []
    await async_setup_entry(hass, entry, added.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry
    assert len(added) == 1
    assert isinstance(added[0], HbtnCam)


async def test_async_setup_entry_short_circuits_without_provider(
    hass: HomeAssistant,
) -> None:
    """Without a WebRTC provider, async_setup_entry logs and returns."""
    touch = _make_touch_module()
    coordinator = MagicMock()
    coordinator.router.modules = [touch]
    coordinator.ws_provider = None

    entry = MagicMock()
    entry.runtime_data = coordinator

    added: list = []
    await async_setup_entry(hass, entry, added.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry
    assert added == []


async def test_async_setup_entry_logs_when_no_touch_modules(
    hass: HomeAssistant,
) -> None:
    """When no Touch modules are present, no entities are added."""
    other = MagicMock()
    other.mod_type = "Smart Out R"
    other.typ = b"\x0a\x01"
    coordinator = MagicMock()
    coordinator.router.modules = [other]
    coordinator.ws_provider = _make_provider()

    entry = MagicMock()
    entry.runtime_data = coordinator

    added: list = []
    await async_setup_entry(hass, entry, added.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry
    assert added == []


@pytest.mark.parametrize(
    ("domain", "unique_id"),
    [
        ("camera", "MOD-T_camera"),
        ("media_player", "MOD-T_media_player"),
        ("assist_satellite", "MOD-T_assist_satellite"),
    ],
)
async def test_panel_entities_follow_the_client_connection(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
    domain: str,
    unique_id: str,
) -> None:
    """Panel entities are unavailable while the panel client is not connected."""
    touch = SmartController(
        uid="MOD-T", addr=4, typ=b"\x01\x04", name="Touch", mod_type=TOUCH
    )
    router = Router(uid="rt_1")
    router.modules = [touch]
    entry, _client = await real_setup(router)
    provider = entry.runtime_data.ws_provider
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    provider.async_set_connection(touch.stream_name, MagicMock())
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE

    provider.async_set_connection(touch.stream_name, None)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
