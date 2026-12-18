"""Tests for the Habitron event platform (habitron_client v2 model)."""

from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import Finger, HbtnCommand, Input, Module, Router
import pytest

from custom_components.habitron.event import (
    EkeyUserEvent,
    FingerDetected,
    InputPressed,
    async_setup_entry,
)
from homeassistant.components.event import EventDeviceClass
from homeassistant.core import HomeAssistant


def _module(uid: str = "MOD-1", **kwargs) -> Module:
    return Module(uid=uid, addr=5, typ=b"\x01\x02", name="Mod", **kwargs)


# ---------------------------------------------------------------------------
# InputPressed
# ---------------------------------------------------------------------------


def test_input_pressed_fires_for_press_code() -> None:
    """A press code maps to the matching button event; the reset is ignored."""
    inp = Input(name="Btn", nmbr=0, type=1, value=0)
    entity = InputPressed(inp, _module(), MagicMock(), 0)
    entity._trigger_event = MagicMock()
    entity.async_write_ha_state = MagicMock()

    inp.value = 1  # single_press
    entity._handle_member_update()
    entity._trigger_event.assert_called_with("single_press")

    entity._trigger_event.reset_mock()
    inp.value = 0  # inactive reset -> ignored
    entity._handle_member_update()
    entity._trigger_event.assert_not_called()


async def test_input_pressed_listener_lifecycle() -> None:
    """The event entity subscribes/unsubscribes the input listener."""
    inp = Input(name="Btn", nmbr=0, type=1, value=0)
    entity = InputPressed(inp, _module(), MagicMock(), 0)
    with patch(
        "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
        new=AsyncMock(),
    ):
        await entity.async_added_to_hass()
    assert len(inp._listeners) == 1
    entity._call_on_remove_callbacks()
    assert len(inp._listeners) == 0


# ---------------------------------------------------------------------------
# Smart Com E finger events
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "access", ["granted", "user_disabled", "finger_disabled", "unknown"]
)
def test_finger_detected_fires_with_user_finger_and_outcome(access: str) -> None:
    """Every press fires the finger event, whatever its outcome."""
    finger = Finger(name="Finger", nmbr=0, type=2, user=5, value=3, access=access)
    entity = FingerDetected(finger, _module(), MagicMock(), 0)
    entity._trigger_event = MagicMock()
    entity.async_write_ha_state = MagicMock()

    entity._handle_member_update()

    entity._trigger_event.assert_called_with(
        "finger", {"user": "5", "finger": "3", "access": access}
    )
    assert entity.extra_state_attributes == {
        "last_user": 5,
        "last_finger": 3,
        "last_access": access,
    }


def test_finger_detected_ignores_the_reset() -> None:
    """The reset after a press is no press."""
    finger = Finger(name="Finger", nmbr=0, type=2, user=5)
    entity = FingerDetected(finger, _module(), MagicMock(), 0)
    entity._trigger_event = MagicMock()

    entity._handle_member_update()

    entity._trigger_event.assert_not_called()


def test_ekey_user_event_fires_for_its_released_finger() -> None:
    """EkeyUserEvent fires a finger-named event for its own user."""
    finger = Finger(name="Finger", nmbr=0, type=2, user=5, value=3, access="granted")
    entity = EkeyUserEvent(finger, _module(), MagicMock(), 0, 5, "Alice")
    entity._trigger_event = MagicMock()
    entity.async_write_ha_state = MagicMock()
    assert entity.unique_id == "MOD-1_ekey_user_5"

    entity._handle_member_update()

    entity._trigger_event.assert_called_with("left_middle", {"finger_id": 3})


@pytest.mark.parametrize(
    ("user", "access"),
    [
        pytest.param(6, "granted", id="other user"),
        pytest.param(5, "user_disabled", id="user disabled"),
        pytest.param(5, "finger_disabled", id="finger not released"),
        pytest.param(5, None, id="reset"),
    ],
)
def test_ekey_user_event_stays_silent(user: int, access: str | None) -> None:
    """Automations of a user never run for a press that was not let in."""
    finger = Finger(name="Finger", nmbr=0, type=2, user=user, value=3, access=access)
    entity = EkeyUserEvent(finger, _module(), MagicMock(), 0, 5, "Alice")
    entity._trigger_event = MagicMock()

    entity._handle_member_update()

    entity._trigger_event.assert_not_called()


# ---------------------------------------------------------------------------
# async_setup_entry
# ---------------------------------------------------------------------------


async def test_async_setup_entry_emits_events(hass: HomeAssistant) -> None:
    """Setup emits input-press events and ekey finger/user events."""
    btn_module = _module(uid="MOD-1")
    btn_module.inputs = [Input(name="Btn", nmbr=0, type=1, value=0)]
    ekey = Module(
        uid="MOD-EK", addr=6, typ=b"\x1e\x01", name="eKey", mod_type="Smart Com E"
    )
    ekey.fingers = [Finger(name="Finger", nmbr=0, type=2)]
    ekey.ids = [HbtnCommand(name="Alice", nmbr=5)]
    router = Router(uid="ROUTER-1")
    router.modules = [btn_module, ekey]
    router.areas = []
    entry = MagicMock()
    entry.runtime_data.router = router

    added: list = []
    await async_setup_entry(hass, entry, added.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry

    assert any(isinstance(e, InputPressed) for e in added)
    assert any(isinstance(e, FingerDetected) for e in added)
    assert any(isinstance(e, EkeyUserEvent) for e in added)


@pytest.mark.parametrize(
    ("code", "event_type"),
    [(1, "single_press"), (2, "long_press_start"), (3, "long_press_end")],
)
def test_input_pressed_uses_the_button_trigger_types(
    code: int, event_type: str
) -> None:
    """Press codes map onto the event types the core button triggers expect."""
    inp = Input(name="Btn", nmbr=0, type=1, value=code)
    entity = InputPressed(inp, _module(), MagicMock(), 0)
    entity._trigger_event = MagicMock()
    entity.async_write_ha_state = MagicMock()

    entity._handle_member_update()

    assert entity.event_types == ["single_press", "long_press_start", "long_press_end"]
    assert entity.device_class is EventDeviceClass.BUTTON
    entity._trigger_event.assert_called_once_with(event_type)


def test_fingerprint_events_are_no_buttons() -> None:
    """Fingerprint events must not show up as targets of the button triggers."""
    finger = Finger(name="Finger", nmbr=0)
    module = _module()
    assert FingerDetected(finger, module, MagicMock(), 0).device_class is None
    assert EkeyUserEvent(finger, module, MagicMock(), 1, 1, "Anna").device_class is None
