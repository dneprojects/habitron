"""Tests for the Habitron button platform."""

from unittest.mock import MagicMock

from habitron_client import HabitronError
import pytest

from custom_components.habitron.const import DOMAIN
from homeassistant.components.button import (
    DOMAIN as BUTTON_DOMAIN,
    SERVICE_PRESS,
    ButtonDeviceClass,
)
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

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
from .const import MOCK_UID

SPEECH_UID = f"{TOUCH_UID}_activate_voice_input"


async def _press(hass: HomeAssistant, unique_id: str) -> None:
    await hass.services.async_call(
        BUTTON_DOMAIN,
        SERVICE_PRESS,
        {ATTR_ENTITY_ID: entity_id_of(hass, BUTTON_DOMAIN, unique_id)},
        blocking=True,
    )


@pytest.mark.parametrize(
    ("unique_id", "method", "args"),
    [
        pytest.param(
            f"{MOCK_UID}_collective_command_1", "call_coll_command", (1,), id="coll"
        ),
        pytest.param(
            f"{TOUCH_UID}_direct_command_2",
            "call_dir_command",
            (TOUCH_ADDR, 2),
            id="direct",
        ),
        pytest.param(
            f"{TOUCH_UID}_vis_command_258",
            "call_vis_command",
            (TOUCH_ADDR, 258),
            id="visu",
        ),
        pytest.param(
            f"{TOUCH_UID}_counter_up_1",
            "inc_dec_counter",
            (TOUCH_ADDR, 1, 1),
            id="count up",
        ),
        pytest.param(
            f"{TOUCH_UID}_counter_down_1",
            "inc_dec_counter",
            (TOUCH_ADDR, 1, 2),
            id="count down",
        ),
        pytest.param(
            f"{TOUCH_UID}_restart", "module_restart", (TOUCH_ADDR,), id="module"
        ),
        pytest.param(f"{ROUTER_UID}_restart", "module_restart", (0,), id="router"),
        pytest.param(
            f"{ROUTER_UID}_restart_all_modules",
            "module_restart",
            (0xFF,),
            id="all modules",
        ),
        pytest.param(
            f"{ROUTER_UID}_restart_forward_table",
            "restart_fwd_tbl",
            (),
            id="forward table",
        ),
        pytest.param(
            f"{ROUTER_UID}_power_cycle_3", "power_cycle_channel", (3,), id="channel"
        ),
        pytest.param(f"{MOCK_UID}_restart", "hub_restart", (), id="hub restart"),
        pytest.param(f"{MOCK_UID}_reboot", "hub_reboot", (), id="hub reboot"),
    ],
)
async def test_button_commands(
    hass: HomeAssistant,
    real_setup: RealSetup,
    unique_id: str,
    method: str,
    args: tuple[int, ...],
) -> None:
    """Each button sends its bus command."""
    _entry, client = await real_setup(router_with(touch_controller()))

    await _press(hass, unique_id)
    getattr(client, method).assert_awaited_once_with(*args)


@pytest.mark.parametrize(
    ("unique_id", "name", "device_class"),
    [
        pytest.param(
            f"{MOCK_UID}_collective_command_1", "Router Cmd 1: All off", None, id="coll"
        ),
        pytest.param(
            f"{TOUCH_UID}_vis_command_258", "Touch VisCmd 1/2: Visu", None, id="visu"
        ),
        pytest.param(
            f"{TOUCH_UID}_counter_up_1", "Touch Count up 1: Counter", None, id="count"
        ),
        pytest.param(
            f"{ROUTER_UID}_power_cycle_3",
            "Router Power cycle router channel 3",
            None,
            id="channel",
        ),
        pytest.param(
            f"{TOUCH_UID}_restart",
            "Touch Reset",
            ButtonDeviceClass.RESTART,
            id="module reset",
        ),
        pytest.param(
            f"{ROUTER_UID}_restart_all_modules",
            "Router Reset all modules",
            ButtonDeviceClass.RESTART,
            id="all modules",
        ),
    ],
)
async def test_button_names_and_classes(
    hass: HomeAssistant,
    real_setup: RealSetup,
    unique_id: str,
    name: str,
    device_class: ButtonDeviceClass | None,
) -> None:
    """Buttons carry translated names; restarts are restart buttons."""
    await real_setup(router_with(touch_controller()))

    state = hass.states.get(entity_id_of(hass, BUTTON_DOMAIN, unique_id))
    assert state.attributes[ATTR_FRIENDLY_NAME] == name
    assert state.attributes.get(ATTR_DEVICE_CLASS) == device_class


async def test_button_error_is_translated(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A refused command raises a translated error."""
    _entry, client = await real_setup(router_with(touch_controller()))
    client.module_restart.side_effect = HabitronError("no answer")

    with pytest.raises(HomeAssistantError) as err:
        await _press(hass, f"{TOUCH_UID}_restart")
    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == "command_failed"


async def test_buttons_follow_hub_availability(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """Buttons are unavailable while the hub does not answer."""
    entry, _client = await real_setup(router_with(touch_controller()))

    entry.runtime_data.last_update_success = False
    entry.runtime_data.async_update_listeners()
    state = hass.states.get(entity_id_of(hass, BUTTON_DOMAIN, f"{MOCK_UID}_reboot"))
    assert state.state == STATE_UNAVAILABLE


async def test_speech_button_sends_activate(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """The speech button asks the panel's client to listen."""
    entry, _client = await real_setup(router_with(touch_controller()))
    provider = entry.runtime_data.ws_provider
    connection = MagicMock()
    satellite = MagicMock(recognition_disabled=False, entity_id="assist_satellite.x")
    provider.active_ws_connections[TOUCH_STREAM] = connection
    provider.assist_satellites[TOUCH_STREAM] = satellite

    await _press(hass, SPEECH_UID)
    connection.send_message.assert_called_once_with(
        {
            "type": "habitron/voice_activate_request",
            "payload": {"entity_id": "assist_satellite.x"},
        }
    )


@pytest.mark.parametrize(
    ("client_stream", "disabled", "key"),
    [
        pytest.param("other_5", False, "voice_no_client", id="no client"),
        pytest.param(TOUCH_STREAM, True, "voice_disabled", id="recognition disabled"),
    ],
)
async def test_speech_button_refuses_visibly(
    hass: HomeAssistant,
    real_setup: RealSetup,
    client_stream: str,
    disabled: bool,
    key: str,
) -> None:
    """A voice request that cannot be made raises instead of passing silently."""
    entry, _client = await real_setup(router_with(touch_controller()))
    provider = entry.runtime_data.ws_provider
    connection = MagicMock()
    provider.active_ws_connections[client_stream] = connection
    provider.assist_satellites[TOUCH_STREAM] = MagicMock(recognition_disabled=disabled)

    with pytest.raises(HomeAssistantError) as err:
        await _press(hass, SPEECH_UID)
    assert err.value.translation_key == key
    connection.send_message.assert_not_called()
