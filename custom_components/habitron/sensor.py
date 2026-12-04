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


async def async_setup_entry(  # noqa: C901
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
    hbtn_cord = coordinator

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
    for smhub_sensor in coordinator.sensors:
        if smhub_sensor.name == "Memory usage":
            new_devices.append(
                PercSensor(coordinator, smhub_sensor, hbtn_cord, len(new_devices))
            )
        if smhub_sensor.name == "Disk usage":
            new_devices.append(
                PercSensor(coordinator, smhub_sensor, hbtn_cord, len(new_devices))
            )
    for smhub_diag in coordinator.diags:
        if smhub_diag.name == "CPU Frequency":
            new_devices.append(
                FrequencySensor(coordinator, smhub_diag, hbtn_cord, len(new_devices))
            )
        if smhub_diag.name == "CPU load":
            new_devices.append(
                PercSensor(coordinator, smhub_diag, hbtn_cord, len(new_devices))
            )

        if smhub_diag.name == "CPU Temperature":
            new_devices.append(
                # HbtnCoordinator stands in for an HbtnModule here (same lookup shape).
                TemperatureDSensor(
                    cast("Module", coordinator),
                    smhub_diag,
                    hbtn_cord,
                    len(new_devices),
                )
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

    # --- Module Iteration ---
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
            if ain.type == 3:
                analog = AnalogSensor(hbt_module, ain, hbtn_cord, len(new_devices))
                if (
                    ain.area not in (0, hbt_module.area)
                    and analog.unique_id not in known_unique_ids
                    and (area_id := bus_area_id(ain.area)) is not None
                ):
                    pending_areas[cast(str, analog.unique_id)] = area_id
                new_devices.append(analog)
        for mod_sensor in hbt_module.sensors:
            if mod_sensor.name[0:11] == "Temperature":
                new_devices.append(
                    TemperatureSensor(
                        hbt_module, mod_sensor, hbtn_cord, len(new_devices)
                    )
                )
            elif mod_sensor.name == "Humidity":
                new_devices.append(
                    HbtnDescribedSensor(
                        hbt_module,
                        mod_sensor,
                        hbtn_cord,
                        len(new_devices),
                        HUMIDITY_DESCRIPTION,
                    )
                )
            elif mod_sensor.name == "Illuminance":
                new_devices.append(
                    HbtnDescribedSensor(
                        hbt_module,
                        mod_sensor,
                        hbtn_cord,
                        len(new_devices),
                        ILLUMINANCE_DESCRIPTION,
                    )
                )
            elif mod_sensor.name in ("Wind", "Windpeak"):
                new_devices.append(
                    HbtnDescribedSensor(
                        hbt_module,
                        mod_sensor,
                        hbtn_cord,
                        len(new_devices),
                        WIND_DESCRIPTION
                        if mod_sensor.name == "Wind"
                        else WIND_PEAK_DESCRIPTION,
                    )
                )
            elif mod_sensor.name == "Airquality":
                new_devices.append(
                    HbtnDescribedSensor(
                        hbt_module,
                        mod_sensor,
                        hbtn_cord,
                        len(new_devices),
                        AIRQUALITY_DESCRIPTION,
                    )
                )
            elif mod_sensor.name == "Identifier":
                new_devices.append(
                    EKeySensorId(hbt_module, mod_sensor, hbtn_cord, len(new_devices))
                )
                new_devices.append(
                    EKeyUserNameSensor(
                        hbt_module, mod_sensor.nmbr, hbtn_cord, len(new_devices)
                    )
                )
            elif mod_sensor.name == "Finger":
                new_devices.append(
                    EKeySensorFngr(hbt_module, mod_sensor, hbtn_cord, len(new_devices))
                )
                new_devices.append(
                    EKeyFingerNameSensor(
                        hbt_module, mod_sensor.nmbr, hbtn_cord, len(new_devices)
                    )
                )
        for mod_logic in hbt_module.logic:
            if mod_logic.type > 0:
                new_devices.append(
                    LogicSensorPush(hbt_module, mod_logic, hbtn_cord, len(new_devices))
                )
        for mod_diag in hbt_module.diags:
            if mod_diag.name == "Status":
                new_devices.append(
                    StatusSensor(hbt_module, mod_diag, hbtn_cord, len(new_devices))
                )
            elif mod_diag.name == "PowerTemp":
                new_devices.append(
                    TemperatureDSensor(
                        hbt_module, mod_diag, hbtn_cord, len(new_devices)
                    )
                )
    for time_out in hbtn_rt.chan_timeouts:
        new_devices.append(
            HbtnDescribedSensor(
                hbtn_rt, time_out, hbtn_cord, len(new_devices), TIMEOUT_DESCRIPTION
            )
        )
    for ch_curr in hbtn_rt.chan_currents:
        new_devices.append(
            HbtnDescribedSensor(
                hbtn_rt, ch_curr, hbtn_cord, len(new_devices), CURRENT_DESCRIPTION
            )
        )
    for rt_vtg in hbtn_rt.voltages:
        new_devices.append(
            HbtnDescribedSensor(
                hbtn_rt, rt_vtg, hbtn_cord, len(new_devices), VOLTAGE_DESCRIPTION
            )
        )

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


class HostReadingMixin(CoordinatorEntity[HbtnCoordinator]):
    """Availability for an entity that renders the hub's own readings.

    The host poll swallows its errors so a hub-diagnostics hiccup cannot mark
    every bus entity unavailable; the cost is that the last CPU, memory or disk
    value would stand forever, looking live. ``host_diags_valid`` cannot say
    so -- it means "a host poll has ever succeeded" and only ever turns true.

    Two of the classes below serve both roles, so the check is per instance:
    the hub's readings are the ones whose owner *is* the coordinator, while a
    bus member comes from the status poll, whose failure the coordinator
    already reports on its own.
    """

    # Declared, not assigned: the concrete entity classes set it. The hub has
    # no module of its own, so its readings are constructed with the
    # coordinator standing in for one -- which is what tells the two apart.
    _module: Module

    @property
    def available(self) -> bool:
        """Whether the source of this entity's value last answered."""
        if not isinstance(self._module, HbtnCoordinator):
            return super().available
        return super().available and self._module.host_readings_ok


def _host_diags_unavailable(module: Module) -> bool:
    """Return True while the HbtnCoordinator has not answered its first host query.

    ``Diagnostic``/``Sensor`` default to 0, which for a CPU load or a disk usage
    is a plausible reading rather than an obvious placeholder, so the hub's own
    diagnostics must report ``unknown`` until a query actually succeeded. Bus
    modules carry no such flag and are never gated.
    """
    return not getattr(module, "host_diags_valid", True)


class HbtnSensor(CoordinatorEntity[HbtnCoordinator], SensorEntity):
    """Base representation of a Habitron sensor."""

    _attr_has_entity_name = True
    _attr_state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        module: Module,
        sensor: BusMember,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize a Habitron sensor, pass coordinator to CoordinatorEntity."""
        super().__init__(coord, context=idx)
        self.idx = idx
        self._module: Module = module
        self._sensor_idx = sensor.nmbr
        self._value = 0
        self._attr_name = sensor.name

    # To link this entity to its device, this property must return an
    # identifiers value matching that used in the module
    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        return hbtn_device_info(self._module.uid)

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        # The first refresh ran before the platform was set up.
        self._refresh_native_value()

    @callback
    def _refresh_native_value(self) -> None:
        """Read this sensor's value out of the model."""
        self._attr_native_value = self._module.sensors[self._sensor_idx].value

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._refresh_native_value()
        self.async_write_ha_state()


@dataclass(frozen=True, kw_only=True)
class HbtnSensorEntityDescription(SensorEntityDescription):
    """Habitron-specific sensor description.

    ``value_fn`` lets each description point at its own module attribute
    (``module.sensors``, ``module.chan_currents``, ``module.voltages``, …)
    so all variants share a single entity class.

    ``diag_check`` enables the common pattern of falling back to a hidden
    diagnostic entity when the underlying descriptor's ``type`` field is
    flagged as diagnostic.

    ``disambiguate`` appends the description ``key`` to the unique_id. It is
    only needed for router-level streams (timeout/current/voltage) that share
    the same ``nmbr`` and would otherwise collide. Per-module sensors have a
    distinct ``nmbr`` and MUST keep the bare ``Mod_{uid}_snsr{nmbr}`` id so
    their entity_ids stay stable (see _async_restore_legacy_sensor_ids).

    ``subscribe_fn`` returns the bus member to push-subscribe to (or ``None``
    for coordinator-polled sensors). Router telemetry needs it: the library
    refreshes it on every poll independently of the compact-status CRC, so a
    coordinator that only fires on a CRC change would leave it stale.
    """

    value_fn: Callable[[Any, int], Any]
    subscribe_fn: Callable[[Any, int], Any] | None = None
    diag_check: bool = False
    disambiguate: bool = False
    translated_name: bool = False


class HbtnDescribedSensor(HbtnSensor):
    """Generic Habitron sensor driven by a ``HbtnSensorEntityDescription``."""

    entity_description: HbtnSensorEntityDescription

    def __init__(
        self,
        module: Any,
        sensor: Any,
        coord: Any,
        idx: int,
        description: HbtnSensorEntityDescription,
    ) -> None:
        """Initialize the described sensor."""
        super().__init__(module, sensor, coord, idx)
        self.entity_description = description
        # The base unique_id is ``Mod_{uid}_snsr{nmbr}``. Router streams
        # (timeout/current/voltage) share the same ``nmbr`` and would collide,
        # so they opt in to a key suffix via ``disambiguate``. Per-module
        # sensors have a distinct ``nmbr`` and keep the bare id, otherwise a
        # format change re-registers them and HA 2026.6 rewrites their
        # entity_id (the 3.1.0b1 rename regression).
        # ``{device uid}_{key}``, matching the core integration entity for
        # entity: users move between the two while both exist, and a differing
        # id would register a second entity instead of adopting the first.
        self._attr_unique_id = f"{module.uid}_{description.key}"
        if description.disambiguate:
            self._attr_unique_id = f"{self._attr_unique_id}_{sensor.nmbr}"
        if description.translated_name:
            del self._attr_name
        if description.diag_check and sensor.is_diagnostic:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
            self._attr_entity_registry_enabled_default = False

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        if (subscribe_fn := self.entity_description.subscribe_fn) is not None:
            # Updated on every poll, independently of the CRC-gated ticks.
            async_subscribe_member(
                self,
                subscribe_fn(self._module, self._sensor_idx),
                self._handle_coordinator_update,
            )

    @callback
    def _refresh_native_value(self) -> None:
        """Read this sensor's value out of the model via the description."""
        self._attr_native_value = self.entity_description.value_fn(
            self._module, self._sensor_idx
        )


HUMIDITY_DESCRIPTION = HbtnSensorEntityDescription(
    key="humidity",
    device_class=SensorDeviceClass.HUMIDITY,
    native_unit_of_measurement=PERCENTAGE,
    value_fn=lambda module, idx: module.sensors[idx].value,
)
ILLUMINANCE_DESCRIPTION = HbtnSensorEntityDescription(
    key="illuminance",
    device_class=SensorDeviceClass.ILLUMINANCE,
    native_unit_of_measurement=LIGHT_LUX,
    value_fn=lambda module, idx: module.sensors[idx].value,
)
WIND_DESCRIPTION = HbtnSensorEntityDescription(
    key="wind",
    translation_key="wind",
    device_class=SensorDeviceClass.WIND_SPEED,
    native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
    suggested_display_precision=1,
    value_fn=lambda module, idx: module.sensors[idx].value,
)
WIND_PEAK_DESCRIPTION = HbtnSensorEntityDescription(
    key="wind_peak",
    translation_key="wind_peak",
    translated_name=True,
    device_class=SensorDeviceClass.WIND_SPEED,
    native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
    suggested_display_precision=1,
    value_fn=lambda module, idx: module.sensors[idx].value,
)
AIRQUALITY_DESCRIPTION = HbtnSensorEntityDescription(
    key="airquality",
    translation_key="airquality",
    native_unit_of_measurement=PERCENTAGE,
    value_fn=lambda module, idx: module.sensors[idx].value,
)
CURRENT_DESCRIPTION = HbtnSensorEntityDescription(
    key="current",
    device_class=SensorDeviceClass.CURRENT,
    native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
    value_fn=lambda module, idx: module.chan_currents[idx].value,
    subscribe_fn=lambda module, idx: module.chan_currents[idx],
    diag_check=True,
    disambiguate=True,
)
VOLTAGE_DESCRIPTION = HbtnSensorEntityDescription(
    key="voltage",
    device_class=SensorDeviceClass.VOLTAGE,
    native_unit_of_measurement=UnitOfElectricPotential.VOLT,
    value_fn=lambda module, idx: module.voltages[idx].value,
    subscribe_fn=lambda module, idx: module.voltages[idx],
    diag_check=True,
    disambiguate=True,
)
TIMEOUT_DESCRIPTION = HbtnSensorEntityDescription(
    key="timeout",
    translation_key="time_out",
    value_fn=lambda module, idx: module.chan_timeouts[idx].value,
    subscribe_fn=lambda module, idx: module.chan_timeouts[idx],
    diag_check=True,
    disambiguate=True,
)


class AnalogSensor(HbtnSensor):
    """Representation of a Sensor."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_translation_key = "analog_sensor"

    def __init__(
        self,
        module: Module,
        sensor: BusMember,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(module, sensor, coord, idx)
        self._attr_unique_id = f"{self._module.uid}_analog_in_{sensor.nmbr}"
        self._attr_name = self._attr_name
        self.sensor = sensor

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self.sensor, self._handle_coordinator_update)

    @callback
    def _refresh_native_value(self) -> None:
        """Read this sensor's value out of the model."""
        self._attr_native_value = self._module.analogins[self._sensor_idx].value


class TemperatureSensor(HbtnSensor):
    """Representation of a Sensor."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(
        self,
        module: Module,
        sensor: BusMember,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(module, sensor, coord, idx)
        self._attr_unique_id = (
            f"{module.uid}_temperature_external"
            if sensor.name == "Temperature ext."
            else f"{module.uid}_temperature"
        )
        if sensor.name == "Temperature ext.":
            self._attr_entity_registry_enabled_default = (
                False  # Entity will initially be disabled
            )


class EKeySensorId(HbtnSensor):
    """Representation of an ekey identifier sensor."""

    _attr_translation_key = "ekey_id"
    _attr_state_class = None

    def __init__(
        self,
        module: Module,
        sensor: BusMember,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(module, sensor, coord, idx)
        self.sensor = sensor
        self._attr_unique_id = f"{self._module.uid}_ekey_identifier"
        del self._attr_name

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self.sensor, self._handle_coordinator_update)


class EKeySensorFngr(HbtnSensor):
    """Representation of an ekey finger sensor."""

    _attr_translation_key = "ekey_finger"
    _attr_state_class = None

    def __init__(
        self,
        module: Module,
        sensor: BusMember,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(module, sensor, coord, idx)
        self.sensor = sensor
        self._attr_unique_id = f"{self._module.uid}_ekey_finger"
        del self._attr_name

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self.sensor, self._handle_coordinator_update)


class HbtnDiagSensor(CoordinatorEntity[HbtnCoordinator], SensorEntity):
    """Base representation of a Habitron sensor."""

    _attr_state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        module: Module,
        diag: BusMember,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize a Habitron sensor, pass coordinator to CoordinatorEntity."""
        super().__init__(coord, context=idx)
        self.idx = idx
        self._module = module
        self._diag_idx = diag.nmbr
        self._value = 0
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_entity_registry_enabled_default = (
            False  # Entity will initially be disabled
        )

    # To link this entity to its device, this property must return an
    # identifiers value matching that used in the module
    @property
    def device_info(self) -> DeviceInfo | None:
        """Return information to link this entity with the correct device."""
        return hbtn_device_info(self._module.uid)

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        # The first refresh ran before the platform was set up.
        self._refresh_native_value()

    @callback
    def _refresh_native_value(self) -> None:
        """Read this sensor's value out of the model."""
        if _host_diags_unavailable(self._module):
            self._attr_native_value = None
        else:
            self._attr_native_value = self._module.diags[self._diag_idx].value

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._refresh_native_value()
        self.async_write_ha_state()


class TemperatureDSensor(HostReadingMixin, HbtnDiagSensor):
    """Representation of a Sensor."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(
        self,
        module: Module,
        diag: BusMember,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(module, diag, coord, idx)
        if diag.name == "CPU Temperature":
            key, self._attr_translation_key = "cpu_temperature", "cpu_temperature"
        else:
            key, self._attr_translation_key = "power_temperature", "power_temp"
        self._attr_unique_id = f"{self._module.uid}_{key}"
        self._diag = diag

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        if isinstance(self._module, HbtnCoordinator):
            # Host readings change while the bus CRC stays the same.
            async_subscribe_member(self, self._diag, self._handle_coordinator_update)


class StatusSensor(HbtnDiagSensor):
    """Representation of a Sensor."""

    _attr_has_entity_name = True
    _attr_state_class = None
    _attr_translation_key = "module_status"

    def __init__(
        self,
        module: Module,
        diag: BusMember,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(module, diag, coord, idx)
        self._attr_unique_id = f"{self._module.uid}_module_status"

    @callback
    def _refresh_native_value(self) -> None:
        """Read this sensor's value out of the model."""
        self._attr_native_value = self._module.diags[self._diag_idx].value


class LogicSensor(HbtnSensor):
    """Representation of a logic state sensor."""

    _attr_translation_key = "logic_state"

    def __init__(
        self,
        module: Module,
        logic: Logic,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(module, logic, coord, idx)
        self.idx = logic.idx
        self.logic = logic
        self._attr_unique_id = f"{self._module.uid}_logic_{logic.nmbr}"
        self._attr_translation_placeholders = {
            "number": str(logic.nmbr + 1),
            "name": logic.name,
        }
        del self._attr_name

    @callback
    def _refresh_native_value(self) -> None:
        """Read this sensor's value out of the model."""
        self._attr_native_value = self._module.logic[self.idx].value


class LogicSensorPush(LogicSensor):
    """Representation of a logic state sensor for push update."""

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self.logic, self._handle_coordinator_update)


_TRANSLATED_HOST_KEYS = ("memory_usage", "disk_usage", "cpu_load")


class PercSensor(HostReadingMixin, HbtnSensor):
    """Representation of a percentage sensor."""

    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(
        self,
        module: HbtnCoordinator,
        perctg: BusMember,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(cast("Module", module), perctg, coord, idx)
        self._member = perctg
        self._is_diag = perctg.is_diagnostic
        # One class serves three readings; the key has to say which, or they
        # would share an id. Same keys as the core integration uses.
        name = perctg.name.lower()
        if name.startswith("memory"):
            key = "memory_usage"
        elif name.startswith("disk"):
            key = "disk_usage"
        elif name == "cpu load":
            key = "cpu_load"
        else:
            self._attr_icon = "mdi:percent-circle-outline"
            key = f"percentage_{perctg.nmbr}"
        if key in _TRANSLATED_HOST_KEYS:
            self._attr_translation_key = key
            del self._attr_name
        self._attr_unique_id = f"{self._module.uid}_{key}"
        if self._is_diag or key in ("memory_usage", "disk_usage"):
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
            self._attr_entity_registry_enabled_default = (
                False  # Entity will initially be disabled
            )

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        # Host readings change while the bus CRC stays the same.
        async_subscribe_member(self, self._member, self._handle_coordinator_update)

    @callback
    def _refresh_native_value(self) -> None:
        """Read this sensor's value out of the model."""
        if _host_diags_unavailable(self._module):
            self._attr_native_value = None
        elif self._is_diag:
            self._attr_native_value = self._module.diags[self._sensor_idx].value
        else:
            self._attr_native_value = self._module.sensors[self._sensor_idx].value


class FrequencySensor(HostReadingMixin, HbtnSensor):
    """Representation of a frequency sensor."""

    _attr_device_class = SensorDeviceClass.FREQUENCY
    _attr_native_unit_of_measurement = UnitOfFrequency.MEGAHERTZ

    def __init__(
        self,
        module: HbtnCoordinator,
        freq: BusMember,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(cast("Module", module), freq, coord, idx)
        self._member = freq
        self._is_diag = freq.is_diagnostic
        if freq.name.lower() == "cpu frequency":
            key = self._attr_translation_key = "cpu_frequency"
            del self._attr_name
        else:
            self._attr_icon = "mdi:sine-wave"
            key = f"frequency_{freq.nmbr}"
        self._attr_unique_id = f"{module.uid}_{key}"
        if self._is_diag:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
            self._attr_entity_registry_enabled_default = (
                False  # Entity will initially be disabled
            )

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        # Host readings change while the bus CRC stays the same.
        async_subscribe_member(self, self._member, self._handle_coordinator_update)

    @callback
    def _refresh_native_value(self) -> None:
        """Read this sensor's value out of the model."""
        if _host_diags_unavailable(self._module):
            self._attr_native_value = None
        elif self._is_diag:
            self._attr_native_value = self._module.diags[self._sensor_idx].value
        else:
            self._attr_native_value = self._module.sensors[self._sensor_idx].value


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


class EKeyUserNameSensor(CoordinatorEntity[HbtnCoordinator], SensorEntity):
    """Resolve a Fanekey ``Identifier`` value to the matching user's name."""

    _attr_has_entity_name = True
    _attr_translation_key = "ekey_user_name"

    def __init__(
        self,
        module: Module,
        nmbr: int,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the user-name sensor."""
        super().__init__(coord, context=idx)
        self.idx = idx
        self._module = module
        self._nmbr = nmbr
        self._attr_unique_id = f"{self._module.uid}_ekey_user_name"
        self._attr_device_info = hbtn_device_info(self._module.uid)
        # No seeded value: unknown until the reader reports someone. The literal
        # text "None" used to stand here, which reads like a name.

    async def async_added_to_hass(self) -> None:
        """Subscribe to the underlying sensor's push updates."""
        await super().async_added_to_hass()
        async_subscribe_member(
            self, self._module.sensors[self._nmbr], self._handle_coordinator_update
        )
        self._refresh_native_value()

    @callback
    def _refresh_native_value(self) -> None:
        """Show who the reader identified, as the library resolves it."""
        self._attr_native_value = decode_user(
            int(self._module.sensors[self._nmbr].value or 0), self._module.ids
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._refresh_native_value()
        self.async_write_ha_state()


class EKeyFingerNameSensor(CoordinatorEntity[HbtnCoordinator], SensorEntity):
    """Resolve a Fanekey ``Finger`` value to the matching finger name."""

    _attr_has_entity_name = True
    _attr_translation_key = "ekey_finger_name"
    _attr_device_class = SensorDeviceClass.ENUM

    # The keys are the library's, ordered by the hub's raw finger value.
    # Localized labels live in strings.json under
    # ``entity.sensor.ekey_finger_name.state`` — the state itself must not carry
    # display text.
    _attr_options = list(FINGER_KEYS)

    def __init__(
        self,
        module: Module,
        nmbr: int,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the finger-name sensor."""
        super().__init__(coord, context=idx)
        self.idx = idx
        self._module = module
        self._nmbr = nmbr
        self._attr_unique_id = f"{self._module.uid}_ekey_finger_name"
        self._attr_device_info = hbtn_device_info(self._module.uid)
        self._attr_native_value = None

    async def async_added_to_hass(self) -> None:
        """Subscribe to the underlying sensor's push updates."""
        await super().async_added_to_hass()
        async_subscribe_member(
            self, self._module.sensors[self._nmbr], self._handle_coordinator_update
        )
        self._refresh_native_value()

    @callback
    def _refresh_native_value(self) -> None:
        """Show which finger was presented, as the library resolves it."""
        self._attr_native_value = decode_finger(
            int(self._module.sensors[self._nmbr].value or 0)
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._refresh_native_value()
        self.async_write_ha_state()
