"""Platform for sensor integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from habitron_client import (
    ACCESS_KEYS,
    FINGER_KEYS,
    USER_UNKNOWN,
    BusMember,
    Logic,
    Module,
    SmartController,
    decode_finger,
    decode_user,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    LIGHT_LUX,
    PERCENTAGE,
    EntityCategory,
    Platform,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfFrequency,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._helpers import NewEntityAreas, async_subscribe_member, hbtn_device_info
from .const import CONF_ENTRY_TYPE, ENTRY_TYPE_SEA, TYPE_TOUCH
from .coordinator import HabitronConfigEntry, HbtnCoordinator
from .sea import SEA_SENSORS, SeaConfigEntry, SeaSensor
from .ws_provider.provider import SIGNAL_DEVICE_REPORT

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add sensors for passed config_entry in HA."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
        sea_entry = cast(SeaConfigEntry, entry)
        async_add_entities(
            SeaSensor(sea_entry.runtime_data, description)
            for description in SEA_SENSORS
        )
        return
    coordinator = entry.runtime_data
    hbtn_rt = coordinator.router

    areas = NewEntityAreas(hass, entry, Platform.SENSOR)

    new_devices: list[SensorEntity] = []

    def add_described(
        owner: Any,
        member: BusMember,
        descriptions: tuple[HbtnSensorEntityDescription, ...],
        entity_class: type[HbtnDescribedSensor] = HbtnDescribedSensor,
    ) -> None:
        """Create one entity per description for this bus member."""
        for description in descriptions:
            new_devices.append(
                entity_class(owner, member, coordinator, len(new_devices), description)
            )

    # The coordinator stands in for the hub's module (same lookup shape).
    for smhub_sensor in coordinator.sensors:
        add_described(
            coordinator,
            smhub_sensor,
            HUB_SENSORS.get(smhub_sensor.name, ()),
            HbtnHostSensor,
        )
    for smhub_diag in coordinator.diags:
        add_described(
            coordinator, smhub_diag, HUB_DIAGS.get(smhub_diag.name, ()), HbtnHostSensor
        )

    for hbt_module in hbtn_rt.modules:
        if isinstance(hbt_module, SmartController) and hbt_module.typ == TYPE_TOUCH:
            new_devices.extend(
                HabitronClientSensor(hbt_module, description)
                for description in CLIENT_SENSOR_DESCRIPTIONS
            )

        for ain in hbt_module.analogins:
            if ain.type != 3:
                continue
            areas.add(
                f"{hbt_module.uid}_{ANALOG_DESCRIPTION.key}_{ain.nmbr}",
                hbtn_rt,
                ain.area,
                hbt_module.area,
            )
            add_described(hbt_module, ain, (ANALOG_DESCRIPTION,))
        for mod_sensor in hbt_module.sensors:
            add_described(
                hbt_module, mod_sensor, _module_sensor_descriptions(mod_sensor.name)
            )
        for mod_logic in hbt_module.logic:
            if mod_logic.type > 0:
                new_devices.append(
                    LogicSensor(hbt_module, mod_logic, coordinator, len(new_devices))
                )
        for mod_diag in hbt_module.diags:
            add_described(hbt_module, mod_diag, MODULE_DIAGS.get(mod_diag.name, ()))

    for router_members, router_description in (
        (hbtn_rt.chan_timeouts, TIMEOUT_DESCRIPTION),
        (hbtn_rt.chan_currents, CURRENT_DESCRIPTION),
        (hbtn_rt.voltages, VOLTAGE_DESCRIPTION),
    ):
        for router_member in router_members:
            add_described(hbtn_rt, router_member, (router_description,))

    areas.async_listen()
    if new_devices:
        async_add_entities(new_devices)


@dataclass(frozen=True, kw_only=True)
class HbtnSensorEntityDescription(SensorEntityDescription):
    """Habitron sensor entity description.

    ``subscribe_fn`` returns the member to push-subscribe to.
    """

    value_fn: Callable[[Any, int], Any]
    subscribe_fn: Callable[[Any, BusMember], BusMember] | None = None
    diag_check: bool = False
    numbered: bool = False
    translated_name: bool = False
    placeholders_fn: Callable[[BusMember], dict[str, str]] | None = None


class HbtnDescribedSensor(CoordinatorEntity[HbtnCoordinator], SensorEntity):
    """Habitron sensor driven by a ``HbtnSensorEntityDescription``."""

    _attr_has_entity_name = True
    entity_description: HbtnSensorEntityDescription

    def __init__(
        self,
        module: Any,
        sensor: BusMember,
        coord: HbtnCoordinator,
        idx: int,
        description: HbtnSensorEntityDescription,
    ) -> None:
        """Initialize the described sensor."""
        super().__init__(coord, context=idx)
        self.entity_description = description
        self._module = module
        self._member = sensor
        self._sensor_idx = sensor.nmbr
        self._attr_unique_id = f"{module.uid}_{description.key}"
        if description.numbered:
            self._attr_unique_id = f"{self._attr_unique_id}_{sensor.nmbr}"
        if not description.translated_name:
            self._attr_name = sensor.name
        if description.placeholders_fn is not None:
            self._attr_translation_placeholders = description.placeholders_fn(sensor)
        if description.diag_check and sensor.is_diagnostic:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
            self._attr_entity_registry_enabled_default = False

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        return hbtn_device_info(self._module.uid)

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        if (subscribe_fn := self.entity_description.subscribe_fn) is not None:
            async_subscribe_member(
                self,
                subscribe_fn(self._module, self._member),
                self._handle_coordinator_update,
            )
        # The first refresh ran before the platform was set up.
        self._refresh_native_value()

    @callback
    def _refresh_native_value(self) -> None:
        """Read this sensor's value out of the model via the description."""
        self._attr_native_value = self.entity_description.value_fn(
            self._module, self._sensor_idx
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._refresh_native_value()
        self.async_write_ha_state()


class HbtnHostSensor(HbtnDescribedSensor):
    """Sensor for a host reading of the hub itself."""

    @property
    def available(self) -> bool:
        """Return if the hub answered the last host poll."""
        return super().available and self._module.host_readings_ok


class LogicSensor(HbtnDescribedSensor):
    """Logic/counter sensor of a module."""

    def __init__(
        self,
        module: Module,
        logic: Logic,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the logic sensor."""
        super().__init__(module, logic, coord, idx, LOGIC_DESCRIPTION)
        # The value index is the logic's list position, not its number.
        self._sensor_idx = logic.idx
        self._attr_translation_placeholders = {
            "number": str(logic.nmbr + 1),
            "name": logic.name,
        }


def _subscribe_self(_module: Any, member: BusMember) -> BusMember:
    """Subscribe to the entity's own bus member."""
    return member


def _sensor_value(module: Any, idx: int) -> Any:
    return module.sensors[idx].value


def _ekey_user_name(module: Any, idx: int) -> str | None:
    name = decode_user(int(module.sensors[idx].value or 0), module.ids)
    # The library's English word; HA shows its own translated "unknown".
    return None if name == USER_UNKNOWN else name


def _channel(member: BusMember) -> dict[str, str]:
    return {"channel": str(member.nmbr + 1)}


def _supply(member: BusMember) -> dict[str, str]:
    # The bus names the rail, e.g. "Voltage 24V".
    return {"voltage": member.name.rpartition(" ")[2]}


def _host_sensor_value(hub: Any, idx: int) -> Any:
    # Readings default to a plausible 0 until the first host poll succeeded.
    return hub.sensors[idx].value if hub.host_diags_valid else None


def _host_diag_value(hub: Any, idx: int) -> Any:
    return hub.diags[idx].value if hub.host_diags_valid else None


HUMIDITY_DESCRIPTION = HbtnSensorEntityDescription(
    key="humidity",
    translated_name=True,
    device_class=SensorDeviceClass.HUMIDITY,
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_sensor_value,
)
ILLUMINANCE_DESCRIPTION = HbtnSensorEntityDescription(
    key="illuminance",
    translated_name=True,
    device_class=SensorDeviceClass.ILLUMINANCE,
    native_unit_of_measurement=LIGHT_LUX,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_sensor_value,
)
WIND_DESCRIPTION = HbtnSensorEntityDescription(
    key="wind",
    translation_key="wind",
    translated_name=True,
    device_class=SensorDeviceClass.WIND_SPEED,
    native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
    state_class=SensorStateClass.MEASUREMENT,
    suggested_display_precision=1,
    value_fn=_sensor_value,
)
WIND_PEAK_DESCRIPTION = HbtnSensorEntityDescription(
    key="wind_peak",
    translation_key="wind_peak",
    translated_name=True,
    device_class=SensorDeviceClass.WIND_SPEED,
    native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
    state_class=SensorStateClass.MEASUREMENT,
    suggested_display_precision=1,
    value_fn=_sensor_value,
)
AIRQUALITY_DESCRIPTION = HbtnSensorEntityDescription(
    key="airquality",
    translation_key="airquality",
    translated_name=True,
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_sensor_value,
)
TEMP_DESCRIPTION = HbtnSensorEntityDescription(
    key="temperature",
    translated_name=True,
    device_class=SensorDeviceClass.TEMPERATURE,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_sensor_value,
)
TEMP_EXT_DESCRIPTION = HbtnSensorEntityDescription(
    key="temperature_external",
    translation_key="temperature_external",
    translated_name=True,
    device_class=SensorDeviceClass.TEMPERATURE,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    state_class=SensorStateClass.MEASUREMENT,
    entity_registry_enabled_default=False,
    value_fn=_sensor_value,
)
ANALOG_DESCRIPTION = HbtnSensorEntityDescription(
    key="analog_in",
    translation_key="analog_sensor",
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda module, idx: module.analogins[idx].value,
    subscribe_fn=_subscribe_self,
    numbered=True,
)
# Router streams share a key, so the member number tells them apart.
CURRENT_DESCRIPTION = HbtnSensorEntityDescription(
    key="current",
    translation_key="channel_current",
    translated_name=True,
    placeholders_fn=_channel,
    device_class=SensorDeviceClass.CURRENT,
    native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda module, idx: module.chan_currents[idx].value,
    subscribe_fn=lambda module, member: module.chan_currents[member.nmbr],
    diag_check=True,
    numbered=True,
)
VOLTAGE_DESCRIPTION = HbtnSensorEntityDescription(
    key="voltage",
    translation_key="supply_voltage",
    translated_name=True,
    placeholders_fn=_supply,
    device_class=SensorDeviceClass.VOLTAGE,
    native_unit_of_measurement=UnitOfElectricPotential.VOLT,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda module, idx: module.voltages[idx].value,
    subscribe_fn=lambda module, member: module.voltages[member.nmbr],
    diag_check=True,
    numbered=True,
)
TIMEOUT_DESCRIPTION = HbtnSensorEntityDescription(
    key="timeout",
    translation_key="time_out",
    translated_name=True,
    placeholders_fn=_channel,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda module, idx: module.chan_timeouts[idx].value,
    subscribe_fn=lambda module, member: module.chan_timeouts[member.nmbr],
    diag_check=True,
    numbered=True,
)
EKEY_ID_DESCRIPTION = HbtnSensorEntityDescription(
    key="ekey_identifier",
    translation_key="ekey_id",
    translated_name=True,
    value_fn=_sensor_value,
    subscribe_fn=_subscribe_self,
)
EKEY_FINGER_DESCRIPTION = HbtnSensorEntityDescription(
    key="ekey_finger",
    translation_key="ekey_finger",
    translated_name=True,
    value_fn=_sensor_value,
    subscribe_fn=_subscribe_self,
)
EKEY_USER_NAME_DESCRIPTION = HbtnSensorEntityDescription(
    key="ekey_user_name",
    translation_key="ekey_user_name",
    translated_name=True,
    value_fn=lambda module, idx: _ekey_user_name(module, idx),
    subscribe_fn=lambda module, member: module.sensors[member.nmbr],
)
EKEY_FINGER_NAME_DESCRIPTION = HbtnSensorEntityDescription(
    key="ekey_finger_name",
    translation_key="ekey_finger_name",
    device_class=SensorDeviceClass.ENUM,
    # The library's keys; localized labels live in strings.json.
    options=list(FINGER_KEYS),
    translated_name=True,
    value_fn=lambda module, idx: decode_finger(int(module.sensors[idx].value or 0)),
    subscribe_fn=lambda module, member: module.sensors[member.nmbr],
)
STATUS_DESCRIPTION = HbtnSensorEntityDescription(
    key="module_status",
    translation_key="module_status",
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
    translated_name=True,
    value_fn=lambda module, idx: module.diags[idx].value,
)
POWER_TEMP_DESCRIPTION = HbtnSensorEntityDescription(
    key="power_temperature",
    translation_key="power_temp",
    device_class=SensorDeviceClass.TEMPERATURE,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
    translated_name=True,
    value_fn=lambda module, idx: module.diags[idx].value,
)
MEMORY_DESCRIPTION = HbtnSensorEntityDescription(
    key="memory_usage",
    translation_key="memory_usage",
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
    translated_name=True,
    value_fn=_host_sensor_value,
    subscribe_fn=_subscribe_self,
)
DISK_DESCRIPTION = HbtnSensorEntityDescription(
    key="disk_usage",
    translation_key="disk_usage",
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
    translated_name=True,
    value_fn=_host_sensor_value,
    subscribe_fn=_subscribe_self,
)
CPU_LOAD_DESCRIPTION = HbtnSensorEntityDescription(
    key="cpu_load",
    translation_key="cpu_load",
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    diag_check=True,
    translated_name=True,
    value_fn=_host_diag_value,
    subscribe_fn=_subscribe_self,
)
CPU_FREQUENCY_DESCRIPTION = HbtnSensorEntityDescription(
    key="cpu_frequency",
    translation_key="cpu_frequency",
    device_class=SensorDeviceClass.FREQUENCY,
    native_unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
    suggested_unit_of_measurement=UnitOfFrequency.GIGAHERTZ,
    suggested_display_precision=1,
    state_class=SensorStateClass.MEASUREMENT,
    diag_check=True,
    translated_name=True,
    value_fn=_host_diag_value,
    subscribe_fn=_subscribe_self,
)
CPU_TEMPERATURE_DESCRIPTION = HbtnSensorEntityDescription(
    key="cpu_temperature",
    translation_key="cpu_temperature",
    device_class=SensorDeviceClass.TEMPERATURE,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
    translated_name=True,
    value_fn=_host_diag_value,
    subscribe_fn=_subscribe_self,
)
LOGIC_DESCRIPTION = HbtnSensorEntityDescription(
    key="logic",
    translation_key="logic_state",
    state_class=SensorStateClass.MEASUREMENT,
    translated_name=True,
    numbered=True,
    value_fn=lambda module, idx: module.logic[idx].value,
    subscribe_fn=_subscribe_self,
)


# Entity descriptions by bus member name; unlisted members get no entity.
HUB_SENSORS: dict[str, tuple[HbtnSensorEntityDescription, ...]] = {
    "Memory usage": (MEMORY_DESCRIPTION,),
    "Disk usage": (DISK_DESCRIPTION,),
}

EKEY_ACCESS_DESCRIPTION = HbtnSensorEntityDescription(
    key="ekey_access",
    translation_key="ekey_access",
    device_class=SensorDeviceClass.ENUM,
    options=list(ACCESS_KEYS),
    translated_name=True,
    value_fn=lambda module, idx: module.fingers[0].access,
    # The library fires the identifier sensor whenever the outcome changes.
    subscribe_fn=lambda module, member: module.sensors[member.nmbr],
)
HUB_DIAGS: dict[str, tuple[HbtnSensorEntityDescription, ...]] = {
    "CPU Frequency": (CPU_FREQUENCY_DESCRIPTION,),
    "CPU load": (CPU_LOAD_DESCRIPTION,),
    "CPU Temperature": (CPU_TEMPERATURE_DESCRIPTION,),
}

MODULE_SENSORS: dict[str, tuple[HbtnSensorEntityDescription, ...]] = {
    "Temperature ext.": (TEMP_EXT_DESCRIPTION,),
    "Humidity": (HUMIDITY_DESCRIPTION,),
    "Illuminance": (ILLUMINANCE_DESCRIPTION,),
    "Wind": (WIND_DESCRIPTION,),
    "Windpeak": (WIND_PEAK_DESCRIPTION,),
    "Airquality": (AIRQUALITY_DESCRIPTION,),
    "Identifier": (
        EKEY_ID_DESCRIPTION,
        EKEY_USER_NAME_DESCRIPTION,
        EKEY_ACCESS_DESCRIPTION,
    ),
    "Finger": (EKEY_FINGER_DESCRIPTION, EKEY_FINGER_NAME_DESCRIPTION),
}

MODULE_DIAGS: dict[str, tuple[HbtnSensorEntityDescription, ...]] = {
    "Status": (STATUS_DESCRIPTION,),
    "PowerTemp": (POWER_TEMP_DESCRIPTION,),
}


def _module_sensor_descriptions(
    name: str,
) -> tuple[HbtnSensorEntityDescription, ...]:
    """Return the descriptions of a module sensor member."""
    if name in MODULE_SENSORS:
        return MODULE_SENSORS[name]
    # Any other "Temperature…" member is the module's own temperature.
    if name.startswith("Temperature"):
        return (TEMP_DESCRIPTION,)
    return ()


# Reported by the Smart Controller Touch app; keys as in its reports.
CLIENT_SENSOR_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="battery_level",
        translation_key="client_battery_level",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="battery_health",
        translation_key="client_battery_health",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="temperature",
        translation_key="client_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="voltage",
        translation_key="client_voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="current",
        translation_key="client_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="cycles",
        translation_key="client_cycles",
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="soh",
        translation_key="client_soh",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


class HabitronClientSensor(SensorEntity):
    """A reading the panel app reports about itself."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, module: Any, description: SensorEntityDescription) -> None:
        """Initialize the client sensor."""
        self.entity_description = description
        self._module = module
        self._attr_unique_id = f"{module.uid}_client_{description.key}"
        self._target_stream_name = getattr(module, "stream_name", None)

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        return hbtn_device_info(self._module.uid)

    async def async_added_to_hass(self) -> None:
        """Register callbacks when entity is added."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_DEVICE_REPORT.format(self._target_stream_name),
                self._handle_device_report,
            )
        )

    @callback
    def _handle_device_report(self, payload: dict[str, Any]) -> None:
        """Take this sensor's value from a panel report."""
        if (key := self.entity_description.key) in payload:
            self._attr_native_value = payload[key]
            self.async_write_ha_state()
