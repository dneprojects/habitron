"""Tests for the Habitron sensor platform."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from habitron_client import (
    Area,
    Diagnostic,
    Module,
    Router,
    Sensor,
    SmartHub,
    async_build_hub,
)
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.habitron.const import DOMAIN, SCAN_INTERVAL
from custom_components.habitron.coordinator import HbtnCoordinator
from custom_components.habitron.sensor import (
    AIRQUALITY_DESCRIPTION,
    CURRENT_DESCRIPTION,
    HUMIDITY_DESCRIPTION,
    ILLUMINANCE_DESCRIPTION,
    TIMEOUT_DESCRIPTION,
    VOLTAGE_DESCRIPTION,
    WIND_DESCRIPTION,
    EKeyFingerNameSensor,
    EKeyUserNameSensor,
    HbtnDescribedSensor,
    HbtnSensorEntityDescription,
)
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import MOCK_HOST, MOCK_SMHUB_INFO, MOCK_UID


def _make_module(uid: str = "MOD-1") -> MagicMock:
    """Build a stub module with the dataset attributes the sensor reads."""
    mod = MagicMock()
    mod.uid = uid
    mod.sensors = {}
    mod.chan_currents = {}
    mod.voltages = {}
    mod.chan_timeouts = {}
    mod.diags = {}
    mod.analogins = {}
    mod.logic = {}
    return mod


# Raw bus role code for a diagnostic member. The integration asks the library
# (``BusMember.is_diagnostic``) instead of comparing against this; here it is
# test data, building descriptors that the code under test must classify.
TYPE_DIAG_CODE = 10


def _make_sensor_descriptor(name: str = "Humidity", type_: int = 1) -> MagicMock:
    """Build a stub IfDescriptor.

    ``is_diagnostic`` mirrors what ``BusMember`` derives from ``type``. A bare
    MagicMock would hand back a truthy attribute for every descriptor, so every
    sensor would look diagnostic.
    """
    desc = MagicMock()
    desc.nmbr = 0
    desc.name = name
    desc.type = type_
    desc.is_diagnostic = abs(type_) == TYPE_DIAG_CODE
    return desc


def _make_value(value: float) -> MagicMock:
    """Build a stub sensor value object."""
    s = MagicMock()
    s.value = value
    return s


def test_humidity_description_attributes() -> None:
    """Humidity description carries device class + unit + value_fn."""
    assert HUMIDITY_DESCRIPTION.device_class is SensorDeviceClass.HUMIDITY
    assert HUMIDITY_DESCRIPTION.native_unit_of_measurement == "%"
    assert HUMIDITY_DESCRIPTION.value_fn is not None
    assert HUMIDITY_DESCRIPTION.diag_check is False


def test_wind_description_carries_translation_key() -> None:
    """Wind description points at the icon-translation key."""
    assert WIND_DESCRIPTION.translation_key == "wind"
    assert WIND_DESCRIPTION.device_class is SensorDeviceClass.WIND_SPEED
    assert WIND_DESCRIPTION.suggested_display_precision == 1


@pytest.mark.parametrize(
    ("description", "expected_dc"),
    [
        (HUMIDITY_DESCRIPTION, SensorDeviceClass.HUMIDITY),
        (ILLUMINANCE_DESCRIPTION, SensorDeviceClass.ILLUMINANCE),
        (WIND_DESCRIPTION, SensorDeviceClass.WIND_SPEED),
        # Air quality is a percentage index, not the standard AQI; no device class.
        (AIRQUALITY_DESCRIPTION, None),
        (CURRENT_DESCRIPTION, SensorDeviceClass.CURRENT),
        (VOLTAGE_DESCRIPTION, SensorDeviceClass.VOLTAGE),
    ],
)
def test_descriptions_have_expected_device_class(
    description: HbtnSensorEntityDescription,
    expected_dc: SensorDeviceClass | None,
) -> None:
    """Every description targets the right device class."""
    assert description.device_class is expected_dc


def test_diag_check_flagged_descriptions() -> None:
    """Current/Voltage/Timeout opt into the DIAG fallback."""
    assert CURRENT_DESCRIPTION.diag_check is True
    assert VOLTAGE_DESCRIPTION.diag_check is True
    assert TIMEOUT_DESCRIPTION.diag_check is True
    # Wind/Humidity etc. do not.
    assert WIND_DESCRIPTION.diag_check is False


def test_described_sensor_marks_diagnostic_entity_when_flagged() -> None:
    """A sensor whose descriptor type is DIAG is hidden by default."""
    module = _make_module()
    sensor_desc = _make_sensor_descriptor(name="Iload", type_=TYPE_DIAG_CODE)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDescribedSensor(module, sensor_desc, coord, 0, CURRENT_DESCRIPTION)
    assert entity.entity_description is CURRENT_DESCRIPTION
    assert entity._attr_entity_registry_enabled_default is False


def test_described_sensor_not_diagnostic_for_normal_type() -> None:
    """A non-DIAG type stays user-visible."""
    module = _make_module()
    sensor_desc = _make_sensor_descriptor(type_=1)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDescribedSensor(module, sensor_desc, coord, 0, HUMIDITY_DESCRIPTION)
    # ``_attr_entity_registry_enabled_default`` is the SensorEntity
    # default (True / unset) for normal entities.
    assert getattr(entity, "_attr_entity_registry_enabled_default", True) is not False


def test_described_sensor_value_fn_humidity() -> None:
    """value_fn reads from ``module.sensors`` for Humidity."""
    module = _make_module()
    module.sensors[0] = _make_value(42.0)
    sensor_desc = _make_sensor_descriptor()
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDescribedSensor(module, sensor_desc, coord, 0, HUMIDITY_DESCRIPTION)
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 42.0


def test_described_sensor_value_fn_current_from_chan_currents() -> None:
    """value_fn for Current reads from ``module.chan_currents``."""
    module = _make_module()
    module.chan_currents[0] = _make_value(1.25)
    sensor_desc = _make_sensor_descriptor(type_=1)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDescribedSensor(module, sensor_desc, coord, 0, CURRENT_DESCRIPTION)
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 1.25


def test_described_sensor_value_fn_voltage_from_voltages() -> None:
    """value_fn for Voltage reads from ``module.voltages``."""
    module = _make_module()
    module.voltages[0] = _make_value(231.5)
    sensor_desc = _make_sensor_descriptor(type_=1)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDescribedSensor(module, sensor_desc, coord, 0, VOLTAGE_DESCRIPTION)
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 231.5


def test_described_sensor_value_fn_timeout_from_chan_timeouts() -> None:
    """value_fn for Timeout reads from ``module.chan_timeouts``."""
    module = _make_module()
    module.chan_timeouts[0] = _make_value(7)
    sensor_desc = _make_sensor_descriptor(type_=1)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDescribedSensor(module, sensor_desc, coord, 0, TIMEOUT_DESCRIPTION)
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 7


@pytest.mark.parametrize(
    ("description", "source"),
    [
        (CURRENT_DESCRIPTION, "chan_currents"),
        (VOLTAGE_DESCRIPTION, "voltages"),
        (TIMEOUT_DESCRIPTION, "chan_timeouts"),
    ],
)
async def test_router_sensor_subscribes_to_member(
    description: object,
    source: str,
) -> None:
    """Router telemetry push-subscribes to its member on add and removal.

    The library refreshes router status on every poll independently of the
    compact-status CRC, so a coordinator-only sensor (always_update=False)
    would otherwise leave current/voltage/timeout stale.
    """
    module = _make_module()
    getattr(module, source)[0] = MagicMock()
    sensor_desc = _make_sensor_descriptor(type_=1)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDescribedSensor(module, sensor_desc, coord, 0, description)
    with patch(
        "homeassistant.helpers.update_coordinator."
        "CoordinatorEntity.async_added_to_hass",
        new=AsyncMock(),
    ):
        await entity.async_added_to_hass()
    getattr(module, source)[0].add_listener.assert_called_once()

    entity._call_on_remove_callbacks()
    getattr(module, source)[0].remove_listener.assert_called_once()


def test_described_sensor_inherits_measurement_state_class() -> None:
    """All described sensors are MEASUREMENT state-class (inherited from base)."""
    module = _make_module()
    sensor_desc = _make_sensor_descriptor()
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDescribedSensor(module, sensor_desc, coord, 0, HUMIDITY_DESCRIPTION)
    # State class comes from HbtnSensor base.
    assert entity._attr_state_class is SensorStateClass.MEASUREMENT


@pytest.mark.parametrize(
    "description",
    [
        HUMIDITY_DESCRIPTION,
        ILLUMINANCE_DESCRIPTION,
        WIND_DESCRIPTION,
        AIRQUALITY_DESCRIPTION,
    ],
)
def test_module_sensor_unique_id_has_no_key_suffix(
    description: HbtnSensorEntityDescription,
) -> None:
    """Per-module described sensors MUST keep the bare ``Mod_{uid}_snsr{n}`` id.

    Regression guard for the 3.1.0b1 rename: these sensors have a distinct
    ``nmbr``, so the description key must NOT be appended. Appending it changes
    the unique_id, which re-registers the entity and lets HA 2026.6 rewrite its
    entity_id. If this fails, a unique_id format change is about to break
    existing installs — add an entity-registry migration, do not just retune it.
    """
    module = _make_module()
    sensor_desc = _make_sensor_descriptor()
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDescribedSensor(module, sensor_desc, coord, 0, description)
    assert description.disambiguate is False
    assert entity.unique_id == f"{module.uid}_{description.key}"


@pytest.mark.parametrize(
    "description",
    [CURRENT_DESCRIPTION, VOLTAGE_DESCRIPTION, TIMEOUT_DESCRIPTION],
)
def test_router_sensor_unique_id_keeps_key_suffix(
    description: HbtnSensorEntityDescription,
) -> None:
    """Router streams share a key, so the member number tells them apart."""
    module = _make_module()
    sensor_desc = _make_sensor_descriptor(type_=1)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDescribedSensor(module, sensor_desc, coord, 0, description)
    assert description.disambiguate is True
    assert entity.unique_id == f"{module.uid}_{description.key}_0"


# Note: the full-integration setup smoke test lives in test_init once every
# platform is migrated (it loads all platforms via ``setup_integration``).


# ---------- Additional tests for non-described sensor classes ----------


from custom_components.habitron.sensor import (  # noqa: E402
    AnalogSensor,
    EKeySensorFngr,
    EKeySensorId,
    FrequencySensor,
    HbtnDiagSensor,
    HbtnSensor,
    LogicSensor,
    PercSensor,
    StatusSensor,
    TemperatureDSensor,
    TemperatureSensor,
)


def _make_hbtnsensor_module() -> MagicMock:
    """Build a fuller stub module with all sensor source lists populated."""
    mod = _make_module()
    mod.sensors[0] = _make_value(23.5)
    mod.analogins[0] = _make_value(75)
    mod.logic = {0: _make_value(42)}
    mod.diags = {0: _make_value(99.9)}
    return mod


def test_hbtnsensor_base_init_and_update() -> None:
    """Base HbtnSensor stores module, unique_id, name and reads from sensors."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name="Temperature", type_=1)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnSensor(mod, desc, coord, 5)
    entity.async_write_ha_state = MagicMock()
    # The base class no longer names anything; each concrete class does.
    assert entity.unique_id is None
    assert entity.name == "Temperature"
    assert entity._attr_state_class is SensorStateClass.MEASUREMENT
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 23.5


def test_temperature_sensor_disables_temperature_ext() -> None:
    """A ``Temperature ext.`` sensor is disabled by default."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name="Temperature ext.")
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = TemperatureSensor(mod, desc, coord, 0)
    assert entity._attr_entity_registry_enabled_default is False
    assert entity._attr_device_class is SensorDeviceClass.TEMPERATURE


def test_temperature_sensor_normal_stays_enabled() -> None:
    """A regular temperature sensor stays enabled by default."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name="Temperature")
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = TemperatureSensor(mod, desc, coord, 0)
    assert getattr(entity, "_attr_entity_registry_enabled_default", True) is not False


def test_analog_sensor_unique_id_and_value() -> None:
    """AnalogSensor uses an adin-prefixed unique id and reads analogins."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name="Analog 1")
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = AnalogSensor(mod, desc, coord, 0)
    entity.async_write_ha_state = MagicMock()
    assert entity.unique_id == "MOD-1_analog_in_0"
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 75


def test_ekey_sensor_id_unique_id_and_passthrough() -> None:
    """EKeySensorId is a simple sensor exposing the raw identifier value."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name="Identifier")
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = EKeySensorId(mod, desc, coord, 0)
    entity.async_write_ha_state = MagicMock()
    assert entity.unique_id == "MOD-1_ekey_identifier"
    assert entity._attr_name == "Identifier Value"
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 23.5


def test_ekey_sensor_fngr_unique_id_and_passthrough() -> None:
    """EKeySensorFngr exposes the raw finger value via the base updater."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name="Finger")
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = EKeySensorFngr(mod, desc, coord, 0)
    entity.async_write_ha_state = MagicMock()
    assert entity.unique_id == "MOD-1_ekey_finger"
    assert entity._attr_name == "Finger Value"
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 23.5


def test_hbtn_diag_sensor_disabled_by_default() -> None:
    """HbtnDiagSensor entities are diagnostic and disabled by default."""
    mod = _make_hbtnsensor_module()
    diag = _make_sensor_descriptor(name="CPU")
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDiagSensor(mod, diag, coord, 0)
    entity.async_write_ha_state = MagicMock()
    assert entity._attr_entity_registry_enabled_default is False
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 99.9


def test_temperature_d_sensor_attributes() -> None:
    """TemperatureDSensor is a Celsius diagnostic temperature."""
    mod = _make_hbtnsensor_module()
    diag = _make_sensor_descriptor(name="PowerTemp")
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = TemperatureDSensor(mod, diag, coord, 0)
    assert entity._attr_device_class is SensorDeviceClass.TEMPERATURE
    assert entity.unique_id == "MOD-1_power_temperature"


def test_status_sensor_icon_flips_on_value() -> None:
    """StatusSensor toggles its icon based on the value."""
    mod = _make_hbtnsensor_module()
    diag = _make_sensor_descriptor(name="Status")
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = StatusSensor(mod, diag, coord, 0)
    entity.async_write_ha_state = MagicMock()
    # value > 0 → disconnect icon
    mod.diags[0].value = 1
    entity._handle_coordinator_update()
    assert entity._attr_icon == "mdi:lan-disconnect"
    # value 0 → check icon
    mod.diags[0].value = 0
    entity._handle_coordinator_update()
    assert entity._attr_icon == "mdi:lan-check"


def test_logic_sensor_unique_id_and_update() -> None:
    """LogicSensor reads from module.logic and unique-ids itself."""
    mod = _make_hbtnsensor_module()
    logic_desc = MagicMock()
    logic_desc.nmbr = 0
    logic_desc.idx = 0
    logic_desc.name = "Counter"
    logic_desc.type = 5
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = LogicSensor(mod, logic_desc, coord, 0)
    entity.async_write_ha_state = MagicMock()
    assert entity.unique_id == "MOD-1_logic_0"
    assert entity._attr_name == "Cnt1: Counter"
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 42


@pytest.mark.parametrize(
    ("name", "expected_icon"),
    [
        ("memory usage", "mdi:memory"),
        ("disk usage", "mdi:harddisk"),
        ("cpu load", "mdi:timer-alert-outline"),
        ("some other", "mdi:percent-circle-outline"),
    ],
)
def test_perc_sensor_icon_by_name(name: str, expected_icon: str) -> None:
    """PercSensor picks an icon based on its name prefix."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name=name, type_=1)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = PercSensor(mod, desc, coord, 0)
    assert entity._attr_icon == expected_icon


@pytest.mark.parametrize(
    ("readings_ok", "expected"),
    [pytest.param(True, True, id="fresh"), pytest.param(False, False, id="stale")],
)
def test_hub_reading_unavailable_while_the_host_query_fails(
    readings_ok: bool, expected: bool
) -> None:
    """A hub reading reports itself unavailable once its query stops answering.

    The host poll swallows its errors so a hiccup cannot take the bus entities
    down with it; the cost is that the last value would stand forever, looking
    live. Only the hub's readings follow that poll -- a bus sensor built from
    the same class is untouched by it.
    """
    hub = MagicMock(spec=HbtnCoordinator)
    hub.host_readings_ok = readings_ok
    hub.last_update_success = True
    desc = _make_sensor_descriptor(name="Memory usage", type_=1)

    host_entity = PercSensor(hub, desc, hub, 0)
    assert host_entity.available is expected

    coord = MagicMock(spec=HbtnCoordinator)
    coord.last_update_success = True
    bus_entity = PercSensor(_make_hbtnsensor_module(), desc, coord, 0)
    assert bus_entity.available is True


def test_perc_sensor_diag_branch() -> None:
    """A diagnostic PercSensor reads from diags rather than sensors."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name="cpu load", type_=TYPE_DIAG_CODE)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = PercSensor(mod, desc, coord, 0)
    entity.async_write_ha_state = MagicMock()
    assert entity._attr_entity_category is not None
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 99.9


@pytest.mark.parametrize(
    ("name", "expected_icon"),
    [
        ("cpu frequency", "mdi:clock-fast"),
        ("zigbee", "mdi:sine-wave"),
    ],
)
def test_frequency_sensor_icon_by_name(name: str, expected_icon: str) -> None:
    """FrequencySensor picks an icon based on its name."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name=name, type_=1)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = FrequencySensor(mod, desc, coord, 0)
    assert entity._attr_icon == expected_icon
    assert entity._attr_device_class is SensorDeviceClass.FREQUENCY


def test_frequency_sensor_diag_branch() -> None:
    """A diagnostic FrequencySensor reads from diags rather than sensors."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name="cpu frequency", type_=TYPE_DIAG_CODE)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = FrequencySensor(mod, desc, coord, 0)
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 99.9


# ---------- Tests covering async_added/async_will_remove + setup_entry ----------


from habitron_client import SmartController  # noqa: E402

from custom_components.habitron.sensor import (  # noqa: E402
    HabitronClientSensor,
    LogicSensorPush,
    async_setup_entry,
)


def test_hbtnsensor_device_info_links_module() -> None:
    """HbtnSensor.device_info points at the module uid."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor()
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnSensor(mod, desc, coord, 0)
    assert ("habitron", "MOD-1") in entity.device_info["identifiers"]


def test_hbtn_diag_sensor_device_info_links_module() -> None:
    """HbtnDiagSensor.device_info points at the module uid."""
    mod = _make_hbtnsensor_module()
    diag = _make_sensor_descriptor()
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = HbtnDiagSensor(mod, diag, coord, 0)
    assert ("habitron", "MOD-1") in entity.device_info["identifiers"]


def _logic_member() -> MagicMock:
    logic = _make_sensor_descriptor(name="Counter")
    logic.idx = 0
    logic.type = 5
    return logic


def _host_coordinator() -> MagicMock:
    """A coordinator standing in for the hub, as the platform passes it."""
    hub = MagicMock(spec=HbtnCoordinator)
    hub.uid = "HUB-1"
    hub.host_diags_valid = True
    hub.sensors = {0: _make_value(40.0)}
    hub.diags = {0: _make_value(1500)}
    return hub


@pytest.mark.parametrize(
    ("entity_cls", "make_owner", "make_member"),
    [
        pytest.param(AnalogSensor, _make_hbtnsensor_module, _make_sensor_descriptor),
        pytest.param(EKeySensorId, _make_hbtnsensor_module, _make_sensor_descriptor),
        pytest.param(EKeySensorFngr, _make_hbtnsensor_module, _make_sensor_descriptor),
        pytest.param(LogicSensorPush, _make_hbtnsensor_module, _logic_member),
        pytest.param(
            PercSensor,
            _host_coordinator,
            lambda: _make_sensor_descriptor(name="Memory usage", type_=2),
            id="PercSensor-host",
        ),
        pytest.param(
            FrequencySensor,
            _host_coordinator,
            lambda: _make_sensor_descriptor(name="CPU Frequency", type_=TYPE_DIAG_CODE),
            id="FrequencySensor-host",
        ),
        pytest.param(
            TemperatureDSensor,
            _host_coordinator,
            lambda: _make_sensor_descriptor(
                name="CPU Temperature", type_=TYPE_DIAG_CODE
            ),
            id="TemperatureDSensor-host",
        ),
    ],
)
async def test_push_sensor_listener_lifecycle(
    entity_cls: type[HbtnSensor | HbtnDiagSensor],
    make_owner: Callable[[], MagicMock],
    make_member: Callable[[], MagicMock],
) -> None:
    """Push sensors subscribe on add and unsubscribe through the on-remove callbacks.

    The on-remove callbacks also run when adding the entity fails after it
    subscribed; ``async_will_remove_from_hass`` does not.
    """
    owner = make_owner()
    member = make_member()
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = entity_cls(owner, member, coord, 0)
    with patch(
        "homeassistant.helpers.update_coordinator."
        "CoordinatorEntity.async_added_to_hass",
        new=AsyncMock(),
    ):
        await entity.async_added_to_hass()
    member.add_listener.assert_called_once_with(entity._handle_coordinator_update)

    entity._call_on_remove_callbacks()
    member.remove_listener.assert_called_once_with(entity._handle_coordinator_update)


async def test_bus_power_temperature_is_not_subscribed() -> None:
    """Only the hub's readings bypass the CRC; a module diag follows the coordinator."""
    diag = _make_sensor_descriptor(name="PowerTemp", type_=TYPE_DIAG_CODE)
    entity = TemperatureDSensor(
        _make_hbtnsensor_module(), diag, MagicMock(spec=DataUpdateCoordinator), 0
    )
    with patch(
        "homeassistant.helpers.update_coordinator."
        "CoordinatorEntity.async_added_to_hass",
        new=AsyncMock(),
    ):
        await entity.async_added_to_hass()
    diag.add_listener.assert_not_called()


def test_perc_sensor_normal_branch_reads_sensors() -> None:
    """PercSensor for a non-DIAG type reads from module.sensors."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name="memory free", type_=1)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = PercSensor(mod, desc, coord, 0)
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 23.5


def test_frequency_sensor_normal_branch_reads_sensors() -> None:
    """FrequencySensor for a non-DIAG type reads from module.sensors."""
    mod = _make_hbtnsensor_module()
    desc = _make_sensor_descriptor(name="cpu frequency", type_=1)
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = FrequencySensor(mod, desc, coord, 0)
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    assert entity._attr_native_value == 23.5


def test_habitron_client_sensor_init_battery_keys() -> None:
    """HabitronClientSensor wires battery-class kwargs into MEASUREMENT state."""
    mod = MagicMock()
    mod.uid = "MOD-T"
    mod.stream_name = "touch_1"
    entity = HabitronClientSensor(
        mod,
        "battery_level",
        "Battery Level",
        SensorDeviceClass.BATTERY,
        "%",
        None,
        0,
    )
    assert entity.unique_id == "MOD-T_client_battery_level"
    assert entity._attr_state_class is SensorStateClass.MEASUREMENT
    assert entity._target_stream_name == "touch_1"


def test_habitron_client_sensor_init_text_metric_keeps_no_unit() -> None:
    """Text-only kwargs (no device class, no unit) skip the MEASUREMENT class."""
    mod = MagicMock()
    mod.uid = "MOD-T"
    mod.stream_name = None
    entity = HabitronClientSensor(
        mod,
        "battery_health",
        "Battery Health",
        None,
        None,
        "mdi:battery-heart-variant",
        None,
    )
    assert entity._attr_icon == "mdi:battery-heart-variant"
    assert (
        getattr(entity, "_attr_state_class", None) is not SensorStateClass.MEASUREMENT
    )


def test_habitron_client_sensor_device_info() -> None:
    """HabitronClientSensor exposes its module uid as device identifier."""
    mod = MagicMock()
    mod.uid = "MOD-T"
    mod.stream_name = "touch_1"
    entity = HabitronClientSensor(
        mod,
        "voltage",
        "Battery Voltage",
        SensorDeviceClass.VOLTAGE,
        "V",
        None,
        2,
    )
    assert ("habitron", "MOD-T") in entity.device_info["identifiers"]


def test_habitron_client_sensor_handle_event_other_stream_skipped() -> None:
    """An event for another stream is ignored."""
    mod = MagicMock()
    mod.uid = "MOD-T"
    mod.stream_name = "touch_1"
    entity = HabitronClientSensor(
        mod,
        "voltage",
        "V",
        SensorDeviceClass.VOLTAGE,
        "V",
        None,
        2,
    )
    entity.async_write_ha_state = MagicMock()
    event = MagicMock()
    event.data = {"stream_name": "other", "data": {"voltage": 12.5}}
    entity._handle_device_update(event)
    entity.async_write_ha_state.assert_not_called()


def test_habitron_client_sensor_handle_event_missing_data_skipped() -> None:
    """An event without ``data`` is ignored."""
    mod = MagicMock()
    mod.uid = "MOD-T"
    mod.stream_name = "touch_1"
    entity = HabitronClientSensor(
        mod,
        "voltage",
        "V",
        SensorDeviceClass.VOLTAGE,
        "V",
        None,
        2,
    )
    entity.async_write_ha_state = MagicMock()
    event = MagicMock()
    event.data = {"stream_name": "touch_1"}
    entity._handle_device_update(event)
    entity.async_write_ha_state.assert_not_called()


def test_habitron_client_sensor_handle_event_writes_state() -> None:
    """A matching event updates the cached value and writes state."""
    mod = MagicMock()
    mod.uid = "MOD-T"
    mod.stream_name = "touch_1"
    entity = HabitronClientSensor(
        mod,
        "voltage",
        "V",
        SensorDeviceClass.VOLTAGE,
        "V",
        None,
        2,
    )
    entity.async_write_ha_state = MagicMock()
    event = MagicMock()
    event.data = {"stream_name": "touch_1", "data": {"voltage": 12.5}}
    entity._handle_device_update(event)
    assert entity._attr_native_value == 12.5


async def test_habitron_client_sensor_async_added_listens_for_bus_event(
    hass: HomeAssistant,
) -> None:
    """async_added_to_hass subscribes to ``habitron_device_update``."""
    mod = MagicMock()
    mod.uid = "MOD-T"
    mod.stream_name = "touch_1"
    entity = HabitronClientSensor(
        mod,
        "voltage",
        "V",
        SensorDeviceClass.VOLTAGE,
        "V",
        None,
        2,
    )
    entity.hass = hass
    entity.async_on_remove = MagicMock()
    await entity.async_added_to_hass()
    entity.async_on_remove.assert_called()


async def test_async_setup_entry_emits_all_sensor_types(hass: HomeAssistant) -> None:
    """async_setup_entry creates the broad mix of sensor entities."""
    # HbtnCoordinator-level sensors
    mem = MagicMock()
    mem.name = "Memory usage"
    mem.nmbr = 0
    mem.type = 1
    disk = MagicMock()
    disk.name = "Disk usage"
    disk.nmbr = 1
    disk.type = 1
    cpu_freq = MagicMock()
    cpu_freq.name = "CPU Frequency"
    cpu_freq.nmbr = 0
    cpu_freq.type = 1
    cpu_load = MagicMock()
    cpu_load.name = "CPU load"
    cpu_load.nmbr = 1
    cpu_load.type = 1
    cpu_temp = MagicMock()
    cpu_temp.name = "CPU Temperature"
    cpu_temp.nmbr = 2
    cpu_temp.type = 1

    # Module-level sensors
    temp = MagicMock()
    temp.name = "Temperature"
    temp.nmbr = 0
    temp.type = 1
    hum = MagicMock()
    hum.name = "Humidity"
    hum.nmbr = 1
    hum.type = 1
    illum = MagicMock()
    illum.name = "Illuminance"
    illum.nmbr = 2
    illum.type = 1
    wind = MagicMock()
    wind.name = "Wind"
    wind.nmbr = 3
    wind.type = 1
    air = MagicMock()
    air.name = "Airquality"
    air.nmbr = 4
    air.type = 1
    ident = MagicMock()
    ident.name = "Identifier"
    ident.nmbr = 5
    ident.type = 1
    finger = MagicMock()
    finger.name = "Finger"
    finger.nmbr = 6
    finger.type = 1
    ain = MagicMock()
    ain.name = "AIn 1"
    ain.nmbr = 0
    ain.type = 3
    ain.area = 0
    logic = MagicMock()
    logic.nmbr = 0
    logic.idx = 0
    logic.name = "Cnt"
    logic.type = 5
    status = MagicMock()
    status.name = "Status"
    status.nmbr = 0
    status.type = 1
    power_temp = MagicMock()
    power_temp.name = "PowerTemp"
    power_temp.nmbr = 1
    power_temp.type = 1

    mod = MagicMock(spec=SmartController)
    mod.uid = "MOD-1"
    mod.mod_type = "Smart Controller Touch"
    mod.typ = b"\x01\x03"
    mod.area = 0
    mod.sensors = [temp, hum, illum, wind, air, ident, finger]
    mod.analogins = [ain]
    mod.logic = [logic]
    mod.diags = [status, power_temp]
    mod.stream_name = "touch_1"

    coordinator = MagicMock()
    coordinator.sensors = [mem, disk]
    coordinator.diags = [cpu_freq, cpu_load, cpu_temp]
    coordinator.uid = "HUB-1"

    chan_to = MagicMock()
    chan_to.nmbr = 0
    chan_to.value = 100
    chan_to.type = 1
    chan_curr = MagicMock()
    chan_curr.nmbr = 0
    chan_curr.value = 1.0
    chan_curr.type = 1
    rt_vtg = MagicMock()
    rt_vtg.nmbr = 0
    rt_vtg.value = 230
    rt_vtg.type = 1
    router = MagicMock()
    router.modules = [mod]
    router.coord = MagicMock()
    router.chan_timeouts = [chan_to]
    router.chan_currents = [chan_curr]
    router.voltages = [rt_vtg]
    router.areas = [Area(nmbr=0, name="House")]

    entry = MagicMock()
    entry.runtime_data = coordinator
    entry.runtime_data.router = router

    added: list = []
    with patch("custom_components.habitron.sensor.er.async_get") as mock_get:
        registry = MagicMock()
        registry.async_get_entity_id = MagicMock(return_value="sensor.fake")
        mock_get.return_value = registry
        await async_setup_entry(hass, entry, added.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry

    assert any(isinstance(e, PercSensor) for e in added)
    assert any(isinstance(e, TemperatureDSensor) for e in added)
    assert any(isinstance(e, FrequencySensor) for e in added)
    assert any(isinstance(e, AnalogSensor) for e in added)
    assert any(isinstance(e, TemperatureSensor) for e in added)
    assert any(isinstance(e, HbtnDescribedSensor) for e in added)
    assert any(isinstance(e, EKeySensorId) for e in added)
    assert any(isinstance(e, EKeySensorFngr) for e in added)
    assert any(isinstance(e, LogicSensorPush) for e in added)
    assert any(isinstance(e, StatusSensor) for e in added)
    assert any(isinstance(e, HabitronClientSensor) for e in added)


async def test_async_setup_entry_analog_area_assignment_external(
    hass: HomeAssistant,
) -> None:
    """An analog input with a non-default area gets the area_id assigned."""
    ain = MagicMock()
    ain.name = "AIn 1"
    ain.nmbr = 0
    ain.type = 3
    ain.area = 5
    mod = MagicMock()
    mod.uid = "MOD-A"
    mod.mod_type = "Other"
    mod.typ = b"\x01\x03"
    mod.area = 0
    mod.sensors = []
    mod.analogins = [ain]
    mod.logic = []
    mod.diags = []

    coordinator = MagicMock()
    coordinator.sensors = []
    coordinator.diags = []
    coordinator.uid = "HUB-1"
    router = MagicMock()
    router.modules = [mod]
    router.coord = MagicMock()
    router.chan_timeouts = []
    router.chan_currents = []
    router.voltages = []
    router.areas = [Area(nmbr=5, name="area_5_id")]

    entry = MagicMock()
    entry.runtime_data = coordinator
    entry.runtime_data.router = router

    captured: list = []
    with patch("custom_components.habitron.sensor.er.async_get") as mock_get:
        mock_get.return_value = MagicMock()
        await async_setup_entry(hass, entry, captured.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry

    analog = next(e for e in captured if e.unique_id.endswith("_analog_in_0"))
    assert analog._initial_area_id == "area_5_id"


async def test_async_setup_entry_analog_area_overflow_falls_back(
    hass: HomeAssistant,
) -> None:
    """An out-of-range analog area is clamped to the default."""
    ain = MagicMock()
    ain.name = "AIn 1"
    ain.nmbr = 0
    ain.type = 3
    ain.area = 99
    mod = MagicMock()
    mod.uid = "MOD-OV"
    mod.mod_type = "Other"
    mod.typ = b"\x01\x03"
    mod.area = 0
    mod.sensors = []
    mod.analogins = [ain]
    mod.logic = []
    mod.diags = []

    coordinator = MagicMock()
    coordinator.sensors = []
    coordinator.diags = []
    coordinator.uid = "HUB-1"
    router = MagicMock()
    router.modules = [mod]
    router.coord = MagicMock()
    router.chan_timeouts = []
    router.chan_currents = []
    router.voltages = []
    router.areas = [Area(nmbr=0, name="House")]

    entry = MagicMock()
    entry.runtime_data = coordinator
    entry.runtime_data.router = router

    captured: list = []
    with patch("custom_components.habitron.sensor.er.async_get") as mock_get:
        mock_get.return_value = MagicMock()
        await async_setup_entry(hass, entry, captured.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry

    analog = next(e for e in captured if e.unique_id.endswith("_analog_in_0"))
    assert analog._initial_area_id is None


async def test_analog_mixin_applies_initial_area_on_add(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """A newly created analog input stamps its deviating area on add.

    The area is applied from ``async_added_to_hass`` (after registration), not a
    pass right after ``async_add_entities`` when the entity is not yet
    registered.
    """
    kitchen = area_registry.async_get_or_create("Kitchen")
    module = _make_module()
    module.analogins = {0: MagicMock()}
    sensor = MagicMock()
    sensor.nmbr = 0
    sensor.name = "AIn 1"
    coord = MagicMock(spec=DataUpdateCoordinator)
    entity = AnalogSensor(module, sensor, coord, 0)
    entity._initial_area_id = kitchen.id
    reg_entry = entity_registry.async_get_or_create("sensor", DOMAIN, entity.unique_id)
    entity.hass = hass
    entity.entity_id = reg_entry.entity_id
    entity.registry_entry = reg_entry
    entity.async_write_ha_state = MagicMock()
    with patch(
        "homeassistant.helpers.update_coordinator."
        "CoordinatorEntity.async_added_to_hass",
        new=AsyncMock(),
    ):
        await entity.async_added_to_hass()

    assert entity_registry.async_get(reg_entry.entity_id).area_id == kitchen.id


async def test_analog_area_not_restamped_on_reload(hass: HomeAssistant) -> None:
    """On reload a deviating analog input carries no ``_initial_area_id``.

    The setup snapshots the already-registered ids, so an entity that existed on
    a prior run is never re-stamped -- a later user area choice survives.
    """
    ain = MagicMock()
    ain.name = "AIn 1"
    ain.nmbr = 0
    ain.type = 3
    ain.area = 5
    mod = MagicMock()
    mod.uid = "MOD-A"
    mod.mod_type = "Other"
    mod.typ = b"\x01\x03"
    mod.area = 0
    mod.sensors = []
    mod.analogins = [ain]
    mod.logic = []
    mod.diags = []
    coordinator = MagicMock()
    coordinator.sensors = []
    coordinator.diags = []
    coordinator.uid = "HUB-1"
    router = MagicMock()
    router.modules = [mod]
    router.chan_timeouts = []
    router.chan_currents = []
    router.voltages = []
    router.areas = [Area(nmbr=5, name="area_5_id")]
    entry = MagicMock()
    entry.runtime_data = coordinator
    entry.runtime_data.router = router

    captured: list = []
    with (
        patch("custom_components.habitron.sensor.er.async_get") as mock_get,
        patch(
            "custom_components.habitron.sensor.er.async_entries_for_config_entry",
            return_value=[MagicMock(unique_id="MOD-A_analog_in_0")],
        ),
    ):
        mock_get.return_value = MagicMock()
        await async_setup_entry(hass, entry, captured.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry

    analog = next(e for e in captured if e.unique_id.endswith("_analog_in_0"))
    assert analog._initial_area_id is None


async def test_hub_reading_names_match_what_the_platform_looks_for() -> None:
    """The hub readings are matched by name, so a rename would drop them silently.

    ``async_setup_entry`` picks the percentage and diagnostic sensors out of
    ``coordinator.sensors``/``.diags`` by comparing names. Those members are
    built by ``habitron_client`` now, so the two sets have to agree -- a
    mismatch produces no error, just a hub without entities.
    """
    client = MagicMock()
    client.get_smhub_info = AsyncMock(
        return_value={
            **MOCK_SMHUB_INFO,
            "hardware": {
                **MOCK_SMHUB_INFO["hardware"],
                "platform": {"type": "Raspberry Pi 4 Model B"},
            },
        }
    )
    hub = await async_build_hub(client)

    assert {member.name for member in hub.sensors} == {"Memory usage", "Disk usage"}
    assert {member.name for member in hub.diags} == {
        "CPU Frequency",
        "CPU load",
        "CPU Temperature",
    }


def _ekey_module() -> MagicMock:
    """A module whose reader has two enrolled identities."""
    module = MagicMock()
    module.uid = "MOD-1"
    module.sensors = [MagicMock(value=0)]
    module.ids = [MagicMock(name="x"), MagicMock(name="y")]
    module.ids[0].name = "Anna"
    module.ids[1].name = "Bert"
    return module


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param(0, None, id="nobody presented a finger"),
        pytest.param(1, "Anna", id="enrolled"),
        pytest.param(-1, "Anna-disabled", id="enrolled but disabled"),
        pytest.param(9, "Unknown", id="not enrolled"),
        pytest.param(255, "Error", id="reader error"),
    ],
)
def test_ekey_user_name_states(raw: int, expected: str | None) -> None:
    """The user sensor shows what the library resolves, unknown included.

    Raw 0 used to publish the literal text "None" as the state, which reads
    like a name and cannot be translated.
    """
    module = _ekey_module()
    module.sensors[0].value = raw
    entity = EKeyUserNameSensor(module, 0, MagicMock(spec=HbtnCoordinator), 0)
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    assert entity._attr_native_value == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param(1, "left_pinky", id="first finger"),
        pytest.param(10, "right_pinky", id="last finger"),
        pytest.param(0, None, id="idle"),
        pytest.param(255, None, id="reader error"),
    ],
)
def test_ekey_finger_name_states(raw: int, expected: str | None) -> None:
    """The finger sensor reports a stable key, or nothing at all."""
    module = _ekey_module()
    module.sensors[0].value = raw
    entity = EKeyFingerNameSensor(module, 0, MagicMock(spec=HbtnCoordinator), 0)
    entity.async_write_ha_state = MagicMock()
    entity._handle_coordinator_update()
    assert entity._attr_native_value == expected


@pytest.fixture
def setup_with_model(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_config_entry: MockConfigEntry,
    mock_habitron_client: MagicMock,
    mock_ws_provider: MagicMock,
) -> Callable[[Router, SmartHub], Awaitable[MockConfigEntry]]:
    """Set the entry up over a given bus model, with a real first refresh."""

    async def _setup(router: Router, hub: SmartHub) -> MockConfigEntry:
        async def _async_setup(coordinator: HbtnCoordinator) -> None:
            coordinator._client = AsyncMock()
            coordinator._client.handle_firmware.return_value = (b"", 0)
            coordinator.host = MOCK_HOST
            coordinator.hub = hub
            coordinator.router = router

        mock_config_entry.add_to_hass(hass)
        with (
            patch.object(HbtnCoordinator, "async_setup", new=_async_setup),
            patch(
                "custom_components.habitron.coordinator.async_refresh_system",
                new=AsyncMock(return_value=4711),
            ),
            patch(
                "custom_components.habitron.coordinator.async_refresh_hub",
                new=AsyncMock(),
            ),
        ):
            assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
            await hass.async_block_till_done()
        return mock_config_entry

    return _setup


def _model() -> tuple[Router, SmartHub]:
    """A bus with one temperature sensor and a hub with live host readings."""
    hub = SmartHub(uid=MOCK_UID, host_valid=True)
    hub.sensors = [Sensor(name="Memory usage", nmbr=0, type=2, value=40.0)]
    hub.diags = [
        Diagnostic(name="CPU load", nmbr=0, type=TYPE_DIAG_CODE, value=10.0),
        Diagnostic(name="CPU Frequency", nmbr=1, type=TYPE_DIAG_CODE, value=1500),
    ]
    router = Router(uid="rt_1", name="Router")
    router.voltages = [Diagnostic(name="Voltage 5V", nmbr=0, type=1, value=5.0)]
    router.modules = [
        Module(
            uid="MOD-1",
            addr=5,
            typ=b"\x01\x02",
            name="Mod 1",
            sensors=[Sensor(name="Temperature", nmbr=0, type=1, value=21.5)],
        )
    ]
    return router, hub


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("unique_id", "state", "unit"),
    [
        pytest.param("MOD-1_temperature", "21.5", "°C", id="polled-module"),
        pytest.param("rt_1_voltage_0", "5.0", "V", id="router"),
        pytest.param(f"{MOCK_UID}_memory_usage", "40.0", "%", id="hub-memory"),
        pytest.param(f"{MOCK_UID}_cpu_frequency", "1500", "MHz", id="hub-cpu-freq"),
    ],
)
async def test_sensors_start_with_the_model_value(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_with_model: Callable[[Router, SmartHub], Awaitable[MockConfigEntry]],
    unique_id: str,
    state: str,
    unit: str,
) -> None:
    """The first refresh runs before the platform, so entities read the model on add."""
    await setup_with_model(*_model())

    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
    sensor_state = hass.states.get(entity_id)
    assert sensor_state.state == state
    assert sensor_state.attributes["unit_of_measurement"] == unit


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_member_updates_reach_states_while_the_bus_crc_is_unchanged(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    setup_with_model: Callable[[Router, SmartHub], Awaitable[MockConfigEntry]],
) -> None:
    """Router and host readings change state without a coordinator fan-out."""
    router, hub = _model()
    entry = await setup_with_model(router, hub)
    coordinator: HbtnCoordinator = entry.runtime_data
    entity_ids = {
        unique_id: entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        for unique_id in (
            "rt_1_voltage_0",
            f"{MOCK_UID}_memory_usage",
            f"{MOCK_UID}_cpu_load",
        )
    }

    async def _refresh_system(*_: object, **__: object) -> int:
        router.voltages[0].value = 5.2
        router.voltages[0].notify()
        return 4711

    async def _refresh_hub(*_: object, **__: object) -> None:
        hub.sensors[0].value = 55.0
        hub.sensors[0].notify()
        hub.diags[0].value = 80.0
        hub.diags[0].notify()

    with (
        patch(
            "custom_components.habitron.coordinator.async_refresh_system",
            new=_refresh_system,
        ),
        patch(
            "custom_components.habitron.coordinator.async_refresh_hub",
            new=_refresh_hub,
        ),
        patch.object(
            coordinator,
            "async_update_listeners",
            wraps=coordinator.async_update_listeners,
        ) as fan_out,
    ):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    fan_out.assert_not_called()
    assert hass.states.get(entity_ids["rt_1_voltage_0"]).state == "5.2"
    assert hass.states.get(entity_ids[f"{MOCK_UID}_memory_usage"]).state == "55.0"
    assert hass.states.get(entity_ids[f"{MOCK_UID}_cpu_load"]).state == "80.0"
