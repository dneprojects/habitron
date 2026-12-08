"""Tests for the Habitron binary_sensor platform (habitron_client v2 model)."""

from collections.abc import Awaitable, Callable
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import Area, Flag, Input, Module, Router, Sensor, SmartController
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.habitron import binary_sensor, event
from custom_components.habitron.binary_sensor import (
    HbtnState,
    InputSwitch,
    InputSwitchPush,
    ListeningStatusSensor,
    ModuleHealthSensor,
    MotionSensor,
    RainSensor,
    async_setup_entry,
)
from custom_components.habitron.const import DOMAIN
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, entity_registry as er

from .conftest import class_attr


def _module(uid: str = "MOD-1", name: str = "Mod", **kwargs) -> Module:
    """Build a v2 model module."""
    return Module(uid=uid, addr=5, typ=b"\x01\x02", name=name, **kwargs)


def _stub_write(entity) -> None:
    """Replace ``async_write_ha_state`` so handlers run without hass."""
    entity.async_write_ha_state = MagicMock()


@pytest.mark.parametrize(
    ("entity_class", "listeners"),
    [
        pytest.param(InputSwitch, 0, id="polled"),
        pytest.param(InputSwitchPush, 1, id="pushed"),
    ],
)
async def test_only_pushed_inputs_follow_their_member(
    hass: HomeAssistant, entity_class: type[InputSwitch], listeners: int
) -> None:
    """A polled input waits for the poll; a pushed one follows its member."""
    inp = Input(name="In 1", nmbr=0, type=1)
    entity = entity_class(inp, _module(inputs=[inp]), MagicMock(), 0)
    entity.hass = hass
    with patch(
        "homeassistant.helpers.update_coordinator."
        "CoordinatorEntity.async_added_to_hass",
        new=AsyncMock(),
    ):
        await entity.async_added_to_hass()
    assert len(inp._listeners) == listeners


@pytest.mark.parametrize(
    ("member_type", "enabled"),
    [pytest.param(1, True, id="enabled"), pytest.param(-1, False, id="disabled")],
)
def test_disabled_member_starts_disabled(member_type: int, enabled: bool) -> None:
    """A negative bus type marks a member the user switched off."""
    inp = Input(name="In 1", nmbr=0, type=member_type)
    entity = InputSwitch(inp, _module(inputs=[inp]), MagicMock(), 0)
    assert entity.entity_registry_enabled_default is enabled


def test_translation_keys_set() -> None:
    """Every state-based binary sensor exposes the icon translation key."""
    assert class_attr(InputSwitch, "_attr_translation_key") == "input_switch"
    assert class_attr(MotionSensor, "_attr_translation_key") == "motion"
    assert class_attr(RainSensor, "_attr_translation_key") == "rain"
    assert class_attr(HbtnState, "_attr_translation_key") == "hub_state"
    assert (
        class_attr(ListeningStatusSensor, "_attr_translation_key") == "listening_status"
    )


# ---------------------------------------------------------------------------
# InputSwitch
# ---------------------------------------------------------------------------


def test_input_switch_unique_id_and_state() -> None:
    """InputSwitch exposes a stable unique id and reflects the input value."""
    module = _module()
    module.inputs = [Input(name="Sw", nmbr=0, type=2, value=0)]
    entity = InputSwitch(module.inputs[0], module, MagicMock(), 0)
    assert entity.unique_id == "MOD-1_input_0"
    _stub_write(entity)
    entity._handle_coordinator_update()
    assert entity.is_on is False
    module.inputs[0].value = 1
    entity._handle_coordinator_update()
    assert entity.is_on is True


def test_input_switch_negative_type_disabled() -> None:
    """A negative input type disables the entity by default."""
    module = _module()
    inp = Input(name="Sw", nmbr=0, type=-2, value=0)
    module.inputs = [inp]
    entity = InputSwitch(inp, module, MagicMock(), 0)
    assert entity._attr_entity_registry_enabled_default is False


async def test_input_switch_push_listener_lifecycle() -> None:
    """InputSwitchPush subscribes/unsubscribes the input listener."""
    module = _module()
    inp = Input(name="Sw", nmbr=0, type=2, value=0)
    module.inputs = [inp]
    entity = InputSwitchPush(inp, module, MagicMock(), 0)
    with (
        patch(
            "homeassistant.helpers.update_coordinator."
            "CoordinatorEntity.async_added_to_hass",
            new=AsyncMock(),
        ),
    ):
        await entity.async_added_to_hass()
        assert len(inp._listeners) == 1
        entity._call_on_remove_callbacks()
        assert len(inp._listeners) == 0


# ---------------------------------------------------------------------------
# MotionSensor / RainSensor
# ---------------------------------------------------------------------------


def test_motion_sensor_state() -> None:
    """MotionSensor is on when the movement value is greater than zero."""
    module = _module()
    module.sensors = [Sensor(name="Movement", nmbr=0, type=2, value=0)]
    entity = MotionSensor(module.sensors[0], module, MagicMock(), 0)
    assert entity.unique_id == "MOD-1_motion"
    _stub_write(entity)
    entity._handle_coordinator_update()
    assert entity.is_on is False
    module.sensors[0].value = 5
    entity._handle_coordinator_update()
    assert entity.is_on is True


def test_rain_sensor_state() -> None:
    """RainSensor is on only for the rain marker value (74)."""
    module = _module()
    module.sensors = [Sensor(name="Rain", nmbr=0, type=0, value=0)]
    entity = RainSensor(module.sensors[0], module, MagicMock(), 0)
    assert entity.unique_id == "MOD-1_rain"
    _stub_write(entity)
    module.sensors[0].value = 74
    entity._handle_coordinator_update()
    assert entity.is_on is True
    module.sensors[0].value = 0
    entity._handle_coordinator_update()
    assert entity.is_on is False


# ---------------------------------------------------------------------------
# HbtnState (router system states)
# ---------------------------------------------------------------------------


def test_hbtn_state_reflects_flag_value() -> None:
    """HbtnState mirrors the router state member value."""
    router = Router(uid="ROUTER-1")
    state = Flag(name="System OK", nmbr=0, idx=0, value=0)
    router.states = [state]
    entity = HbtnState(state, router, MagicMock(), 0)
    assert entity.unique_id == "ROUTER-1_state_0"
    assert ("habitron", "ROUTER-1") in entity.device_info.identifiers
    _stub_write(entity)
    entity._handle_coordinator_update()
    assert entity.is_on is False
    state.value = 1
    entity._handle_coordinator_update()
    assert entity.is_on is True


async def test_hbtn_state_follows_its_member(hass: HomeAssistant) -> None:
    """A state the poll refreshes is written without a module change."""
    router = Router(uid="ROUTER-1")
    state = Flag(name="Mirror started", nmbr=1, idx=1, value=1)
    entity = HbtnState(state, router, MagicMock(), 0)
    entity.hass = hass
    _stub_write(entity)
    await entity.async_added_to_hass()

    state.value = 0
    state.notify()

    entity.async_write_ha_state.assert_called_once()
    assert entity.is_on is False


# ---------------------------------------------------------------------------
# ModuleHealthSensor (per-module operate-mode faults)
# ---------------------------------------------------------------------------


def test_module_health_sensor_state_and_attributes() -> None:
    """ModuleHealthSensor reflects the fault mask and lists active faults."""
    module = _module()
    entity = ModuleHealthSensor(module, MagicMock(), 0)
    assert entity.unique_id == "MOD-1_health"
    assert ("habitron", "MOD-1") in entity.device_info.identifiers
    # Healthy: off, no faults.
    assert entity.is_on is False
    assert entity.extra_state_attributes == {"fault_codes": [], "faults": []}
    # F1 (0x01) + F16 (0x10) active.
    module.health.value = 0x11
    assert entity.is_on is True
    assert entity.extra_state_attributes["fault_codes"] == ["F1", "F16"]
    assert entity.extra_state_attributes["faults"] == [
        "F1: Timeout Modulkommunikation",
        "F16: Fehler Leistungsteil",
    ]


async def test_module_health_push_listener_lifecycle() -> None:
    """ModuleHealthSensor subscribes/unsubscribes the health listener."""
    module = _module()
    entity = ModuleHealthSensor(module, MagicMock(), 0)
    with (
        patch(
            "homeassistant.helpers.update_coordinator."
            "CoordinatorEntity.async_added_to_hass",
            new=AsyncMock(),
        ),
        patch(
            "homeassistant.helpers.update_coordinator."
            "CoordinatorEntity.async_will_remove_from_hass",
            new=AsyncMock(),
        ),
    ):
        await entity.async_added_to_hass()
        assert len(module.health._listeners) == 1
        await entity.async_will_remove_from_hass()
        assert len(module.health._listeners) == 0


# ---------------------------------------------------------------------------
# ListeningStatusSensor
# ---------------------------------------------------------------------------


def test_listening_status_sensor_set_state() -> None:
    """ListeningStatusSensor toggles its state via set_listening_state."""
    module = _module(uid="MOD-MIC", name="Touch 1")
    entity = ListeningStatusSensor(module)
    assert entity.unique_id == "MOD-MIC_listening_status"
    assert entity.is_on is False
    _stub_write(entity)
    entity.set_listening_state(True)
    assert entity.is_on is True


# ---------------------------------------------------------------------------
# async_setup_entry
# ---------------------------------------------------------------------------


def _entry_for(router: Router) -> MagicMock:
    """Build a config entry whose runtime_data exposes router/coordinator."""
    entry = MagicMock()
    entry.runtime_data.router = router
    entry.runtime_data.coordinator = MagicMock()
    return entry


async def test_async_setup_entry_emits_entities(hass: HomeAssistant) -> None:
    """async_setup_entry creates input/motion/rain/listening + router state."""
    module = Module(
        uid="MOD-1",
        addr=5,
        typ=b"\x01\x04",
        name="Touch 1",
        mod_type="Smart Controller Touch",
    )
    module.inputs = [Input(name="Sw", nmbr=0, type=2, value=0)]
    module.sensors = [
        Sensor(name="Movement", nmbr=0, type=2, value=0),
        Sensor(name="Rain", nmbr=1, type=0, value=0),
    ]
    router = Router(uid="ROUTER-1")
    router.modules = [module]
    router.states = [Flag(name="System OK", nmbr=0, idx=0, value=1)]
    router.areas = [Area(nmbr=0, name="House")]
    entry = _entry_for(router)

    added: list = []
    await async_setup_entry(hass, entry, added.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry

    assert any(isinstance(e, InputSwitch) for e in added)
    assert any(isinstance(e, MotionSensor) for e in added)
    assert any(isinstance(e, RainSensor) for e in added)
    assert any(isinstance(e, ListeningStatusSensor) for e in added)
    assert any(isinstance(e, ModuleHealthSensor) for e in added)
    assert any(isinstance(e, HbtnState) for e in added)


async def test_states_are_right_right_after_setup(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """Closed inputs, rain and set router flags read on without a bus change."""
    module = _module()
    module.inputs = [Input(name="Window", nmbr=0, type=2, value=1)]
    module.sensors = [Sensor(name="Rain", nmbr=0, type=2, value=74)]
    router = Router(uid="rt_1")
    router.modules = [module]
    router.states = [Flag(name="System OK", nmbr=0, idx=0, type=1, value=1)]

    await real_setup(router)

    registry = er.async_get(hass)
    for unique_id in ("MOD-1_input_0", "MOD-1_rain", "rt_1_state_0"):
        entity_id = registry.async_get_entity_id("binary_sensor", DOMAIN, unique_id)
        assert entity_id is not None
        assert hass.states.get(entity_id).state == STATE_ON


async def test_switch_input_area_assigned(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """A switch input in another bus area lands in that HA area."""
    module = _module()
    module.inputs = [Input(name="Window", nmbr=0, type=2, value=0, area=5)]
    router = Router(uid="rt_1")
    router.modules = [module]
    router.areas = [Area(nmbr=5, name="Living Room")]

    await real_setup(router)

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("binary_sensor", DOMAIN, "MOD-1_input_0")
    assert entity_id is not None
    assert registry.async_get(entity_id).area_id == "living_room"


async def test_listening_sensor_follows_satellite(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """The listening sensor is on while the panel's satellite listens."""
    touch = SmartController(
        uid="MOD-T",
        addr=4,
        typ=b"\x01\x04",
        name="Touch",
        mod_type="Smart Controller Touch",
    )
    router = Router(uid="rt_1")
    router.modules = [touch]

    entry, _client = await real_setup(router)

    entity_id = er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, "MOD-T_listening_status"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == STATE_OFF
    provider = entry.runtime_data.ws_provider
    satellite = provider.assist_satellites[touch.stream_name]
    # Only a connected panel's satellite has a state to follow.
    provider.async_set_connection(touch.stream_name, MagicMock())

    satellite._internal_on_pipeline_event(PipelineEvent(PipelineEventType.STT_START))
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_ON

    satellite._internal_on_pipeline_event(PipelineEvent(PipelineEventType.INTENT_START))
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.parametrize(
    ("platform", "input_type", "unique_id"),
    [
        pytest.param(binary_sensor, 2, "MOD-1_input_0", id="switch"),
        pytest.param(event, 1, "MOD-1_event_0", id="pulse"),
    ],
)
async def test_deleted_area_is_not_recreated(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
    platform: ModuleType,
    input_type: int,
    unique_id: str,
) -> None:
    """An area the user deleted stays deleted when the platform sets up again."""
    module = _module()
    module.inputs = [Input(name="Window", nmbr=0, type=input_type, value=0, area=5)]
    router = Router(uid="rt_1")
    router.modules = [module]
    router.areas = [Area(nmbr=5, name="Living Room")]
    entry, _client = await real_setup(router)
    area_reg = ar.async_get(hass)
    assert area_reg.async_get_area("living_room") is not None

    area_reg.async_delete("living_room")
    await platform.async_setup_entry(hass, entry, lambda entities: None)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry

    assert area_reg.async_get_area("living_room") is None
    entity_id = er.async_get(hass).async_get_entity_id(
        platform.__name__.rsplit(".", 1)[-1], DOMAIN, unique_id
    )
    assert entity_id is not None
