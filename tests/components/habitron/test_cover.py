"""Tests for the Habitron cover platform."""

from datetime import timedelta

from habitron_client import Cover, HabitronError, SmartController
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.cover import (
    ATTR_CURRENT_POSITION,
    ATTR_CURRENT_TILT_POSITION,
    ATTR_POSITION,
    ATTR_TILT_POSITION,
    DOMAIN as COVER_DOMAIN,
    SERVICE_CLOSE_COVER,
    SERVICE_CLOSE_COVER_TILT,
    SERVICE_OPEN_COVER,
    SERVICE_OPEN_COVER_TILT,
    SERVICE_SET_COVER_POSITION,
    SERVICE_SET_COVER_TILT_POSITION,
    SERVICE_STOP_COVER,
    CoverState,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .actuator_models import (
    TOUCH_ADDR,
    TOUCH_UID,
    RealSetup,
    entity_id_of,
    router_with,
    touch_controller,
)

COVER_UID = f"{TOUCH_UID}_cover_0"


def _blind_controller() -> SmartController:
    module = touch_controller()
    module.covers = [Cover(name="Blind", nmbr=0, type=2, position=60, tilt=30)]
    return module


@pytest.mark.parametrize(
    ("bus_position", "state", "position"),
    [
        pytest.param(0, CoverState.OPEN, 100, id="open"),
        pytest.param(100, CoverState.CLOSED, 0, id="closed"),
        pytest.param(40, CoverState.OPEN, 60, id="part open"),
    ],
)
async def test_cover_state_known_at_startup(
    hass: HomeAssistant,
    real_setup: RealSetup,
    bus_position: int,
    state: CoverState,
    position: int,
) -> None:
    """The cover shows its bus position right after setup."""
    module = touch_controller()
    module.covers[0].position = bus_position
    await real_setup(router_with(module))

    cover = hass.states.get(entity_id_of(hass, COVER_DOMAIN, COVER_UID))
    assert cover.state == state
    assert cover.attributes[ATTR_CURRENT_POSITION] == position


@pytest.mark.parametrize(
    ("output", "state"),
    [
        pytest.param(0, CoverState.OPENING, id="up output"),
        pytest.param(1, CoverState.CLOSING, id="down output"),
    ],
)
async def test_cover_follows_pushed_motor_outputs(
    hass: HomeAssistant, real_setup: RealSetup, output: int, state: CoverState
) -> None:
    """A motor output pushed on reaches the state as opening/closing."""
    module = touch_controller()
    module.covers[0].position = 50
    module.covers[0].type = 1
    await real_setup(router_with(module))

    module.outputs[output].is_on = True
    module.outputs[output].notify()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id_of(hass, COVER_DOMAIN, COVER_UID)).state == state


@pytest.mark.parametrize(
    ("service", "data", "method", "args"),
    [
        pytest.param(SERVICE_OPEN_COVER, {}, "set_output", (TOUCH_ADDR, 1, True)),
        pytest.param(SERVICE_CLOSE_COVER, {}, "set_output", (TOUCH_ADDR, 2, True)),
        pytest.param(
            SERVICE_SET_COVER_POSITION,
            {ATTR_POSITION: 30},
            "set_shutterpos",
            # Controller shutter 1 is addressed as 4.
            (TOUCH_ADDR, 4, 70),
        ),
    ],
)
async def test_cover_commands(
    hass: HomeAssistant,
    real_setup: RealSetup,
    service: str,
    data: dict[str, int],
    method: str,
    args: tuple[int, ...],
) -> None:
    """Cover actions send their bus commands."""
    module = touch_controller()
    module.covers[0].position = 50
    _entry, client = await real_setup(router_with(module))

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {ATTR_ENTITY_ID: entity_id_of(hass, COVER_DOMAIN, COVER_UID), **data},
        blocking=True,
    )
    getattr(client, method).assert_awaited_once_with(*args)


async def test_cover_stop_switches_both_outputs_off(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """Stop releases both motor outputs."""
    _entry, client = await real_setup(router_with(touch_controller()))

    await hass.services.async_call(
        COVER_DOMAIN,
        SERVICE_STOP_COVER,
        {ATTR_ENTITY_ID: entity_id_of(hass, COVER_DOMAIN, COVER_UID)},
        blocking=True,
    )
    assert [call.args for call in client.set_output.await_args_list] == [
        (TOUCH_ADDR, 1, False),
        (TOUCH_ADDR, 2, False),
    ]


async def test_negative_polarity_swaps_outputs(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A negative cover type drives the motor outputs the other way round."""
    module = touch_controller()
    module.covers[0].type = -1
    _entry, client = await real_setup(router_with(module))

    await hass.services.async_call(
        COVER_DOMAIN,
        SERVICE_OPEN_COVER,
        {ATTR_ENTITY_ID: entity_id_of(hass, COVER_DOMAIN, COVER_UID)},
        blocking=True,
    )
    client.set_output.assert_awaited_once_with(TOUCH_ADDR, 2, True)


async def test_cover_command_error_is_translated(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A failing bus command surfaces as a translated error."""
    _entry, client = await real_setup(router_with(touch_controller()))
    client.set_output.side_effect = HabitronError("no answer")

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            COVER_DOMAIN,
            SERVICE_OPEN_COVER,
            {ATTR_ENTITY_ID: entity_id_of(hass, COVER_DOMAIN, COVER_UID)},
            blocking=True,
        )
    assert err.value.translation_key == "command_failed"


@pytest.mark.parametrize("fails", [False, True], ids=["stops", "stop is refused"])
async def test_motor_running_at_end_position_is_stopped(
    hass: HomeAssistant,
    real_setup: RealSetup,
    caplog: pytest.LogCaptureFixture,
    fails: bool,
) -> None:
    """An up motor still on at the open end is switched off after the delay."""
    module = touch_controller()
    _entry, client = await real_setup(router_with(module, cover_autostop_del=2))
    if fails:
        client.set_output.side_effect = HabitronError("no answer")

    module.outputs[0].is_on = True
    module.outputs[0].notify()
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()

    client.set_output.assert_awaited_once_with(TOUCH_ADDR, 1, False)
    assert ("Could not stop cover" in caplog.text) is fails


async def test_disabled_autostop_leaves_motor_running(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """With the router's automatic switch-off disabled nothing is sent."""
    module = touch_controller()
    _entry, client = await real_setup(router_with(module, cover_autostop_del=None))

    module.outputs[0].is_on = True
    module.outputs[0].notify()
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()

    client.set_output.assert_not_awaited()


async def test_blind_reports_tilt(hass: HomeAssistant, real_setup: RealSetup) -> None:
    """A blind reports its tilt with HA's 100 = open."""
    await real_setup(router_with(_blind_controller()))
    state = hass.states.get(entity_id_of(hass, COVER_DOMAIN, COVER_UID))
    assert state.attributes[ATTR_CURRENT_TILT_POSITION] == 70


@pytest.mark.parametrize(
    ("service", "data", "bus_value"),
    [
        pytest.param(
            SERVICE_SET_COVER_TILT_POSITION, {ATTR_TILT_POSITION: 25}, 75, id="set"
        ),
        pytest.param(SERVICE_OPEN_COVER_TILT, {}, 0, id="open"),
        pytest.param(SERVICE_CLOSE_COVER_TILT, {}, 100, id="close"),
    ],
)
async def test_blind_tilt_commands(
    hass: HomeAssistant,
    real_setup: RealSetup,
    service: str,
    data: dict[str, int],
    bus_value: int,
) -> None:
    """Tilt actions send the bus tilt, where 0 = open."""
    _entry, client = await real_setup(router_with(_blind_controller()))

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {ATTR_ENTITY_ID: entity_id_of(hass, COVER_DOMAIN, COVER_UID), **data},
        blocking=True,
    )
    client.set_blindtilt.assert_awaited_once_with(TOUCH_ADDR, 4, bus_value)
