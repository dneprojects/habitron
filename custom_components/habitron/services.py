"""Service registration for the Habitron integration."""

from collections.abc import Callable, Coroutine
from functools import wraps
import logging
from typing import TYPE_CHECKING, Any

from habitron_client import HabitronError
import probatio

from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service import (
    async_extract_config_entry_ids,
    async_register_admin_service,
)
from homeassistant.util.hass_dict import HassKey

from .const import (
    DOMAIN,
    EVNT_ARG1,
    EVNT_ARG2,
    EVNT_ARG3,
    EVNT_ARG4,
    EVNT_ARG5,
    EVNT_TYPE,
    FILE_MOD_NMBR,
    HUB_UID,
    KEY_TOKEN,
    MOD_NMBR,
    RESTART_ALL,
    RESTART_KEY_NMBR,
    ROUTER_NMBR,
)
from .coordinator import hub_entries

if TYPE_CHECKING:
    from .coordinator import HbtnCoordinator

_LOGGER = logging.getLogger(__name__)

SERVICE_HUB_RESTART = "hub_restart"
SERVICE_HUB_REBOOT = "hub_reboot"
SERVICE_MOD_RESTART = "mod_restart"
SERVICE_RTR_RESTART = "rtr_restart"
SERVICE_UPDATE_ENTITY = "update_entity"
SERVICE_SC_SYSTEM_COMMAND = "sc_system_command"

# Hub-acting services pick the hub via a Habitron device. The device is
# optional: with a single configured hub it is inferred, so existing single-hub
# automations keep working without a target.
_HUB_TARGET_SCHEMA = probatio.Schema({probatio.Optional(ATTR_DEVICE_ID): str})
_MOD_RESTART_SCHEMA = probatio.Schema(
    {
        probatio.Optional(ATTR_DEVICE_ID): str,
        # A module address 1..64, or RESTART_ALL for every module.
        probatio.Optional(RESTART_KEY_NMBR, default=RESTART_ALL): probatio.Any(
            probatio.All(int, probatio.Range(min=1, max=64)), RESTART_ALL
        ),
    }
)
_MOD_FILE_SCHEMA = probatio.Schema(
    {
        probatio.Optional(ATTR_DEVICE_ID): str,
        probatio.Required(FILE_MOD_NMBR, default=1): probatio.All(
            int, probatio.Range(min=1, max=64)
        ),
    }
)
_UPDATE_ENTITY_SCHEMA = probatio.Schema(
    {
        probatio.Required(HUB_UID): str,
        probatio.Required(ROUTER_NMBR, default=1): int,
        probatio.Required(MOD_NMBR): int,
        probatio.Required(EVNT_TYPE): int,
        probatio.Required(EVNT_ARG1): int,
        probatio.Required(EVNT_ARG2): int,
        probatio.Optional(EVNT_ARG3): int,
        probatio.Optional(EVNT_ARG4): int,
        probatio.Optional(EVNT_ARG5): int,
    }
)
_SC_SYSTEM_COMMAND_SCHEMA = probatio.Schema(
    {
        probatio.Required("target_device"): probatio.Any(str, list),
        probatio.Optional("command", default="restart"): probatio.In(
            ["restart", "factory_reset"]
        ),
        probatio.Optional("new_ip"): str,
    }
)


_ServiceHandler = Callable[[ServiceCall], Coroutine[Any, Any, None]]


def _translate_errors(handler: _ServiceHandler) -> _ServiceHandler:
    """Raise library errors of a service action as a translated error."""

    @wraps(handler)
    async def wrapper(call: ServiceCall) -> None:
        try:
            await handler(call)
        except HabitronError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    return wrapper


async def _targeted_hubs(call: ServiceCall) -> list[HbtnCoordinator]:
    """Return the loaded HbtnCoordinator(s) for the call.

    A hub is selected by targeting any Habitron device (hub, router or module);
    the owning config entry is resolved via the target. When no device is
    targeted and exactly one hub is configured, that single hub is used (the
    common case); with several hubs a target is required. Raises
    ``ServiceValidationError`` when the call does not resolve to a loaded hub.
    """
    loaded = hub_entries(call.hass)
    entry_ids = await async_extract_config_entry_ids(call)
    if entry_ids:
        hubs: list[HbtnCoordinator] = [
            entry.runtime_data for entry in loaded if entry.entry_id in entry_ids
        ]
    elif len(loaded) == 1:
        hubs = [loaded[0].runtime_data]
    else:
        hubs = []
    if not hubs:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_hub_loaded",
        )
    return hubs


@_translate_errors
async def _async_restart_hub(call: ServiceCall) -> None:
    """Trigger a soft restart of the targeted SmartHub(s)."""
    for hub in await _targeted_hubs(call):
        await hub.client.hub_restart()


@_translate_errors
async def _async_reboot_hub(call: ServiceCall) -> None:
    """Trigger a reboot of the targeted SmartHub(s)."""
    for hub in await _targeted_hubs(call):
        await hub.client.hub_reboot()


@_translate_errors
async def _async_restart_module(call: ServiceCall) -> None:
    """Restart one Habitron module, or all of them."""
    mod_nmbr = call.data[RESTART_KEY_NMBR]
    for hub in await _targeted_hubs(call):
        await hub.client.module_restart(mod_nmbr)


@_translate_errors
async def _async_restart_router(call: ServiceCall) -> None:
    """Restart the router of the targeted hub(s)."""
    for hub in await _targeted_hubs(call):
        await hub.client.module_restart(0)


# Hub token -> id of its refresh token, so each token is decoded once.
_TOKEN_REFRESH_IDS: HassKey[dict[str, str]] = HassKey(f"{DOMAIN}_token_refresh_ids")


@callback
def _token_owner_ids(hass: HomeAssistant) -> set[str]:
    """Return the users owning the websocket tokens of the loaded hubs."""
    cache = hass.data.setdefault(_TOKEN_REFRESH_IDS, {})
    owners: set[str] = set()
    for entry in hub_entries(hass):
        if not (token := entry.data.get(KEY_TOKEN)):
            continue
        refresh_token = None
        if refresh_id := cache.get(token):
            refresh_token = hass.auth.async_get_refresh_token(refresh_id)
        if refresh_token is None:
            refresh_token = hass.auth.async_validate_access_token(token)
        if refresh_token is None:
            cache.pop(token, None)
            continue
        cache[token] = refresh_token.id
        owners.add(refresh_token.user.id)
    return owners


async def _async_update_entity_checked(call: ServiceCall) -> None:
    """Run update_entity for an admin or the user owning a hub's token."""
    if user_id := call.context.user_id:
        user = await call.hass.auth.async_get_user(user_id)
        if user is None:
            raise UnknownUser(context=call.context, user_id=user_id)
        if not user.is_admin and user_id not in _token_owner_ids(call.hass):
            raise Unauthorized(context=call.context, user_id=user_id)
    await _async_update_entity(call)


async def _async_update_entity(call: ServiceCall) -> None:
    """Forward an entity-state update event to the matching hub."""
    hub_id: str = call.data[HUB_UID]
    mod_id: int = call.data[MOD_NMBR]
    evnt: int = call.data[EVNT_TYPE]
    arg1: int = call.data[EVNT_ARG1]
    arg2: int = call.data[EVNT_ARG2]
    arg3: int = call.data.get(EVNT_ARG3, 0)
    arg4: int = call.data.get(EVNT_ARG4, 0)
    arg5: int = call.data.get(EVNT_ARG5, 0)
    for entry in hub_entries(call.hass):
        hub: HbtnCoordinator = entry.runtime_data
        if hub.owns_event_from(hub_id):
            await hub.update_entity(hub_id, mod_id, evnt, arg1, arg2, arg3, arg4, arg5)
            return
    # No loaded hub owns this address yet. This is normally a brief startup
    # race (the hub posts an event before its host is resolved); the next poll
    # reconciles state, so drop the event quietly instead of raising an error.
    _LOGGER.debug("No loaded SmartHub matches host %s; ignoring event", hub_id)


async def _async_dispatch_sc_command_for_device(
    identifiers: set[tuple[str, str]],
    hubs: list[HbtnCoordinator],
    command: str,
    new_ip: str | None,
) -> bool:
    """Send a system command to the SC Touch module owning the device.

    Returns True when a matching module was found and dispatched to.
    Walks the device identifiers and tries each loaded hub — works
    with multiple configured SmartHubs.

    Takes the identifiers rather than the ``DeviceEntry`` they came from:
    that is all this needs, and the registry's return type is spelled
    differently across Home Assistant versions (it gained
    ``ChildDeviceEntry``).
    """
    for identifier in identifiers:
        if identifier[0] != DOMAIN:
            continue
        mod_uid = str(identifier[1])
        for hub in hubs:
            module = next((m for m in hub.router.modules if m.uid == mod_uid), None)
            if module is None or getattr(module, "typ", None) != b"\x01\x04":
                continue
            if hub.ws_provider is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="websocket_provider_missing",
                )
            stream_id = getattr(module, "stream_name", None)
            if stream_id is None:
                _LOGGER.warning(
                    "Module %s is missing the stream_name property", module.name
                )
                continue
            await hub.ws_provider.async_send_system_command(stream_id, command, new_ip)
            return True
    return False


async def _async_sc_system_command(call: ServiceCall) -> None:
    """Dispatch a system command (``restart``, IP change …) to SC Touch clients."""
    target_devices = call.data.get("target_device", [])
    command = call.data.get("command", "restart")
    new_ip = call.data.get("new_ip")

    if isinstance(target_devices, str):
        target_devices = [target_devices]
    if not target_devices:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_target_devices",
        )

    dev_reg = dr.async_get(call.hass)
    hubs: list[HbtnCoordinator] = [e.runtime_data for e in hub_entries(call.hass)]
    if not hubs:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_hub_loaded",
        )
    for device_id in target_devices:
        device = dev_reg.async_get(device_id)
        if device is None:
            continue
        dispatched = await _async_dispatch_sc_command_for_device(
            device.identifiers, hubs, command, new_ip
        )
        if not dispatched:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_matching_module",
                translation_placeholders={"device_id": device_id},
            )


_SERVICE_REGISTRY: tuple[tuple[str, _ServiceHandler, probatio.Schema], ...] = (
    (SERVICE_HUB_RESTART, _async_restart_hub, _HUB_TARGET_SCHEMA),
    (SERVICE_HUB_REBOOT, _async_reboot_hub, _HUB_TARGET_SCHEMA),
    (SERVICE_MOD_RESTART, _async_restart_module, _MOD_RESTART_SCHEMA),
    (SERVICE_RTR_RESTART, _async_restart_router, _HUB_TARGET_SCHEMA),
    (
        SERVICE_SC_SYSTEM_COMMAND,
        _async_sc_system_command,
        _SC_SYSTEM_COMMAND_SCHEMA,
    ),
)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the Habitron actions; they act on the bus, so admins only."""
    for name, handler, schema in _SERVICE_REGISTRY:
        async_register_admin_service(hass, DOMAIN, name, handler, schema=schema)
    # The hub posts its bus events with its own token, which need not be an admin's.
    hass.services.async_register(
        DOMAIN,
        SERVICE_UPDATE_ENTITY,
        _async_update_entity_checked,
        schema=_UPDATE_ENTITY_SCHEMA,
    )
