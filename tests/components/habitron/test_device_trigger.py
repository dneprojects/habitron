"""Tests for the Habitron device triggers."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.habitron.const import DOMAIN
from custom_components.habitron.device_trigger import (
    async_attach_trigger,
    async_get_triggers,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


async def test_get_triggers_no_event_entities(hass: HomeAssistant) -> None:
    """A device with no event entities yields zero triggers."""
    triggers = await async_get_triggers(hass, "unknown-device-id")
    assert triggers == []


async def test_get_triggers_offers_only_types_core_does_not_cover(
    hass: HomeAssistant,
) -> None:
    """Types the core button triggers cover, and internal ones, are not offered."""
    reg = er.async_get(hass)
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "MOD-X")},
        name="Test device",
    )
    reg.async_get_or_create(
        domain="event",
        platform="habitron",
        unique_id="test-event-1",
        device_id=device.id,
        capabilities={
            "event_types": [
                "single_press",
                "long_press_start",
                "long_press_end",
                "inactive",
                "finger",
                "left_thumb",
            ]
        },
    )

    triggers = await async_get_triggers(hass, device.id)
    types = sorted(t["type"] for t in triggers)
    assert types == ["left_thumb", "long_press_start"]


async def test_attach_trigger_fires_on_matching_state_change(
    hass: HomeAssistant,
) -> None:
    """The attached trigger fires when the event_type attribute matches."""
    action = AsyncMock()
    config = {
        "platform": "device",
        "domain": "habitron",
        "device_id": "dev-1",
        "entity_id": "event.test",
        "type": "single_press",
    }
    # Modern TriggerInfo nests identifiers under ``trigger_data``.
    trigger_info = {
        "domain": "habitron",
        "name": "device-trigger",
        "home_assistant_start": False,
        "variables": {},
        "trigger_data": {"id": "trig-1", "idx": "0", "alias": "test-trigger"},
    }

    unsub = await async_attach_trigger(hass, config, action, trigger_info)
    assert callable(unsub)

    # Drive a synthetic state change event into the bus with the
    # expected new_state.attributes.event_type.
    new_state = MagicMock()
    new_state.attributes = {"event_type": "single_press"}
    old_state = MagicMock()
    old_state.attributes = {"event_type": "inactive"}
    hass.states.async_set(
        "event.test",
        "single_press",
        attributes={"event_type": "single_press"},
        context=Context(),
    )
    await hass.async_block_till_done()
    # at least one call must have happened
    assert action.await_count >= 1
    unsub()


async def test_attach_trigger_ignores_non_matching_event(
    hass: HomeAssistant,
) -> None:
    """An event_type other than the configured one is silently dropped."""
    action = AsyncMock()
    config = {
        "platform": "device",
        "domain": "habitron",
        "device_id": "dev-1",
        "entity_id": "event.test2",
        "type": "long_press_start",
    }
    trigger_info = {
        "domain": "habitron",
        "name": "device-trigger",
        "home_assistant_start": False,
        "variables": {},
        "trigger_data": {"id": "trig-1", "idx": "0", "alias": "test-trigger"},
    }
    unsub = await async_attach_trigger(hass, config, action, trigger_info)

    hass.states.async_set(
        "event.test2",
        "single_press",
        attributes={"event_type": "single_press"},
    )
    await hass.async_block_till_done()
    assert action.await_count == 0
    unsub()


async def test_attach_trigger_ignores_entity_removal(
    hass: HomeAssistant,
) -> None:
    """An entity-removed state change (``new_state is None``) is dropped."""
    action = AsyncMock()
    config = {
        "platform": "device",
        "domain": "habitron",
        "device_id": "dev-1",
        "entity_id": "event.test3",
        "type": "single_press",
    }
    trigger_info = {
        "domain": "habitron",
        "name": "device-trigger",
        "home_assistant_start": False,
        "variables": {},
        "trigger_data": {"id": "trig-1", "idx": "0", "alias": "test-trigger"},
    }
    unsub = await async_attach_trigger(hass, config, action, trigger_info)

    # Seed an entity and immediately remove it. The removal fires a
    # state_changed event with new_state == None — the trigger must
    # silently bail out.
    hass.states.async_set(
        "event.test3",
        "single_press",
        attributes={"event_type": "single_press"},
    )
    await hass.async_block_till_done()
    action.reset_mock()
    hass.states.async_remove("event.test3")
    await hass.async_block_till_done()
    assert action.await_count == 0
    unsub()


@pytest.mark.parametrize("configured", ["long_press_start", "long_press"])
async def test_attach_trigger_fires_for_a_long_press_start(
    hass: HomeAssistant, configured: str
) -> None:
    """Automations stored with the old ``long_press`` type keep firing."""
    action = AsyncMock()
    config = {
        "platform": "device",
        "domain": "habitron",
        "device_id": "dev-1",
        "entity_id": "event.test3",
        "type": configured,
    }
    trigger_info = {
        "domain": "habitron",
        "name": "device-trigger",
        "home_assistant_start": False,
        "variables": {},
        "trigger_data": {"id": "trig-1", "idx": "0", "alias": None},
    }
    unsub = await async_attach_trigger(hass, config, action, trigger_info)

    hass.states.async_set(
        "event.test3", "now", attributes={"event_type": "long_press_start"}
    )
    await hass.async_block_till_done()
    assert action.await_count == 1
    unsub()
