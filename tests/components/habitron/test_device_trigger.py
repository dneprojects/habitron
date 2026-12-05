"""Tests for the Habitron ekey finger device triggers."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.habitron.const import DOMAIN
from custom_components.habitron.device_trigger import (
    TRIGGER_SCHEMA,
    async_attach_trigger,
    async_get_triggers,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.trigger import TriggerInfo

ENTITY_ID = "event.ekey_alice"
T1 = "2026-12-05T10:00:00.000+00:00"
T2 = "2026-12-05T10:00:05.000+00:00"

TRIGGER_INFO: TriggerInfo = {
    "domain": DOMAIN,
    "name": "device-trigger",
    "home_assistant_start": False,
    "variables": {},
    "trigger_data": {"id": "trig-1", "idx": "0", "alias": None},
}


async def _attach(hass: HomeAssistant, trigger_type: str = "left_thumb") -> AsyncMock:
    action = AsyncMock()
    config = {
        "platform": "device",
        "domain": DOMAIN,
        "device_id": "dev-1",
        "entity_id": ENTITY_ID,
        "type": trigger_type,
    }
    await async_attach_trigger(hass, config, action, TRIGGER_INFO)
    return action


def _scan(
    hass: HomeAssistant, timestamp: str, event_type: str | None = "left_thumb"
) -> None:
    hass.states.async_set(ENTITY_ID, timestamp, {"event_type": event_type})


async def test_get_triggers_no_event_entities(hass: HomeAssistant) -> None:
    """A device with no event entities yields zero triggers."""
    assert await async_get_triggers(hass, "unknown-device-id") == []


async def test_get_triggers_offers_only_finger_types(hass: HomeAssistant) -> None:
    """Only the ekey finger types are offered; button types are not."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "MOD-X")}
    )
    er.async_get(hass).async_get_or_create(
        domain="event",
        platform=DOMAIN,
        unique_id="test-event-1",
        device_id=device.id,
        capabilities={
            "event_types": [
                "single_press",
                "long_press_start",
                "long_press_end",
                "finger",
                "left_thumb",
                "right_pinky",
            ]
        },
    )

    triggers = await async_get_triggers(hass, device.id)

    assert sorted(t["type"] for t in triggers) == ["left_thumb", "right_pinky"]


@pytest.mark.parametrize("trigger_type", ["single_press", "long_press", "finger"])
def test_schema_rejects_button_types(trigger_type: str) -> None:
    """Button and generic finger triggers are no longer accepted."""
    with pytest.raises(Exception, match="type"):
        TRIGGER_SCHEMA(
            {
                "platform": "device",
                "domain": DOMAIN,
                "device_id": "dev-1",
                "entity_id": ENTITY_ID,
                "type": trigger_type,
            }
        )


async def test_repeated_identical_finger_fires_each_time(hass: HomeAssistant) -> None:
    """Two scans of the same finger are two events."""
    _scan(hass, STATE_UNKNOWN, None)
    action = await _attach(hass)

    _scan(hass, T1)
    await hass.async_block_till_done()
    _scan(hass, T2)
    await hass.async_block_till_done()

    assert action.await_count == 2
    variables = action.await_args.args[0]
    assert variables["trigger"]["type"] == "left_thumb"
    assert variables["trigger"]["id"] == "trig-1"


async def test_other_finger_does_not_fire(hass: HomeAssistant) -> None:
    """A scan of another finger does not run the action."""
    _scan(hass, T1)
    action = await _attach(hass)

    _scan(hass, T2, "right_index")
    await hass.async_block_till_done()

    assert action.await_count == 0


@pytest.mark.parametrize(
    "before",
    [pytest.param(None, id="re-added"), pytest.param(STATE_UNAVAILABLE, id="startup")],
)
async def test_restored_event_does_not_replay(
    hass: HomeAssistant, before: str | None
) -> None:
    """A reload or restart restoring the last scan does not fire again."""
    if before is not None:
        hass.states.async_set(ENTITY_ID, before)
    action = await _attach(hass)

    _scan(hass, T1)
    await hass.async_block_till_done()
    hass.states.async_set(ENTITY_ID, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    _scan(hass, T1)
    await hass.async_block_till_done()

    assert action.await_count == 0


async def test_entity_removal_is_ignored(hass: HomeAssistant) -> None:
    """Removing the entity does not run the action."""
    _scan(hass, T1)
    action = await _attach(hass)

    hass.states.async_remove(ENTITY_ID)
    await hass.async_block_till_done()

    assert action.await_count == 0
