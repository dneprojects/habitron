"""Provide ekey finger device triggers for Habitron integration."""

from typing import Any

import probatio

from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.event import (
    EventStateChangedData,
    async_track_state_change_event,
)
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, EKEY_FINGER_EVENT_TYPES

FINGER_TRIGGER_TYPES = frozenset(EKEY_FINGER_EVENT_TYPES.values())

TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
    {
        probatio.Required("type"): probatio.In(FINGER_TRIGGER_TYPES),
        probatio.Required("entity_id"): cv.entity_id,
    }
)


async def async_get_triggers(
    hass: HomeAssistant, device_id: str
) -> list[dict[str, str]]:
    """List the ekey finger triggers of a Habitron device."""
    return [
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device_id,
            "entity_id": entry.entity_id,
            "type": evt_type,
        }
        for entry in er.async_entries_for_device(er.async_get(hass), device_id)
        if entry.domain == "event"
        for evt_type in (entry.capabilities or {}).get("event_types", [])
        if evt_type in FINGER_TRIGGER_TYPES
    ]


async def async_attach_trigger(
    hass: HomeAssistant,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    """Attach a finger trigger to the event entity's state changes."""
    trigger_type = config["type"]
    entity_id = config["entity_id"]

    @callback
    def filter_event_type_action(event: Event[EventStateChangedData]) -> None:
        """Run the action for each new event of the configured type."""
        new_state = event.data["new_state"]
        old_state = event.data["old_state"]
        # A re-added entity restores its last event; only a new timestamp is a scan.
        if (
            new_state is None
            or old_state is None
            or old_state.state == STATE_UNAVAILABLE
            or new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            or new_state.state == old_state.state
            or new_state.attributes.get("event_type") != trigger_type
        ):
            return
        trigger_data = trigger_info["trigger_data"]
        trigger_payload: dict[str, Any] = {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": config["device_id"],
            "entity_id": entity_id,
            "type": trigger_type,
            "description": f"habitron event {trigger_type}",
            "id": trigger_data["id"],
            "idx": trigger_data["idx"],
        }
        if trigger_data["alias"] is not None:
            trigger_payload["alias"] = trigger_data["alias"]
        hass.async_create_task(
            action({"trigger": trigger_payload}, context=event.context)
        )

    return async_track_state_change_event(hass, [entity_id], filter_event_type_action)
