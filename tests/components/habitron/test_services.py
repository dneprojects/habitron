"""Tests for the Habitron domain services (habitron_client v2 model)."""

from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import HabitronTimeoutError, Module, Router
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry, MockUser

from custom_components.habitron.const import DOMAIN
from custom_components.habitron.coordinator import HbtnCoordinator
from custom_components.habitron.services import (
    _async_dispatch_sc_command_for_device,
    _async_sc_system_command,
    _async_update_entity,
)
from custom_components.habitron.ws_provider import HabitronWebRTCProvider
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from .const import MOCK_HOST


def _hub(host: str = "1.2.3.4") -> MagicMock:
    hub = MagicMock()
    hub.host = host
    hub.reported_ip = host
    hub._host_conf = host
    hub.client = AsyncMock()
    # ``update_entity`` is the coordinator's own now, not a transport call.
    hub.update_entity = AsyncMock()
    # The real matcher, bound to the stub: a MagicMock would claim every event.
    hub.owns_event_from = partial(HbtnCoordinator.owns_event_from, hub)
    hub.router = Router(uid="rt_1")
    hub.ws_provider = None
    return hub


def _hass(entries: list) -> MagicMock:
    hass = MagicMock()
    hass.config_entries.async_loaded_entries = MagicMock(return_value=entries)
    return hass


def _entry(hub: MagicMock) -> MagicMock:
    entry = MagicMock()
    entry.runtime_data = hub
    return entry


def _call(hass: MagicMock, data: dict) -> MagicMock:
    call = MagicMock()
    call.hass = hass
    call.data = data
    return call


_HUB_ACTIONS = ("hub_restart", "hub_reboot", "mod_restart", "rtr_restart")
_UPDATE_ENTITY_DATA = {
    "hub_uid": MOCK_HOST,
    "mod_nmbr": 2,
    "evnt_type": 1,
    "evnt_arg1": 3,
    "evnt_arg2": 1,
}


@pytest.mark.parametrize(
    ("service", "data", "method", "args"),
    [
        pytest.param("hub_restart", {}, "hub_restart", (), id="hub_restart"),
        pytest.param("hub_reboot", {}, "hub_reboot", (), id="hub_reboot"),
        pytest.param("mod_restart", {}, "module_restart", (0xFF,), id="all_modules"),
        pytest.param(
            "mod_restart", {"mod_nmbr": 5}, "module_restart", (5,), id="one_module"
        ),
        pytest.param("rtr_restart", {}, "module_restart", (0,), id="router"),
    ],
)
async def test_hub_actions_reach_the_bus(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
    service: str,
    data: dict[str, Any],
    method: str,
    args: tuple[int, ...],
) -> None:
    """A hub action sends its command to the single loaded hub."""
    _entry, client = await real_setup(Router(uid="rt_1"))

    await hass.services.async_call(DOMAIN, service, data, blocking=True)

    getattr(client, method).assert_awaited_once_with(*args)


@pytest.mark.parametrize(
    ("service", "data"),
    [
        pytest.param("mod_restart", {"mod_nmbr": 0}, id="module_zero"),
        pytest.param("mod_restart", {"mod_nmbr": 65}, id="module_65"),
        pytest.param(
            "sc_system_command",
            {"target_device": "x", "command": "format_disk"},
            id="unknown_command",
        ),
    ],
)
async def test_invalid_action_data_is_rejected(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
    service: str,
    data: dict[str, Any],
) -> None:
    """The schemas refuse bus addresses and commands that do not exist."""
    _entry, client = await real_setup(Router(uid="rt_1"))

    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(DOMAIN, service, data, blocking=True)
    client.module_restart.assert_not_awaited()


@pytest.mark.parametrize(
    ("service", "data"),
    [
        *((service, {}) for service in _HUB_ACTIONS),
        ("update_entity", _UPDATE_ENTITY_DATA),
        ("sc_system_command", {"target_device": "x"}),
    ],
)
async def test_actions_require_an_admin(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
    hass_read_only_user: MockUser,
    service: str,
    data: dict[str, Any],
) -> None:
    """A non-admin user cannot act on the bus."""
    _entry, client = await real_setup(Router(uid="rt_1"))

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            data,
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    client.hub_restart.assert_not_awaited()
    client.module_restart.assert_not_awaited()


async def test_library_errors_are_translated(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """A failing bus command raises a translated error."""
    _entry, client = await real_setup(Router(uid="rt_1"))
    client.hub_reboot.side_effect = HabitronTimeoutError("no answer")

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "hub_reboot", {}, blocking=True)

    assert err.value.translation_key == "command_failed"
    assert err.value.translation_placeholders == {"error": "no answer"}


@pytest.mark.usefixtures("setup_homeassistant")
async def test_actions_exist_without_a_loaded_hub(hass: HomeAssistant) -> None:
    """The actions are registered at startup; without a hub they say so."""
    assert await async_setup_component(hass, DOMAIN, {})

    assert set(hass.services.async_services_for_domain(DOMAIN)) == {
        *_HUB_ACTIONS,
        "update_entity",
        "sc_system_command",
    }
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "hub_restart", {}, blocking=True)
    assert err.value.translation_key == "no_hub_loaded"


async def test_actions_stay_after_the_last_hub_unloads(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """Unloading the last hub keeps the actions registered."""
    entry, _client = await real_setup(Router(uid="rt_1"))

    assert await hass.config_entries.async_unload(entry.entry_id)

    assert hass.services.has_service(DOMAIN, "hub_restart")


async def test_update_entity_matches_host() -> None:
    """The event is forwarded to the hub whose host matches."""
    hub = _hub(host="10.0.0.5")
    hass = _hass([_entry(hub)])
    data = {
        "hub_uid": "10.0.0.5",
        "mod_nmbr": 2,
        "evnt_type": 1,
        "evnt_arg1": 3,
        "evnt_arg2": 1,
    }
    await _async_update_entity(_call(hass, data))
    hub.update_entity.assert_awaited_with("10.0.0.5", 2, 1, 3, 1, 0, 0, 0)


async def test_update_entity_unknown_host_ignored() -> None:
    """An unknown host is ignored (no forwarding, no error)."""
    hub = _hub(host="10.0.0.5")
    hass = _hass([_entry(hub)])
    data = {
        "hub_uid": "9.9.9.9",
        "mod_nmbr": 2,
        "evnt_type": 1,
        "evnt_arg1": 3,
        "evnt_arg2": 1,
    }
    await _async_update_entity(_call(hass, data))
    hub.update_entity.assert_not_awaited()


# ---------------------------------------------------------------------------
# sc_system_command dispatch
# ---------------------------------------------------------------------------


def _touch_hub() -> MagicMock:
    hub = _hub()
    module = Module(uid="MOD-T", addr=4, typ=b"\x01\x04", name="Touch")
    module.stream_name = "touch_1"
    hub.router.modules = [module]
    hub.ws_provider = MagicMock()
    hub.ws_provider.async_send_system_command = AsyncMock()
    return hub


def _device(identifiers: set) -> MagicMock:
    device = MagicMock()
    device.identifiers = identifiers
    return device


async def test_dispatch_sc_command_to_touch_module() -> None:
    """A Touch module device is dispatched the system command."""
    hub = _touch_hub()
    device = _device({(DOMAIN, "MOD-T")})
    ok = await _async_dispatch_sc_command_for_device(
        device.identifiers, [hub], "restart", None
    )
    assert ok is True
    hub.ws_provider.async_send_system_command.assert_awaited_with(
        "touch_1", "restart", None
    )


async def test_dispatch_sc_command_no_match() -> None:
    """A device with no matching module returns False."""
    hub = _touch_hub()
    device = _device({(DOMAIN, "OTHER")})
    ok = await _async_dispatch_sc_command_for_device(
        device.identifiers, [hub], "restart", None
    )
    assert ok is False


async def test_dispatch_sc_command_ws_provider_missing() -> None:
    """A matching module without a ws provider raises."""
    hub = _touch_hub()
    hub.ws_provider = None
    device = _device({(DOMAIN, "MOD-T")})
    with pytest.raises(ServiceValidationError):
        await _async_dispatch_sc_command_for_device(
            device.identifiers, [hub], "restart", None
        )


async def test_sc_system_command_no_target_devices() -> None:
    """An empty target list raises a ServiceValidationError."""
    hass = _hass([_entry(_touch_hub())])
    with pytest.raises(ServiceValidationError):
        await _async_sc_system_command(_call(hass, {"target_device": []}))


# ---------------------------------------------------------------------------
# sc_system_command — public surface (full config-entry setup + service call)
# ---------------------------------------------------------------------------


async def test_sc_system_command_service_dispatches_to_touch_module(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """Calling the ``sc_system_command`` service reaches the Touch ws provider.

    Drives the public path: full config-entry setup builds a router with a
    Touch module (registered as a device), then a real ``hass.services.async_call``
    resolves that device and forwards the command to the module's ws provider.
    """
    module = Module(uid="MOD-T", addr=4, typ=b"\x01\x04", name="Touch")
    module.stream_name = "touch_1"
    router = Router(uid="rt_1")
    router.modules = [module]

    entry, _client = await real_setup(router)

    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "MOD-T"), entry.entry_id
    )
    assert device is not None

    with patch.object(
        HabitronWebRTCProvider, "async_send_system_command", new=AsyncMock()
    ) as mock_send:
        await hass.services.async_call(
            DOMAIN,
            "sc_system_command",
            {"target_device": device.id, "command": "restart"},
            blocking=True,
        )

    mock_send.assert_awaited_once_with("touch_1", "restart", None)


async def test_sc_system_command_fails_for_unknown_device(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """A device name instead of a device ID fails instead of doing nothing."""
    await real_setup(Router(uid="rt_1"))

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "sc_system_command",
            {"target_device": "DNs A17", "command": "restart"},
            blocking=True,
        )

    assert exc_info.value.translation_key == "unknown_device"
    assert exc_info.value.translation_placeholders == {"device": "DNs A17"}


async def test_sc_system_command_fails_for_disconnected_panel(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """A Touch module whose panel is not connected fails instead of doing nothing."""
    module = Module(uid="MOD-T", addr=4, typ=b"\x01\x04", name="Touch")
    module.stream_name = "touch_1"
    router = Router(uid="rt_1")
    router.modules = [module]
    entry, _client = await real_setup(router)
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "MOD-T"), entry.entry_id
    )
    assert device is not None

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            "sc_system_command",
            {"target_device": device.id, "command": "restart"},
            blocking=True,
        )

    assert exc_info.value.translation_key == "panel_not_connected"
    assert exc_info.value.translation_placeholders == {"panel": "Touch"}
