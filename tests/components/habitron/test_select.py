"""Tests for the Habitron select platform."""

from unittest.mock import patch

from habitron_client import HabitronError, HbtnCommand
import pytest
from pytest_homeassistant.common import mock_restore_cache

from custom_components.habitron.const import ATTR_MESSAGE_ID
from custom_components.habitron.select import user_mode_names
from homeassistant.components.select import (
    ATTR_OPTION,
    ATTR_OPTIONS,
    DOMAIN as SELECT_DOMAIN,
    SERVICE_SELECT_OPTION,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_FRIENDLY_NAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError

from .actuator_models import (
    ROUTER_UID,
    TOUCH_UID,
    RealSetup,
    entity_id_of,
    router_with,
    touch_controller,
)
from .const import MOCK_SMHUB_INFO, MOCK_UID

DAYTIME_UID = f"{TOUCH_UID}_daytime_mode"
ALARM_UID = f"{TOUCH_UID}_alarm_mode"
GROUP_UID = f"{TOUCH_UID}_group_mode"
ROUTER_DAYTIME_UID = f"{ROUTER_UID}_group_0_daytime_mode"
ROUTER_GROUP_UID = f"{ROUTER_UID}_group_0_mode"
MESSAGE_UID = f"{TOUCH_UID}_stored_message"


async def _select(hass: HomeAssistant, unique_id: str, option: str) -> None:
    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {
            ATTR_ENTITY_ID: entity_id_of(hass, SELECT_DOMAIN, unique_id),
            ATTR_OPTION: option,
        },
        blocking=True,
    )


async def test_mode_selects_state_names_and_options(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """Mode selects show the bus mode under translated names, without hub states."""
    await real_setup(router_with(touch_controller(), user1_name="Guest"))

    daytime = hass.states.get(entity_id_of(hass, SELECT_DOMAIN, DAYTIME_UID))
    group = hass.states.get(entity_id_of(hass, SELECT_DOMAIN, GROUP_UID))
    alarm = hass.states.get(entity_id_of(hass, SELECT_DOMAIN, ALARM_UID))
    assert daytime.state == "day"
    assert daytime.attributes[ATTR_OPTIONS] == ["day", "night"]
    assert daytime.attributes[ATTR_FRIENDLY_NAME] == "Touch Group 1 daytime"
    assert alarm.state == "off"
    assert group.state == "present"
    assert group.attributes[ATTR_OPTIONS] == [
        "absent",
        "present",
        "sleeping",
        "config",
        "vacation",
        "Guest",
        "user2",
    ]
    router_group = hass.states.get(entity_id_of(hass, SELECT_DOMAIN, ROUTER_GROUP_UID))
    assert router_group.attributes[ATTR_FRIENDLY_NAME] == "Router Group 0 mode"


@pytest.mark.parametrize(
    ("user1", "user2", "expected"),
    [
        pytest.param("Guest", "Kids", ("Guest", "Kids"), id="distinct names"),
        pytest.param("present", "Present", ("present 2", "Present 3"), id="fixed"),
        pytest.param("Guest", "guest", ("Guest", "guest 2"), id="same names"),
        pytest.param("", "\x00\x01", ("user1", "user2"), id="empty or unprintable"),
        pytest.param("update", "user1", ("update 2", "user1"), id="hub state"),
    ],
)
def test_user_mode_names_are_unique(
    user1: str, user2: str, expected: tuple[str, str]
) -> None:
    """User mode names never collide with a fixed option or with each other."""
    assert user_mode_names(user1, user2) == expected


async def test_colliding_user_names_still_set_up(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """User modes named like a fixed mode do not break the select."""
    _entry, client = await real_setup(
        router_with(touch_controller(), user1_name="present", user2_name="present")
    )
    entity_id = entity_id_of(hass, SELECT_DOMAIN, GROUP_UID)
    assert hass.states.get(entity_id).attributes[ATTR_OPTIONS][-2:] == [
        "present 2",
        "present 3",
    ]

    await _select(hass, GROUP_UID, "present 3")
    client.set_group_mode.assert_awaited_once_with(1, 96)


@pytest.mark.parametrize(
    ("unique_id", "option", "method", "args"),
    [
        pytest.param(DAYTIME_UID, "night", "set_daytime_mode", (1, False)),
        pytest.param(ROUTER_DAYTIME_UID, "day", "set_daytime_mode", (0, True)),
        pytest.param(ALARM_UID, "on", "set_alarm_mode", (1, True)),
        pytest.param(GROUP_UID, "absent", "set_group_mode", (1, 16)),
        pytest.param(ROUTER_GROUP_UID, "user1", "set_group_mode", (0, 80)),
    ],
)
async def test_mode_commands(
    hass: HomeAssistant,
    real_setup: RealSetup,
    unique_id: str,
    option: str,
    method: str,
    args: tuple[int, int | bool],
) -> None:
    """Each mode select addresses its group."""
    _entry, client = await real_setup(router_with(touch_controller()))

    await _select(hass, unique_id, option)
    getattr(client, method).assert_awaited_once_with(*args)


async def test_router_mode_follows_push(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A pushed group 0 mode reaches the router's selects at once."""
    router = router_with(touch_controller())
    await real_setup(router)

    router.mode.value = 0x32  # sleeping, night
    router.mode.notify()
    await hass.async_block_till_done()

    assert hass.states.get(
        entity_id_of(hass, SELECT_DOMAIN, ROUTER_GROUP_UID)
    ).state == ("sleeping")
    assert hass.states.get(
        entity_id_of(hass, SELECT_DOMAIN, ROUTER_DAYTIME_UID)
    ).state == ("night")


async def test_module_mode_ignores_uninitialised_value(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A 0 mode byte, reported while the hub starts, keeps the last option."""
    module = touch_controller()
    await real_setup(router_with(module))

    module.mode.value = 0
    module.mode.notify()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id_of(hass, SELECT_DOMAIN, GROUP_UID)).state == (
        "present"
    )


async def test_mode_select_follows_hub_availability(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """Mode selects are unavailable while the hub does not answer."""
    entry, _client = await real_setup(router_with(touch_controller()))

    entry.runtime_data.last_update_success = False
    entry.runtime_data.async_update_listeners()
    for unique_id in (DAYTIME_UID, ROUTER_GROUP_UID, MESSAGE_UID):
        state = hass.states.get(entity_id_of(hass, SELECT_DOMAIN, unique_id))
        assert state.state == STATE_UNAVAILABLE


async def test_mode_command_error_is_translated(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """A refused mode change raises a translated error."""
    _entry, client = await real_setup(router_with(touch_controller()))
    client.set_group_mode.side_effect = HabitronError("no answer")

    with pytest.raises(HomeAssistantError) as err:
        await _select(hass, GROUP_UID, "absent")
    assert err.value.translation_key == "command_failed"


async def test_logging_level_select(hass: HomeAssistant, real_setup: RealSetup) -> None:
    """A Raspberry Pi hub's log levels are known at startup and settable."""
    with patch.dict(
        MOCK_SMHUB_INFO["hardware"]["platform"], {"type": "Raspberry Pi 4 Model B"}
    ):
        entry, client = await real_setup(router_with(touch_controller()))
    level = entry.runtime_data.loglvl[0]
    level.value = 20
    level.notify()
    await hass.async_block_till_done()
    entity_id = entity_id_of(
        hass, SELECT_DOMAIN, f"{MOCK_UID}_log_level_{level.name.split()[-1].lower()}"
    )
    assert hass.states.get(entity_id).state == "info"

    await hass.services.async_call(
        SELECT_DOMAIN,
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: entity_id, ATTR_OPTION: "error"},
        blocking=True,
    )
    client.set_log_level.assert_awaited_once_with(level.nmbr, 40)


async def test_stored_message_select(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """The list starts on the first message and records a choice without sending."""
    module = touch_controller()
    module.messages = [
        HbtnCommand(name="Alarm", nmbr=3),
        HbtnCommand(name="Bell", nmbr=7),
    ]
    _entry, client = await real_setup(router_with(module))
    entity_id = entity_id_of(hass, SELECT_DOMAIN, MESSAGE_UID)
    assert hass.states.get(entity_id).state == "3: Alarm"
    assert hass.states.get(entity_id).attributes[ATTR_MESSAGE_ID] == 3

    await _select(hass, MESSAGE_UID, "7: Bell")
    state = hass.states.get(entity_id)
    assert state.state == "7: Bell"
    assert state.attributes[ATTR_MESSAGE_ID] == 7
    client.send_message.assert_not_awaited()


@pytest.mark.parametrize(
    ("stored", "restored"),
    [
        pytest.param("7: Bell", "7: Bell", id="still offered"),
        pytest.param("9: Gone", "3: Alarm", id="no longer offered"),
    ],
)
async def test_stored_message_select_restore(
    hass: HomeAssistant, real_setup: RealSetup, stored: str, restored: str
) -> None:
    """A restored choice is kept only while the module still offers it."""
    mock_restore_cache(hass, [State("select.house_touch_messages_list", stored)])
    module = touch_controller()
    module.messages = [
        HbtnCommand(name="Alarm", nmbr=3),
        HbtnCommand(name="Bell", nmbr=7),
    ]
    await real_setup(router_with(module))

    assert hass.states.get("select.house_touch_messages_list").state == restored
