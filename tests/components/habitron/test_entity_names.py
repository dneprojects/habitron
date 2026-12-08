"""Tests for the names of members the bus leaves unnamed."""

import pytest

from homeassistant.components.cover import DOMAIN as COVER_DOMAIN
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .actuator_models import (
    TOUCH_UID,
    RealSetup,
    entity_id_of,
    router_with,
    touch_controller,
)


@pytest.mark.parametrize(
    ("platform", "unique_id", "name"),
    [
        pytest.param(COVER_DOMAIN, f"{TOUCH_UID}_cover_0", "Cover 1", id="cover"),
        pytest.param(
            NUMBER_DOMAIN, f"{TOUCH_UID}_output_15", "Analog output 16", id="analog"
        ),
    ],
)
async def test_unnamed_members_get_a_translated_name(
    hass: HomeAssistant,
    real_setup: RealSetup,
    platform: str,
    unique_id: str,
    name: str,
) -> None:
    """Without a bus name the entity is named in the server language, numbered."""
    module = touch_controller()
    module.covers[0].name = ""
    module.analog_outputs[0].name = ""
    await real_setup(router_with(module))

    entry = er.async_get(hass).async_get(entity_id_of(hass, platform, unique_id))
    assert entry.original_name == name
