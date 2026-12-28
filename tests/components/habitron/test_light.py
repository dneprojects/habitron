"""Tests for the Habitron light platform."""

from habitron_client import HabitronError
import pytest
from pytest_homeassistant.common import mock_restore_cache_with_extra_data

from custom_components.habitron.const import DOMAIN
from custom_components.habitron.light import DimmedOutput, HbtnColorLight, SwitchedLight
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_RGB_COLOR,
    DOMAIN as LIGHT_DOMAIN,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    ColorMode,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_FRIENDLY_NAME, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.restore_state import async_get as async_get_restore_data

from .actuator_models import (
    TOUCH_ADDR,
    TOUCH_UID,
    RealSetup,
    entity_id_of,
    router_with,
    touch_controller,
)
from .conftest import class_attr

DIMMER_UID = f"{TOUCH_UID}_output_10"
DIMMER2_UID = f"{TOUCH_UID}_output_11"
AMBIENT_UID = f"{TOUCH_UID}_rgb_led_0"
CORNER_UID = f"{TOUCH_UID}_rgb_led_1"


def test_color_modes_class_level() -> None:
    """Light classes advertise the right colour modes."""
    assert class_attr(SwitchedLight, "_attr_color_mode") is ColorMode.ONOFF
    assert class_attr(DimmedOutput, "_attr_color_mode") is ColorMode.BRIGHTNESS
    assert class_attr(HbtnColorLight, "_attr_color_mode") is ColorMode.RGB


async def test_dimmer_brightness_known_at_startup(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A lit dimmer shows its bus level right after setup, not a default."""
    module = touch_controller()
    module.outputs[10].is_on = True
    await real_setup(router_with(module))

    state = hass.states.get(entity_id_of(hass, LIGHT_DOMAIN, DIMMER_UID))
    assert state.state == STATE_ON
    assert state.attributes[ATTR_BRIGHTNESS] == 102  # 40 %


async def test_dimmer_follows_pushed_level(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A level pushed on the dimmer member reaches the state at once."""
    module = touch_controller()
    module.outputs[10].is_on = True
    await real_setup(router_with(module))

    module.dimmers[0].brightness = 80
    module.dimmers[0].notify()
    await hass.async_block_till_done()

    state = hass.states.get(entity_id_of(hass, LIGHT_DOMAIN, DIMMER_UID))
    assert state.attributes[ATTR_BRIGHTNESS] == 204


@pytest.mark.parametrize(
    ("service_data", "level"),
    [
        pytest.param({}, 40, id="plain turn_on restores the last level"),
        pytest.param({ATTR_BRIGHTNESS: 1}, 1, id="lowest brightness stays lit"),
        pytest.param({ATTR_BRIGHTNESS: 255}, 100, id="full brightness"),
    ],
)
async def test_dimmer_turn_on_level(
    hass: HomeAssistant,
    real_setup: RealSetup,
    service_data: dict[str, int],
    level: int,
) -> None:
    """turn_on never sends level 0, which the dimmer reads as off."""
    _entry, client = await real_setup(router_with(touch_controller()))

    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: entity_id_of(hass, LIGHT_DOMAIN, DIMMER_UID), **service_data},
        blocking=True,
    )
    client.set_dimmval.assert_awaited_once_with(TOUCH_ADDR, 1, level)


async def test_dimmer_turn_off(hass: HomeAssistant, real_setup: RealSetup) -> None:
    """turn_off switches the backing output off."""
    _entry, client = await real_setup(router_with(touch_controller()))

    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: entity_id_of(hass, LIGHT_DOMAIN, DIMMER2_UID)},
        blocking=True,
    )
    client.set_output.assert_awaited_once_with(TOUCH_ADDR, 12, False)


async def test_disabled_dimmer_is_created_disabled(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A dimmer disabled on the bus exists, disabled by default."""
    module = touch_controller()
    module.outputs[11].type = -2
    await real_setup(router_with(module))

    entity_id = entity_id_of(hass, LIGHT_DOMAIN, DIMMER2_UID)
    assert er.async_get(hass).async_get(entity_id).disabled_by is (
        er.RegistryEntryDisabler.INTEGRATION
    )


async def test_color_light_state_and_names(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """The colour LEDs show the bus colour at startup, under translated names."""
    module = touch_controller()
    module.color_leds[1].name = "Door"
    await real_setup(router_with(module))

    ambient = hass.states.get(entity_id_of(hass, LIGHT_DOMAIN, AMBIENT_UID))
    assert ambient.state == STATE_ON
    assert ambient.attributes[ATTR_BRIGHTNESS] == 100
    assert ambient.attributes[ATTR_RGB_COLOR] == (255, 128, 0)
    assert ambient.attributes[ATTR_FRIENDLY_NAME] == "Touch Color Ambient"
    corner = hass.states.get(entity_id_of(hass, LIGHT_DOMAIN, CORNER_UID))
    assert corner.attributes[ATTR_FRIENDLY_NAME] == "Touch Color Corner 1: Door"
    # Each corner has its own key, so icons.json gives it its own arrow.
    entry = er.async_get(hass).async_get(corner.entity_id)
    assert entry.translation_key == "color_corner_1_named"


async def test_color_light_plain_turn_on_uses_bus_colour(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A plain turn_on right after setup relights the colour the LED had."""
    _entry, client = await real_setup(router_with(touch_controller()))

    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: entity_id_of(hass, LIGHT_DOMAIN, AMBIENT_UID)},
        blocking=True,
    )
    client.set_rgbval.assert_awaited_once_with(TOUCH_ADDR, 0, [100, 50, 1])


async def test_color_light_turn_on_and_off(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """Colour and off commands reach the bus and the state follows at once."""
    _entry, client = await real_setup(router_with(touch_controller()))
    entity_id = entity_id_of(hass, LIGHT_DOMAIN, CORNER_UID)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: entity_id, ATTR_RGB_COLOR: (200, 100, 0)},
        blocking=True,
    )
    client.set_rgbval.assert_awaited_once_with(TOUCH_ADDR, 1, [200, 100, 1])
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_BRIGHTNESS] == 200

    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    client.set_rgb_output.assert_awaited_once_with(TOUCH_ADDR, 1, False)
    assert hass.states.get(entity_id).state == "off"


async def test_color_light_keeps_colour_while_off(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """All channels at zero keep the last colour for the next plain turn_on."""
    module = touch_controller()
    _entry, client = await real_setup(router_with(module))
    module.color_leds[0].is_on = False
    module.color_leds[0].rgb = [0, 0, 0, 0]
    module.color_leds[0].notify()
    await hass.async_block_till_done()

    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: entity_id_of(hass, LIGHT_DOMAIN, AMBIENT_UID)},
        blocking=True,
    )
    client.set_rgbval.assert_awaited_once_with(TOUCH_ADDR, 0, [100, 50, 1])


async def test_color_light_stores_colour_while_off(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """The last colour is stored although the light is off and reports none."""
    module = touch_controller()
    entry, _client = await real_setup(router_with(module))
    module.color_leds[0].is_on = False
    module.color_leds[0].rgb = [0, 0, 0, 0]
    module.color_leds[0].notify()
    entity_id = entity_id_of(hass, LIGHT_DOMAIN, AMBIENT_UID)

    assert await hass.config_entries.async_unload(entry.entry_id)

    stored = async_get_restore_data(hass).async_get_stored_state(entity_id)
    assert stored is not None and stored.extra_data is not None
    assert stored.extra_data.as_dict() == {
        ATTR_RGB_COLOR: [255, 128, 0],
        ATTR_BRIGHTNESS: 100,
    }


@pytest.mark.parametrize(
    ("bus_colour", "sent"),
    [
        pytest.param([0, 0, 0, 0], [100, 50, 1], id="module_reports_none"),
        pytest.param([0, 80, 0, 0], [1, 80, 1], id="module_colour_wins"),
    ],
)
async def test_color_light_restores_colour(
    hass: HomeAssistant,
    real_setup: RealSetup,
    bus_colour: list[int],
    sent: list[int],
) -> None:
    """The stored colour comes back unless the module reports one."""
    entity_id = "light.touch_color_ambient"
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(entity_id, STATE_OFF),
                {ATTR_RGB_COLOR: [255, 128, 0], ATTR_BRIGHTNESS: 100},
            )
        ],
    )
    module = touch_controller()
    module.color_leds[0].rgb = bus_colour
    _entry, client = await real_setup(router_with(module))
    assert entity_id_of(hass, LIGHT_DOMAIN, AMBIENT_UID) == entity_id

    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )

    client.set_rgbval.assert_awaited_once_with(TOUCH_ADDR, 0, sent)


async def test_command_error_is_translated(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A failing bus command surfaces as a translated error."""
    _entry, client = await real_setup(router_with(touch_controller()))
    client.set_dimmval.side_effect = HabitronError("no answer")

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: entity_id_of(hass, LIGHT_DOMAIN, DIMMER_UID)},
            blocking=True,
        )
    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "command_failed"
