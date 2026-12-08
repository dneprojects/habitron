"""Platform for climate integration."""

import logging
from typing import Any

from habitron_client import Module, Sensor, SetValue

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._helpers import async_subscribe_member, habitron_command, hbtn_device_info
from .const import DOMAIN
from .coordinator import HabitronConfigEntry, HbtnCoordinator

PARALLEL_UPDATES = 1

_LOGGER = logging.getLogger(__name__)

MODE_TO_HVAC = {
    1: HVACMode.HEAT,
    2: HVACMode.COOL,
    3: HVACMode.HEAT_COOL,
    4: HVACMode.OFF,
}
HVAC_TO_MODE = {hvac: mode for mode, hvac in MODE_TO_HVAC.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add climate units for passed config_entry in HA."""
    coordinator = entry.runtime_data

    new_devices = []
    for hbt_module in coordinator.router.modules:
        if (hbt_module.mod_type[:16] == "Smart Controller") or (
            hbt_module.mod_type == "Smart Sensor"
        ):
            new_devices.append(HbtnClimate(hbt_module, coordinator, 0))

            if hbt_module.typ[0] == 1:
                new_devices.append(HbtnClimate(hbt_module, coordinator, 1))

                @callback
                def sync_second_unit(module: Module = hbt_module) -> None:
                    """Enable climate unit 2 in dual mode, disable it otherwise."""
                    registry = er.async_get(hass)
                    entity_id = registry.async_get_entity_id(
                        "climate", DOMAIN, f"{module.uid}_climate_2"
                    )
                    if not entity_id or not (reg := registry.async_get(entity_id)):
                        return
                    dual = module.climate_ctl12 == 2
                    if dual and reg.disabled_by is er.RegistryEntryDisabler.INTEGRATION:
                        _LOGGER.info("Enabling climate unit 2 for %s", module.uid)
                        registry.async_update_entity(entity_id, disabled_by=None)
                    elif not dual and reg.disabled_by is None:
                        _LOGGER.info("Disabling climate unit 2 for %s", module.uid)
                        registry.async_update_entity(
                            entity_id,
                            disabled_by=er.RegistryEntryDisabler.INTEGRATION,
                        )

                entry.async_on_unload(coordinator.async_add_listener(sync_second_unit))

    if new_devices:
        async_add_entities(new_devices)


class HbtnClimate(CoordinatorEntity[HbtnCoordinator], ClimateEntity):
    """Representation of habitron climate entities."""

    _attr_has_entity_name = True
    _attr_supported_features = (
        ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TARGET_TEMPERATURE
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL]
    _attr_min_temp = 12.5
    _attr_max_temp = 27.5
    _attr_target_temperature_step = 0.5

    def __init__(
        self,
        module: Module,
        coord: HbtnCoordinator,
        controller_idx: int,
    ) -> None:
        """Initialize climate unit with instance index (0 or 1)."""
        super().__init__(coord, context=module.uid)
        self._module: Module = module
        self._controller_idx = controller_idx
        self._attr_device_info = hbtn_device_info(module.uid)
        if controller_idx == 0:
            self._attr_unique_id = f"{module.uid}_climate"
            self._attr_translation_key = "climate"
        else:
            self._attr_unique_id = f"{module.uid}_climate_2"
            self._attr_translation_key = "climate_2"
            self._attr_entity_registry_enabled_default = module.climate_ctl12 == 2

        # By name: the Mini has air quality where the Touch has humidity.
        self._humidity: Sensor | None = next(
            (sensor for sensor in module.sensors if sensor.name == "Humidity"), None
        )
        if len(module.sensors) > 1:
            self._temperature = module.sensors[1 + controller_idx]
        else:
            self._temperature = module.sensors[0]
        self._setvalue: SetValue = module.setvalues[
            controller_idx if len(module.sensors) > 1 else 0
        ]

    async def async_added_to_hass(self) -> None:
        """Follow the pushed readings and setpoint."""
        await super().async_added_to_hass()
        for member in (self._temperature, self._setvalue, self._humidity):
            if member is not None:
                async_subscribe_member(self, member, self.async_write_ha_state)

    @property
    def native_current_temperature(self) -> float | None:
        """Return sensed temperature."""
        value = self._temperature.value
        return None if value is None else float(value)

    @property
    def current_humidity(self) -> float | None:
        """Return sensed humidity."""
        if self._humidity is None or self._humidity.value is None:
            return None
        return round(float(self._humidity.value))

    @property
    def native_target_temperature(self) -> float:
        """Return active target temperature."""
        return self._setvalue.value

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Return current operation mode."""
        return MODE_TO_HVAC.get(self._module.climate_settings)

    @habitron_command
    async def async_set_temperature(self, /, **kwargs: Any) -> None:
        """Set temperature."""
        if (temp := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        await self.coordinator.client.set_setpoint(
            self._module.addr, self._controller_idx + 1, round(temp * 10)
        )
        self._setvalue.value = temp
        # The setpoint number shows the same value.
        self._setvalue.notify()

    @habitron_command
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set operation mode for both instances."""
        mode = HVAC_TO_MODE[hvac_mode]
        await self.coordinator.client.set_climate_mode(
            self._module.addr, mode, self._module.climate_ctl12
        )
        self._module.climate_settings = mode
        # Both units of a module share the mode.
        self.coordinator.async_update_listeners()
