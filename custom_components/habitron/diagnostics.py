"""Diagnostics support for the Habitron integration."""

from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .const import CONF_ENTRY_TYPE, ENTRY_TYPE_SEA, KEY_PAIRING, KEY_TOKEN
from .coordinator import HabitronConfigEntry
from .sea import SeaCoordinator
from .smart_training import async_get_training

REDACT_KEYS = {
    CONF_TOKEN,
    KEY_TOKEN,
    KEY_PAIRING,
    "mac",
    "lan mac",
    "serial",
}


def _scrub_uid(data: Any, uid: str) -> Any:
    """Redact the hub uid (its LAN MAC) where router and module ids embed it."""
    if isinstance(data, str):
        return data.replace(uid, REDACTED)
    if isinstance(data, dict):
        return {key: _scrub_uid(value, uid) for key, value in data.items()}
    if isinstance(data, list):
        return [_scrub_uid(value, uid) for value in data]
    return data


def _module_summary(module: Any) -> dict[str, Any]:
    """Return a JSON-friendly snapshot of a single Habitron module."""
    return {
        "uid": getattr(module, "uid", None),
        "name": getattr(module, "name", None),
        "type": (
            module.typ.hex()
            if isinstance(getattr(module, "typ", None), bytes)
            else None
        ),
        "mod_type": getattr(module, "mod_type", None),
        "addr": getattr(module, "addr", None),
        "group": getattr(module, "group", None),
        "sw_version": getattr(module, "sw_version", None),
        "input_count": len(getattr(module, "inputs", []) or []),
        "output_count": len(getattr(module, "outputs", []) or []),
        "sensor_count": len(getattr(module, "sensors", []) or []),
        "led_count": len(getattr(module, "leds", []) or []),
        # A list, so duplicate ids stay visible.
        "stored_messages": [
            f"{msg.nmbr}: {msg.name}" for msg in getattr(module, "messages", []) or []
        ],
    }


def _sea_diagnostics(entry: HabitronConfigEntry) -> dict[str, Any]:
    """Return diagnostics of the Smart Energy Agent entry."""
    sea: SeaCoordinator = entry.runtime_data  # type: ignore[assignment]
    return {
        "config_entry": async_redact_data(dict(entry.data), REDACT_KEYS),
        "info": sea.info,
        "connected": sea.last_update_success,
        "values": sea.data,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: HabitronConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for the given Habitron config entry."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
        return _sea_diagnostics(entry)
    coordinator = entry.runtime_data
    router = coordinator.router

    data = {
        "config_entry": {
            "data": async_redact_data(dict(entry.data), REDACT_KEYS),
            "options": async_redact_data(dict(entry.options), REDACT_KEYS),
            # The unique id and the hub uid are the hub's LAN MAC.
            "unique_id": REDACTED,
            "title": entry.title,
        },
        "hub": {
            "uid": REDACTED,
            "version": coordinator.smhub_version,
            "type": coordinator.smhub_type,
            "host": coordinator.host,
            "addon_slug": coordinator.addon_slug,
        },
        "router": {
            "uid": router.uid,
            "name": router.name,
            "version": router.version,
            "sys_ok": router.sys_ok,
            "module_count": len(router.modules),
            "area_count": len(router.areas),
            "max_group": router.max_group,
        },
        "coordinator": {
            "update_interval_seconds": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval is not None
                else None
            ),
            "last_update_success": coordinator.last_update_success,
            "always_update": coordinator.always_update,
        },
        "modules": [_module_summary(m) for m in router.modules],
    }
    if coordinator.is_addon:
        training = await async_get_training(hass)
        data["smart_training"] = {
            "app": async_redact_data(training.hub_info or {}, {"key"}),
            "removed": training.removed,
            "stopped_by_user": training.stopped_by_user,
            "devices": training.devices,
        }
    return _scrub_uid(data, coordinator.uid) if coordinator.uid else data


async def async_get_device_diagnostics(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    device: DeviceEntry,
) -> dict[str, Any]:
    """Return diagnostics for a single Habitron device (module or hub)."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
        return _sea_diagnostics(entry)
    coordinator = entry.runtime_data
    router = coordinator.router

    # Map the device's domain identifier back to a Habitron uid.
    target_uid: str | None = next(
        (
            identifier[1]
            for identifier in device.identifiers
            if identifier[0] == "habitron"
        ),
        None,
    )

    target: dict[str, Any] | None = None
    if target_uid == coordinator.uid:
        target_uid = REDACTED
        target = {
            "kind": "hub",
            "summary": {"uid": REDACTED, "name": coordinator.smhub_name},
        }
    elif target_uid == router.uid:
        target = {"kind": "router", "summary": {"uid": router.uid, "name": router.name}}
    else:
        for module in router.modules:
            if getattr(module, "uid", None) == target_uid:
                target = {"kind": "module", "summary": _module_summary(module)}
                break

    data = {
        "device_identifier": target_uid,
        "device_name": device.name,
        "device_model": device.model,
        "device_sw_version": device.sw_version,
        "target": target,
    }
    return _scrub_uid(data, coordinator.uid) if coordinator.uid else data
