"""Platform for switch integration."""

from typing import cast

from habitron_client import BusMember, Flag, Module, Router, decode_module_faults

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._helpers import (
    HbtnAreaMixin,
    async_subscribe_member,
    deviating_area_id,
    hbtn_device_info,
)
from .const import CONF_ENTRY_TYPE, ENTRY_TYPE_SEA, SIGNAL_SATELLITE_LISTENING
from .coordinator import HabitronConfigEntry, HbtnCoordinator
from .sea import SEA_BINARY_SENSORS, SeaBinarySensor, SeaConfigEntry

PARALLEL_UPDATES = 1
TYPE_DIAG = 10  # diagnostic entity, hidden by default (was interfaces.TYPE_DIAG)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add binary sensors for Habitron inputs."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
        sea_entry = cast(SeaConfigEntry, entry)
        async_add_entities(
            SeaBinarySensor(sea_entry.runtime_data, description)
            for description in SEA_BINARY_SENSORS
        )
        return
    coordinator = entry.runtime_data
    hbtn_rt = coordinator.router

    area_names = {area.nmbr: area.name for area in hbtn_rt.areas}
    # Stamp a deviating area only on first creation, so user moves survive reloads.
    known_unique_ids = {
        registered.unique_id
        for registered in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
    }

    new_devices: list[BinarySensorEntity] = []
    for hbt_module in hbtn_rt.modules:
        for mod_input in hbt_module.inputs:
            if abs(mod_input.type) == 2:  # switch
                switch = InputSwitchPush(
                    mod_input, hbt_module, coordinator, len(new_devices)
                )
                if switch.unique_id not in known_unique_ids:
                    # Resolved only here, so a deleted area is not recreated on reload.
                    if area_name := deviating_area_id(
                        mod_input.area, hbt_module.area, area_names
                    ):
                        switch.set_initial_area(
                            ar.async_get(hass).async_get_or_create(area_name).id
                        )
                new_devices.append(switch)
        for mod_sensor in hbt_module.sensors:
            if mod_sensor.name == "Movement":
                new_devices.append(
                    MotionSensorPush(
                        mod_sensor, hbt_module, coordinator, len(new_devices)
                    )
                )
            elif mod_sensor.name == "Rain":
                new_devices.append(
                    RainSensor(mod_sensor, hbt_module, coordinator, len(new_devices))
                )
        if hbt_module.mod_type == "Smart Controller Touch":
            new_devices.append(ListeningStatusSensor(hbt_module))
        new_devices.append(
            ModuleHealthSensor(hbt_module, coordinator, len(new_devices))
        )
    for rt_stat in hbtn_rt.states:
        new_devices.append(HbtnState(rt_stat, hbtn_rt, coordinator, len(new_devices)))

    if new_devices:
        async_add_entities(new_devices)


class HbtnBinSensor(CoordinatorEntity[HbtnCoordinator], BinarySensorEntity):
    """Representation of habitron switch input entities."""

    _attr_has_entity_name = True

    def __init__(
        self,
        sens_or_inpt: BusMember,
        module: Module,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize an InputSwitch, pass coordinator to CoordinatorEntity."""
        super().__init__(coord, context=idx)
        self.idx: int = idx
        self._sens_or_inpt: BusMember = sens_or_inpt
        self._module: Module = module
        self._nmbr: int = sens_or_inpt.nmbr
        if sens_or_inpt.type < 0:
            # Entity will not show up
            self._attr_entity_registry_enabled_default = False

    # To link this entity to its device, this property must return an
    # identifiers value matching that used in the module
    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        return hbtn_device_info(self._module.uid)


class InputSwitch(HbtnAreaMixin, HbtnBinSensor):
    """Representation of habitron switch input entities."""

    _attr_translation_key = "input_switch"

    def __init__(
        self,
        inp: BusMember,
        module: Module,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize an InputSwitch, pass coordinator to CoordinatorEntity."""
        super().__init__(inp, module, coord, idx)
        self._attr_name = inp.name
        self._attr_unique_id: str = f"{self._module.uid}_input_{self._nmbr}"

    @property
    def is_on(self) -> bool:
        """Return whether the input is closed."""
        return self._module.inputs[self._nmbr].value == 1


class InputSwitchPush(InputSwitch):
    """Representation of habitron switch input entities for push update."""

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self._sens_or_inpt, self.async_write_ha_state)


class MotionSensor(HbtnBinSensor):
    """Representation of habitron button switch input."""

    _attr_device_class = BinarySensorDeviceClass.MOTION
    _attr_translation_key = "motion"

    def __init__(
        self,
        sensor: BusMember,
        module: Module,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize motion sensor."""
        super().__init__(sensor, module, coord, idx)
        self._attr_unique_id = f"{self._module.uid}_motion"

    @property
    def is_on(self) -> bool:
        """Return whether motion is detected."""
        return int(self._module.sensors[self._nmbr].value or 0) > 0


class MotionSensorPush(MotionSensor):
    """Representation of habitron button switch input for push update."""

    async def async_added_to_hass(self) -> None:
        """Run when this Entity has been added to HA."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self._sens_or_inpt, self.async_write_ha_state)


class RainSensor(HbtnBinSensor):
    """Representation of habitron button switch input."""

    _attr_device_class = BinarySensorDeviceClass.MOISTURE
    _attr_translation_key = "rain"

    def __init__(
        self,
        sensor: BusMember,
        module: Module,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize rain sensor."""
        super().__init__(sensor, module, coord, idx)
        self._attr_unique_id: str = f"{self._module.uid}_rain"

    @property
    def is_on(self) -> bool:
        """Return whether it rains."""
        return self._module.sensors[self._nmbr].value == 74


class HbtnState(CoordinatorEntity[HbtnCoordinator], BinarySensorEntity):
    """Representation of habitron state entities."""

    _attr_has_entity_name = True
    _attr_translation_key = "hub_state"

    def __init__(
        self,
        state: Flag,
        module: Module | Router,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize an Hbtnstate, pass coordinator to CoordinatorEntity."""
        super().__init__(coord, context=idx)
        self.idx: int = idx
        self._state: Flag = state
        self._module: Module | Router = module
        self._nmb: int = state.nmbr
        self._attr_unique_id: str = f"{self._module.uid}_state_{state.nmbr}"
        self._attr_name: str = state.name
        if state.type == TYPE_DIAG:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
            self._attr_entity_registry_enabled_default = False  # initially be disabled
        if state.type < 0:
            # Entity will not show up
            self._attr_entity_registry_enabled_default = False

    # To link this entity to its device, this property must return an
    # identifiers value matching that used in the module
    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        return hbtn_device_info(self._module.uid)

    @property
    def is_on(self) -> bool:
        """Return status of output."""
        return self._state.value == 1


class ModuleHealthSensor(CoordinatorEntity[HbtnCoordinator], BinarySensorEntity):
    """Per-module operate-mode health, fed by HbtnCoordinator ``SYS_ERR`` events.

    Bound to ``module.health`` (a one-byte fault bitmask, 0 = healthy). The
    entity is a diagnostic ``problem`` sensor; the active fault codes/labels are
    exposed as attributes. The user-facing "needs attention" surface is the
    repairs issue raised alongside it (see ``health.py``).
    """

    _attr_has_entity_name = True
    _attr_translation_key = "module_health"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        module: Module,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize the health sensor, pass coordinator to CoordinatorEntity."""
        super().__init__(coord, context=idx)
        self.idx: int = idx
        self._module: Module = module
        self._health: BusMember = module.health
        self._attr_unique_id: str = f"{module.uid}_health"

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        return hbtn_device_info(self._module.uid)

    @property
    def is_on(self) -> bool:
        """Return True while the module reports at least one fault."""
        return self._module.health.value != 0

    @property
    def extra_state_attributes(self) -> dict[str, list[str]]:
        """Expose the active fault codes and their labels."""
        faults = decode_module_faults(self._module.health.value)
        return {
            "fault_codes": [fault.code for fault in faults],
            "faults": [f"{fault.code}: {fault.label}" for fault in faults],
        }

    async def async_added_to_hass(self) -> None:
        """Subscribe to the health member's push updates."""
        await super().async_added_to_hass()
        self._health.add_listener(self.async_write_ha_state)

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe the health listener."""
        self._health.remove_listener(self.async_write_ha_state)
        await super().async_will_remove_from_hass()


class ListeningStatusSensor(BinarySensorEntity):
    """On while the panel's assist satellite listens."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.SOUND
    _attr_translation_key = "listening_status"
    _attr_should_poll = False

    def __init__(self, module: Module) -> None:
        """Initialize."""
        self._module: Module = module
        self._attr_is_on: bool = False
        self._attr_unique_id: str = f"{self._module.uid}_listening_status"
        self._stream_name: str = getattr(module, "stream_name", "")

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        return hbtn_device_info(self._module.uid)

    async def async_added_to_hass(self) -> None:
        """Follow the satellite's listening state."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_SATELLITE_LISTENING.format(self._stream_name),
                self.set_listening_state,
            )
        )

    @callback
    def set_listening_state(self, is_listening: bool) -> None:
        """Update the sensor's state from the satellite."""
        if self._attr_is_on != is_listening:
            self._attr_is_on = is_listening
            self.async_write_ha_state()
