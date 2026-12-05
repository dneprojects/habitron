"""Platform for sensor integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from habitron_client import (
    FINGER_KEYS,
    BusMember,
    Logic,
    Module,
    SmartController,
    decode_finger,
    decode_user,
)

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    LIGHT_LUX,
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfFrequency,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._helpers import async_subscribe_member, hbtn_device_info
from .const import CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_SEA
from .coordinator import HabitronConfigEntry, HbtnCoordinator
from .sea import SEA_SENSORS, SeaConfigEntry, SeaSensor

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

    area_reg = ar.async_get(hass)
    bus_area_names = {area.nmbr: area.name for area in hbtn_rt.areas}

    def bus_area_id(area_no: int) -> str | None:
        """Return the HA area for a bus area, creating it only when needed."""
        name = bus_area_names.get(area_no)
        return area_reg.async_get_or_create(name).id if name else None

    # Set an analog input's own area only on first registration, never on reload.
    ent_reg = er.async_get(hass)
    known_unique_ids = {
        registered.unique_id
        for registered in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
    } | {
        unique_id
        for domain, platform, unique_id in ent_reg.deleted_entities
        if domain == SENSOR_DOMAIN and platform == DOMAIN
    }
    pending_areas: dict[str, str] = {}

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

    # --- Client Device Sensor Definitions ---
    # Definitions for Smart Touch device sensors (Battery, Health, etc.)
    client_sensor_definitions = [
        (
            "battery_level",
            "Battery Level",
            SensorDeviceClass.BATTERY,
            PERCENTAGE,
            None,
            0,  # 0 decimals for percentage
        ),
        (
            "battery_health",
            "Battery Health",
            None,
            None,
            "mdi:battery-heart-variant",
            None,  # No decimals (text)
        ),
        (
            "temperature",
            "Device Temp",
            SensorDeviceClass.TEMPERATURE,
            UnitOfTemperature.CELSIUS,
            None,
            1,  # 1 decimal for temp
        ),
        (
            "voltage",
            "Battery Voltage",
            SensorDeviceClass.VOLTAGE,
            UnitOfElectricPotential.VOLT,
            None,
            2,  # 2 decimals for voltage
        ),
        (
            "current",
            "Battery Current",
            SensorDeviceClass.CURRENT,
            UnitOfElectricCurrent.MILLIAMPERE,
            None,
            0,  # 0 decimals for mA current
        ),
        ("cycles", "Battery Cycles", None, None, "mdi:battery-sync", 0),
        (
            "soh",
            "Battery SoH",
            SensorDeviceClass.BATTERY,
            PERCENTAGE,
            "mdi:battery-heart",
            0,
        ),
    ]

    for hbt_module in hbtn_rt.modules:
        if (
            isinstance(hbt_module, SmartController)
            and hbt_module.mod_type == "Smart Controller Touch"
        ):
            for key, name, dev_class, unit, icon, decimals in client_sensor_definitions:
                new_devices.append(
                    HabitronClientSensor(
                        hbt_module, key, name, dev_class, unit, icon, decimals
                    )
                )

        for ain in hbt_module.analogins:
            if ain.type != 3:
                continue
            analog_uid = f"{hbt_module.uid}_{ANALOG_DESCRIPTION.key}_{ain.nmbr}"
            if (
                ain.area not in (0, hbt_module.area)
                and analog_uid not in known_unique_ids
                and (area_id := bus_area_id(ain.area)) is not None
            ):
                pending_areas[analog_uid] = area_id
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

    if pending_areas:
        # On registry creation, since a disabled entity is never added.
        @callback
        def _async_stamp_area(
            event: Event[er.EventEntityRegistryUpdatedData],
        ) -> None:
            if event.data["action"] != "create":
                return
            registered = ent_reg.async_get(event.data["entity_id"])
            if (
                registered is not None
                and registered.config_entry_id == entry.entry_id
                and (area_id := pending_areas.pop(registered.unique_id, None))
            ):
                ent_reg.async_update_entity(registered.entity_id, area_id=area_id)

        entry.async_on_unload(
            hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, _async_stamp_area)
        )

    if new_devices:
        async_add_entities(new_devices)


@dataclass(frozen=True, kw_only=True)
class HbtnSensorEntityDescription(SensorEntityDescription):
    """Habitron sensor entity description.

    ``subscribe_fn`` returns the member to push-subscribe to, for values that
    change while the bus CRC stays the same.
    """

    value_fn: Callable[[Any, int], Any]
    subscribe_fn: Callable[[Any, BusMember], BusMember] | None = None
    diag_check: bool = False
    numbered: bool = False
    translated_name: bool = False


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
    """Sensor for a host reading of the hub itself.

    The host poll swallows its errors, so without this the last reading would
    stand forever, looking live.
    """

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


def _host_sensor_value(hub: Any, idx: int) -> Any:
    # Readings default to a plausible 0 until the first host poll succeeded.
    return hub.sensors[idx].value if hub.host_diags_valid else None


def _host_diag_value(hub: Any, idx: int) -> Any:
    return hub.diags[idx].value if hub.host_diags_valid else None


HUMIDITY_DESCRIPTION = HbtnSensorEntityDescription(
    key="humidity",
    device_class=SensorDeviceClass.HUMIDITY,
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_sensor_value,
)
ILLUMINANCE_DESCRIPTION = HbtnSensorEntityDescription(
    key="illuminance",
    device_class=SensorDeviceClass.ILLUMINANCE,
    native_unit_of_measurement=LIGHT_LUX,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_sensor_value,
)
WIND_DESCRIPTION = HbtnSensorEntityDescription(
    key="wind",
    translation_key="wind",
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
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_sensor_value,
)
TEMP_DESCRIPTION = HbtnSensorEntityDescription(
    key="temperature",
    device_class=SensorDeviceClass.TEMPERATURE,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_sensor_value,
)
TEMP_EXT_DESCRIPTION = HbtnSensorEntityDescription(
    key="temperature_external",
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
    value_fn=lambda module, idx: decode_user(
        int(module.sensors[idx].value or 0), module.ids
    ),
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
    "Identifier": (EKEY_ID_DESCRIPTION, EKEY_USER_NAME_DESCRIPTION),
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


class HabitronClientSensor(SensorEntity):
    """Representation of a sensor reported by the Habitron App Client."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        module: Any,
        json_key: str,
        name: str,
        device_class: SensorDeviceClass | None,
        unit_of_measurement: str | None,
        icon: str | None,
        decimals: int | None = None,
    ) -> None:
        """Initialize the client sensor."""
        self._module = module
        self._json_key = json_key
        self._attr_name = name
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit_of_measurement
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_entity_registry_enabled_default = (
            False  # Entity will initially be disabled
        )
        if icon:
            self._attr_icon = icon
        if decimals is not None:
            self._attr_suggested_display_precision = decimals
        if device_class in [
            SensorDeviceClass.BATTERY,
            SensorDeviceClass.TEMPERATURE,
            SensorDeviceClass.VOLTAGE,
            SensorDeviceClass.CURRENT,
        ]:
            self._attr_state_class = SensorStateClass.MEASUREMENT

        # Link to the specific module's Unique ID
        self._attr_unique_id = f"{self._module.uid}_client_{json_key}"

        self._target_stream_name = getattr(module, "stream_name", None)

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        # Attach to the specific Module device, not the Hub
        return hbtn_device_info(self._module.uid)

    async def async_added_to_hass(self) -> None:
        """Register callbacks when entity is added."""
        # Listen to the event fired by the WebSocket provider
        self.async_on_remove(
            self.hass.bus.async_listen(
                "habitron_device_update", self._handle_device_update
            )
        )

    @callback
    def _handle_device_update(self, event: Event) -> None:
        """Handle incoming device update events."""
        # 1. Filter: Check if this event is for ME (my stream name)
        if event.data.get("stream_name") != self._target_stream_name:
            return

        # 2. Update state if key exists
        if not event.data or "data" not in event.data:
            return

        payload = event.data["data"]
        if self._json_key in payload:
            self._attr_native_value = payload[self._json_key]
            self.async_write_ha_state()
