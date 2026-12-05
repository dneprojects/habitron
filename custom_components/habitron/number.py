"""Platform for number integration."""

from habitron_client import Dimmer, Module, SetValue

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._helpers import (
    HbtnAreaMixin,
    async_deviating_area,
    async_known_unique_ids,
    async_subscribe_member,
    habitron_command,
    hbtn_device_info,
)
from .coordinator import HabitronConfigEntry, HbtnCoordinator

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add input_number for passed config_entry in HA."""
    coordinator = entry.runtime_data
    router = coordinator.router
    # Snapshot before adding so an analog output's deviating area is stamped
    # only at first creation and a reload never overwrites a later user choice.
    known_unique_ids = async_known_unique_ids(hass, entry.entry_id)

    new_devices: list[NumberEntity] = []
    for hbt_module in router.modules:
        for set_val in hbt_module.setvalues:
            new_devices.append(
                HbtnSetTemperature(set_val, hbt_module, coordinator, len(new_devices))
            )
        for analog_out in hbt_module.analog_outputs:
            if abs(analog_out.type) == 8:  # analogue output
                analog = HbtnAnalogOutput(
                    analog_out, hbt_module, coordinator, len(new_devices)
                )
                if analog.unique_id not in known_unique_ids:
                    analog.set_initial_area(
                        async_deviating_area(
                            hass, router, analog_out.area, hbt_module.area
                        )
                    )
                new_devices.append(analog)

    if new_devices:
        async_add_entities(new_devices)


class HbtnSetTemperature(CoordinatorEntity[HbtnCoordinator], NumberEntity):
    """Representation of a settable temperature value."""

    _attr_has_entity_name = True
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_max_value = 27.5
    _attr_native_min_value = 12.5
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX

    def __init__(
        self, setval: SetValue, module: Module, coord: HbtnCoordinator, idx: int
    ) -> None:
        """Initialize a Habitron set value, pass coordinator to CoordinatorEntity."""
        super().__init__(coord, context=idx)
        self.idx = idx
        self._setval = setval
        self._module = module
        self._attr_name = setval.name
        self._attr_unique_id = f"{module.uid}_set_temperature_{setval.nmbr + 1}"
        self._attr_device_info = hbtn_device_info(module.uid)

    async def async_added_to_hass(self) -> None:
        """Follow the pushed setpoint."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self._setval, self.async_write_ha_state)

    @property
    def native_value(self) -> float:
        """Return the setpoint."""
        return self._setval.value

    @habitron_command
    async def async_set_native_value(self, value: float) -> None:
        """Set the new value."""
        await self.coordinator.client.set_setpoint(
            self._module.addr, self._setval.nmbr + 1, round(value * 10)
        )
        self._setval.value = value
        self.async_write_ha_state()


class HbtnAnalogOutput(HbtnAreaMixin, CoordinatorEntity[HbtnCoordinator], NumberEntity):
    """Representation of an analogue output number."""

    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_max_value = 100.0
    _attr_native_min_value = 0.0
    _attr_translation_key = "analog_output"
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(
        self, output: Dimmer, module: Module, coord: HbtnCoordinator, idx: int
    ) -> None:
        """Initialize a Habitron analogue value, pass coordinator to base."""
        super().__init__(coord, context=idx)
        self.idx: int = idx
        self._output = output
        self._module = module
        self._attr_name = (
            output.name if output.name.strip() else f"Out {output.nmbr + 1}"
        )
        self._attr_unique_id: str | None = f"{module.uid}_output_{output.nmbr}"
        if output.type < 0:
            self._attr_entity_registry_enabled_default = False
        self._attr_device_info = hbtn_device_info(module.uid)

    async def async_added_to_hass(self) -> None:
        """Follow the pushed output level."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self._output, self.async_write_ha_state)

    @property
    def native_value(self) -> float:
        """Return the output level."""
        return self._output.brightness

    @habitron_command
    async def async_set_native_value(self, value: float) -> None:
        """Set the new value."""
        level = int(value)
        await self.coordinator.client.set_dimmval(
            self._module.addr, Module.ANALOG_OUT_CHANNEL, level
        )
        self._output.brightness = level
        self.async_write_ha_state()
