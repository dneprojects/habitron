"""Tests for the Habitron switch platform."""

from unittest.mock import MagicMock

from habitron_client import Flag, HabitronError
import pytest
from pytest_homeassistant.common import mock_restore_cache

from custom_components.habitron._helpers import async_deviating_area
from custom_components.habitron.const import DOMAIN
from homeassistant.components.switch import (
    DOMAIN as SWITCH_DOMAIN,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_FRIENDLY_NAME, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar, entity_registry as er

from .actuator_models import (
    ROUTER_UID,
    TOUCH_ADDR,
    TOUCH_STREAM,
    TOUCH_UID,
    RealSetup,
    entity_id_of,
    router_with,
    touch_controller,
)

MIC_UID = f"{TOUCH_UID}_microphone_mode"
CTL_UID = f"{TOUCH_UID}_climate_controller_2"


async def _call(hass: HomeAssistant, service: str, entity_id: str) -> None:
    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )


@pytest.mark.parametrize(
    ("unique_id", "service", "method", "args"),
    [
        pytest.param(
            f"{TOUCH_UID}_output_0",
            SERVICE_TURN_ON,
            "set_output",
            (TOUCH_ADDR, 1, True),
            id="output on",
        ),
        pytest.param(
            f"{TOUCH_UID}_output_0",
            SERVICE_TURN_OFF,
            "set_output",
            (TOUCH_ADDR, 1, False),
            id="output off",
        ),
        pytest.param(
            f"{TOUCH_UID}_led_1",
            SERVICE_TURN_ON,
            "set_output",
            (TOUCH_ADDR, 17, True),
            id="led continues the output numbering",
        ),
        pytest.param(
            f"{TOUCH_UID}_flag_1",
            SERVICE_TURN_ON,
            "set_flag",
            (TOUCH_ADDR, 1, True),
            id="module flag",
        ),
        pytest.param(
            f"{ROUTER_UID}_flag_2",
            SERVICE_TURN_OFF,
            "set_flag",
            (0, 2, False),
            id="router flag at address 0",
        ),
    ],
)
async def test_switch_commands(
    hass: HomeAssistant,
    real_setup: RealSetup,
    unique_id: str,
    service: str,
    method: str,
    args: tuple[int, int, bool],
) -> None:
    """Each switch sends its bus command."""
    router = router_with(touch_controller())
    router.flags = [Flag(name="Router flag", nmbr=2, type=1)]
    _entry, client = await real_setup(router)

    await _call(hass, service, entity_id_of(hass, SWITCH_DOMAIN, unique_id))
    getattr(client, method).assert_awaited_once_with(*args)


async def test_switch_follows_pushed_output(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A pushed output change reaches the state."""
    module = touch_controller()
    await real_setup(router_with(module))
    entity_id = entity_id_of(hass, SWITCH_DOMAIN, f"{TOUCH_UID}_output_0")

    module.outputs[0].is_on = True
    module.outputs[0].notify()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_ON


async def test_led_names_are_translated(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """LED names come from translations, with the bus label appended."""
    await real_setup(router_with(touch_controller()))

    plain = hass.states.get(entity_id_of(hass, SWITCH_DOMAIN, f"{TOUCH_UID}_led_1"))
    named = hass.states.get(entity_id_of(hass, SWITCH_DOMAIN, f"{TOUCH_UID}_led_2"))
    assert plain.attributes[ATTR_FRIENDLY_NAME] == "Touch LED red 1"
    assert named.attributes[ATTR_FRIENDLY_NAME] == "Touch LED red 2: Night"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_climate_controller_switch_updates_at_once(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """The controller switch sends the choice and shows it without a poll."""
    module = touch_controller()
    _entry, client = await real_setup(router_with(module))
    entity_id = entity_id_of(hass, SWITCH_DOMAIN, CTL_UID)
    assert hass.states.get(entity_id).attributes[ATTR_FRIENDLY_NAME] == (
        "Touch Climate controller 2"
    )

    await _call(hass, SERVICE_TURN_ON, entity_id)
    client.set_climate_mode.assert_awaited_once_with(TOUCH_ADDR, 1, 2)
    assert module.climate_ctl12 == 2
    assert hass.states.get(entity_id).state == STATE_ON


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_climate_controller_switch_failure_keeps_model(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A refused controller change leaves model and state as they were."""
    module = touch_controller()
    _entry, client = await real_setup(router_with(module))
    client.set_climate_mode.side_effect = HabitronError("no answer")
    entity_id = entity_id_of(hass, SWITCH_DOMAIN, CTL_UID)

    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, SERVICE_TURN_ON, entity_id)
    assert err.value.translation_key == "command_failed"
    assert module.climate_ctl12 == 1
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_microphone_switch_uses_the_registered_stream(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """The mic command goes to the client registered under the module's stream."""
    entry, _client = await real_setup(router_with(touch_controller()))
    connection = MagicMock()
    entry.runtime_data.ws_provider.active_ws_connections[TOUCH_STREAM] = connection
    entity_id = entity_id_of(hass, SWITCH_DOMAIN, MIC_UID)

    await _call(hass, SERVICE_TURN_ON, entity_id)
    connection.send_message.assert_called_once_with(
        {"type": "habitron/set_webrtc_audio_mode", "audio_enabled": True}
    )
    assert hass.states.get(entity_id).state == STATE_ON

    await _call(hass, SERVICE_TURN_OFF, entity_id)
    connection.send_message.assert_called_with(
        {"type": "habitron/set_webrtc_audio_mode", "audio_enabled": False}
    )
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_microphone_switch_without_client_raises(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """Without a connected client the switch refuses instead of faking a state."""
    await real_setup(router_with(touch_controller()))
    entity_id = entity_id_of(hass, SWITCH_DOMAIN, MIC_UID)

    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, SERVICE_TURN_ON, entity_id)
    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "microphone_no_client"
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_microphone_switch_restores_its_state(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """The last mic mode survives a restart of Home Assistant."""
    mock_restore_cache(hass, [State("switch.house_touch_microphone_mode", STATE_ON)])
    await real_setup(router_with(touch_controller()))

    entity_id = entity_id_of(hass, SWITCH_DOMAIN, MIC_UID)
    assert entity_id == "switch.house_touch_microphone_mode"
    assert hass.states.get(entity_id).state == STATE_ON


async def test_deviating_area_is_stamped(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A new output in another bus area lands in that HA area."""
    module = touch_controller()
    module.outputs[0].area = 2
    await real_setup(router_with(module))

    garden = ar.async_get(hass).async_get_area_by_name("Garden")
    entity_id = entity_id_of(hass, SWITCH_DOMAIN, f"{TOUCH_UID}_output_0")
    assert er.async_get(hass).async_get(entity_id).area_id == garden.id


@pytest.mark.parametrize(
    ("area_index", "module_area", "created"),
    [
        pytest.param(2, 0, "Garden", id="deviating area"),
        pytest.param(1, 1, None, id="module's own area"),
        pytest.param(0, 1, None, id="no bus area"),
        pytest.param(9, 1, None, id="unknown bus area"),
    ],
)
async def test_async_deviating_area_creates_only_what_it_returns(
    hass: HomeAssistant, area_index: int, module_area: int, created: str | None
) -> None:
    """Only the area an entity actually moves into is created."""
    area_id = async_deviating_area(
        hass, router_with(touch_controller()), area_index, module_area
    )

    names = {area.name for area in ar.async_get(hass).async_list_areas()}
    assert names == ({created} if created else set())
    assert (area_id is None) is (created is None)
