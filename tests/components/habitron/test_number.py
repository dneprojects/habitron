"""Tests for the Habitron number platform."""

from habitron_client import HabitronError, Module
import pytest

from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_ENTITY_ID,
    ATTR_UNIT_OF_MEASUREMENT,
    PERCENTAGE,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .actuator_models import (
    TOUCH_ADDR,
    TOUCH_UID,
    RealSetup,
    entity_id_of,
    router_with,
    touch_controller,
)

SETPOINT_UID = f"{TOUCH_UID}_set_temperature_2"
ANALOG_UID = f"{TOUCH_UID}_output_15"


async def test_numbers_have_valid_units(
    hass: HomeAssistant, real_setup: RealSetup, caplog: pytest.LogCaptureFixture
) -> None:
    """Setpoints are °C temperatures; the analog output is a plain percentage."""
    await real_setup(router_with(touch_controller()))

    setpoint = hass.states.get(entity_id_of(hass, NUMBER_DOMAIN, SETPOINT_UID))
    analog = hass.states.get(entity_id_of(hass, NUMBER_DOMAIN, ANALOG_UID))
    assert setpoint.attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfTemperature.CELSIUS
    assert analog.attributes[ATTR_UNIT_OF_MEASUREMENT] == PERCENTAGE
    assert ATTR_DEVICE_CLASS not in analog.attributes
    assert "is not a valid unit" not in caplog.text


async def test_analog_output_known_at_startup(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """The analog output shows its bus level right after setup."""
    await real_setup(router_with(touch_controller()))

    assert hass.states.get(entity_id_of(hass, NUMBER_DOMAIN, ANALOG_UID)).state == "40"


@pytest.mark.parametrize("value", [22.0, 21.5])
async def test_set_temperature_keeps_half_degrees(
    hass: HomeAssistant, real_setup: RealSetup, value: float
) -> None:
    """A setpoint is sent in tenths of a degree, half degrees included."""
    _entry, client = await real_setup(router_with(touch_controller()))
    entity_id = entity_id_of(hass, NUMBER_DOMAIN, SETPOINT_UID)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: value},
        blocking=True,
    )
    client.set_setpoint.assert_awaited_once_with(TOUCH_ADDR, 2, round(value * 10))
    assert float(hass.states.get(entity_id).state) == value


async def test_set_analog_output(hass: HomeAssistant, real_setup: RealSetup) -> None:
    """The analog output is written on its dimmer channel and shown at once."""
    _entry, client = await real_setup(router_with(touch_controller()))
    entity_id = entity_id_of(hass, NUMBER_DOMAIN, ANALOG_UID)

    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: 42},
        blocking=True,
    )
    client.set_dimmval.assert_awaited_once_with(
        TOUCH_ADDR, Module.ANALOG_OUT_CHANNEL, 42
    )
    assert hass.states.get(entity_id).state == "42"


async def test_analog_output_follows_push(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A pushed analog level reaches the state."""
    module = touch_controller()
    await real_setup(router_with(module))

    module.analog_outputs[0].brightness = 75
    module.analog_outputs[0].notify()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id_of(hass, NUMBER_DOMAIN, ANALOG_UID)).state == "75"


async def test_disabled_analog_output(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """An analog output disabled on the bus is created disabled."""
    module = touch_controller()
    module.analog_outputs[0].type = -8
    await real_setup(router_with(module))

    entity_id = entity_id_of(hass, NUMBER_DOMAIN, ANALOG_UID)
    assert er.async_get(hass).async_get(entity_id).disabled_by is (
        er.RegistryEntryDisabler.INTEGRATION
    )


async def test_number_command_error_is_translated(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A refused setpoint raises a translated error and keeps the old value."""
    _entry, client = await real_setup(router_with(touch_controller()))
    client.set_setpoint.side_effect = HabitronError("no answer")
    entity_id = entity_id_of(hass, NUMBER_DOMAIN, SETPOINT_UID)

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            NUMBER_DOMAIN,
            SERVICE_SET_VALUE,
            {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: 23},
            blocking=True,
        )
    assert err.value.translation_key == "command_failed"
    assert hass.states.get(entity_id).state == "20.0"
