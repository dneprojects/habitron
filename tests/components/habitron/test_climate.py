"""Tests for the Habitron climate platform."""

from habitron_client import HabitronError, Sensor
import pytest

from homeassistant.components.climate import (
    ATTR_CURRENT_HUMIDITY,
    ATTR_CURRENT_TEMPERATURE,
    ATTR_HVAC_ACTION,
    ATTR_HVAC_MODE,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    SERVICE_TURN_OFF,
    HVACMode,
)
from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_FRIENDLY_NAME, ATTR_TEMPERATURE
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

CLIMATE_UID = f"{TOUCH_UID}_climate"
CLIMATE2_UID = f"{TOUCH_UID}_climate_2"
SETPOINT2_UID = f"{TOUCH_UID}_set_temperature_2"


async def test_climate_state(hass: HomeAssistant, real_setup: RealSetup) -> None:
    """The climate entity shows readings, setpoint and mode from the bus."""
    await real_setup(router_with(touch_controller()))

    state = hass.states.get(entity_id_of(hass, CLIMATE_DOMAIN, CLIMATE_UID))
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 21.0
    assert state.attributes[ATTR_TEMPERATURE] == 21.0
    assert state.attributes[ATTR_CURRENT_HUMIDITY] == 45
    assert state.attributes[ATTR_FRIENDLY_NAME] == "Touch Climate"
    # The bus reports no valve or relay state, so no action is guessed.
    assert ATTR_HVAC_ACTION not in state.attributes


async def test_mini_shows_no_humidity(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """The Compact has no humidity sensor; its air quality is not shown as one."""
    module = touch_controller(
        typ=b"\x32\x01",
        mod_type="Smart Controller Compact",
        sensors=[
            Sensor(name="Movement", nmbr=0, type=2, value=0),
            Sensor(name="Temperature", nmbr=1, type=2, value=21.0),
            Sensor(name="Illuminance", nmbr=2, type=2, value=300),
            Sensor(name="Airquality", nmbr=3, type=2, value=80),
        ],
    )
    await real_setup(router_with(module))

    state = hass.states.get(entity_id_of(hass, CLIMATE_DOMAIN, CLIMATE_UID))
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 21.0
    assert ATTR_CURRENT_HUMIDITY not in state.attributes


async def test_missing_reading_is_unknown(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A missing temperature reading is reported as unknown, not 0 °C."""
    module = touch_controller()
    module.sensors[1].value = None
    await real_setup(router_with(module))

    state = hass.states.get(entity_id_of(hass, CLIMATE_DOMAIN, CLIMATE_UID))
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] is None


async def test_climate_follows_pushed_setpoint(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A setpoint pushed by the bus reaches the state at once."""
    module = touch_controller()
    await real_setup(router_with(module))

    module.setvalues[0].value = 23.5
    module.setvalues[0].notify()
    await hass.async_block_till_done()

    state = hass.states.get(entity_id_of(hass, CLIMATE_DOMAIN, CLIMATE_UID))
    assert state.attributes[ATTR_TEMPERATURE] == 23.5


@pytest.mark.parametrize(
    ("unique_id", "setpoint_nmbr"),
    [
        pytest.param(CLIMATE_UID, 1, id="unit 1"),
        pytest.param(CLIMATE2_UID, 2, id="unit 2"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_half_degree(
    hass: HomeAssistant, real_setup: RealSetup, unique_id: str, setpoint_nmbr: int
) -> None:
    """A half-degree setpoint is sent in tenths and shown at once."""
    _entry, client = await real_setup(router_with(touch_controller()))
    entity_id = entity_id_of(hass, CLIMATE_DOMAIN, unique_id)

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: entity_id, ATTR_TEMPERATURE: 21.5},
        blocking=True,
    )
    client.set_setpoint.assert_awaited_once_with(TOUCH_ADDR, setpoint_nmbr, 215)
    assert hass.states.get(entity_id).attributes[ATTR_TEMPERATURE] == 21.5


@pytest.mark.parametrize(
    ("domain", "service", "unique_id", "value_key"),
    [
        pytest.param(
            NUMBER_DOMAIN, SERVICE_SET_VALUE, SETPOINT2_UID, ATTR_VALUE, id="number"
        ),
        pytest.param(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            CLIMATE2_UID,
            ATTR_TEMPERATURE,
            id="climate",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_setpoint_shows_on_climate_and_number(
    hass: HomeAssistant,
    real_setup: RealSetup,
    domain: str,
    service: str,
    unique_id: str,
    value_key: str,
) -> None:
    """Climate and number share a setpoint, so setting one updates both."""
    await real_setup(router_with(touch_controller()))

    await hass.services.async_call(
        domain,
        service,
        {ATTR_ENTITY_ID: entity_id_of(hass, domain, unique_id), value_key: 23.5},
        blocking=True,
    )
    number = hass.states.get(entity_id_of(hass, NUMBER_DOMAIN, SETPOINT2_UID))
    climate = hass.states.get(entity_id_of(hass, CLIMATE_DOMAIN, CLIMATE2_UID))
    assert number.state == "23.5"
    assert climate.attributes[ATTR_TEMPERATURE] == 23.5


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_set_hvac_mode_updates_both_units(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A mode change is sent once and shown on both units at once."""
    _entry, client = await real_setup(router_with(touch_controller(climate_ctl12=2)))

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {
            ATTR_ENTITY_ID: entity_id_of(hass, CLIMATE_DOMAIN, CLIMATE_UID),
            ATTR_HVAC_MODE: HVACMode.COOL,
        },
        blocking=True,
    )
    client.set_climate_mode.assert_awaited_once_with(TOUCH_ADDR, 2, 2)
    for unique_id in (CLIMATE_UID, CLIMATE2_UID):
        entity_id = entity_id_of(hass, CLIMATE_DOMAIN, unique_id)
        assert hass.states.get(entity_id).state == HVACMode.COOL


async def test_turn_off_is_off_mode(hass: HomeAssistant, real_setup: RealSetup) -> None:
    """turn_off selects the bus off mode."""
    _entry, client = await real_setup(router_with(touch_controller()))

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: entity_id_of(hass, CLIMATE_DOMAIN, CLIMATE_UID)},
        blocking=True,
    )
    client.set_climate_mode.assert_awaited_once_with(TOUCH_ADDR, 4, 1)


async def test_climate_command_error_is_translated(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A refused mode change raises a translated error and changes nothing."""
    module = touch_controller()
    _entry, client = await real_setup(router_with(module))
    client.set_climate_mode.side_effect = HabitronError("no answer")

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_HVAC_MODE,
            {
                ATTR_ENTITY_ID: entity_id_of(hass, CLIMATE_DOMAIN, CLIMATE_UID),
                ATTR_HVAC_MODE: HVACMode.COOL,
            },
            blocking=True,
        )
    assert err.value.translation_key == "command_failed"
    assert module.climate_settings == 1


async def test_second_unit_follows_dual_mode(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """Climate unit 2 is enabled in dual mode and disabled again in single mode."""
    module = touch_controller()
    entry, _client = await real_setup(router_with(module))
    registry = er.async_get(hass)
    entity_id = entity_id_of(hass, CLIMATE_DOMAIN, CLIMATE2_UID)
    assert registry.async_get(entity_id).disabled_by is (
        er.RegistryEntryDisabler.INTEGRATION
    )

    module.climate_ctl12 = 2
    entry.runtime_data.async_update_listeners()
    assert registry.async_get(entity_id).disabled_by is None

    module.climate_ctl12 = 1
    entry.runtime_data.async_update_listeners()
    assert registry.async_get(entity_id).disabled_by is (
        er.RegistryEntryDisabler.INTEGRATION
    )


async def test_user_disabled_second_unit_stays_disabled(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """Dual mode does not re-enable a unit the user disabled."""
    module = touch_controller()
    entry, _client = await real_setup(router_with(module))
    registry = er.async_get(hass)
    entity_id = entity_id_of(hass, CLIMATE_DOMAIN, CLIMATE2_UID)
    registry.async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.USER)

    module.climate_ctl12 = 2
    entry.runtime_data.async_update_listeners()
    assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.USER
