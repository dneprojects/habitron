"""Platform for light integration."""

from typing import Any

from habitron_client import ColorLed, Module, Output

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant, callback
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

# Module types carrying RGB colour LEDs: Smart Controller Touch and Mini.
COLOR_LED_TYPES = (b"\x01\x04", b"\x32\x01")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add lights for passed config_entry in HA."""
    coordinator = entry.runtime_data
    router = coordinator.router
    # Snapshot before adding so a dimmer's deviating area is stamped only at
    # first creation and a reload never overwrites a later user area choice.
    known_unique_ids = async_known_unique_ids(hass, entry.entry_id)

    new_devices: list[LightEntity] = []
    for hbt_module in router.modules:
        for mod_output in hbt_module.outputs:
            # |type| == 1 (standard output) is a switch entity; |type| == 2 dims.
            if abs(mod_output.type) == 2:
                dimmer = DimmedOutput(
                    mod_output, hbt_module, coordinator, len(new_devices)
                )
                if dimmer.unique_id not in known_unique_ids:
                    dimmer.set_initial_area(
                        async_deviating_area(
                            hass, router, mod_output.area, hbt_module.area
                        )
                    )
                new_devices.append(dimmer)

        if hbt_module.typ in COLOR_LED_TYPES:
            new_devices.extend(
                HbtnColorLight(cled, hbt_module, coordinator, len(new_devices))
                for cled in hbt_module.color_leds
            )
    if new_devices:
        async_add_entities(new_devices)


class SwitchedLight(HbtnAreaMixin, CoordinatorEntity[HbtnCoordinator], LightEntity):
    """Representation of a Habitron output as an on/off light."""

    _attr_has_entity_name = True
    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}

    def __init__(
        self, output: Output, module: Module, coord: HbtnCoordinator, idx: int
    ) -> None:
        """Initialize an HbtnLight, pass coordinator to CoordinatorEntity."""
        super().__init__(coord, context=idx)
        self.idx: int = idx
        self._output = output
        self._module = module
        if output.name.strip() == "":
            self._attr_name = f"Out {output.nmbr + 1}"
            self._attr_entity_registry_enabled_default = False
        else:
            self._attr_name = output.name
        if output.type < 0:
            self._attr_entity_registry_enabled_default = False
        self._nmbr: int = output.nmbr
        self._attr_unique_id: str | None = f"{module.uid}_output_{output.nmbr}"
        self._attr_device_info = hbtn_device_info(module.uid)

    async def async_added_to_hass(self) -> None:
        """Subscribe to the output's change notifications."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self._output, self._handle_coordinator_update)

    @property
    def is_on(self) -> bool:
        """Return status of output."""
        return self._output.is_on

    @habitron_command
    async def async_turn_on(self, /, **kwargs: Any) -> None:
        """Instruct the light to turn on."""
        await self.coordinator.client.set_output(
            self._module.addr, self._nmbr + 1, True
        )

    @habitron_command
    async def async_turn_off(self, /, **kwargs: Any) -> None:
        """Instruct the light to turn off."""
        await self.coordinator.client.set_output(
            self._module.addr, self._nmbr + 1, False
        )


class DimmedOutput(SwitchedLight):
    """Representation of a Habitron dimmable output."""

    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_translation_key = "dimmed_output"

    def __init__(
        self, output: Output, module: Module, coord: HbtnCoordinator, idx: int
    ) -> None:
        """Initialize a dimmable Habitron Light."""
        super().__init__(output, module, coord, idx)
        # A Smart Controller's dimmers sit on outputs 11 and 12.
        self._out_offs = 10 if module.typ[0] == 1 else 0
        self._dimmer = module.dimmers[self._nmbr - self._out_offs]
        # Last lit level in percent, restored by a plain turn_on.
        self._last_level: int = self._dimmer.brightness or 100

    async def async_added_to_hass(self) -> None:
        """Also follow the dimmer level, which the bus pushes separately."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self._dimmer, self._handle_coordinator_update)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Remember the last lit level, then write the state."""
        if self._dimmer.brightness > 0:
            self._last_level = self._dimmer.brightness
        super()._handle_coordinator_update()

    @property
    def brightness(self) -> int | None:
        """Return the brightness of the light."""
        return round(self._dimmer.brightness * 255 / 100)

    @habitron_command
    async def async_turn_on(self, /, **kwargs: Any) -> None:
        """Instruct the light to turn on (with optional brightness)."""
        if ATTR_BRIGHTNESS in kwargs:
            # Brightness 1..2 would round to level 0, which is off.
            self._last_level = max(1, round(kwargs[ATTR_BRIGHTNESS] * 100 / 255))
        await self.coordinator.client.set_dimmval(
            self._module.addr, self._nmbr - self._out_offs + 1, self._last_level
        )


_CORNER_ICONS = {
    0: "mdi:square-outline",
    1: "mdi:arrow-top-left-bold-box-outline",
    2: "mdi:arrow-top-right-bold-box-outline",
    3: "mdi:arrow-bottom-left-bold-box-outline",
    4: "mdi:arrow-bottom-right-bold-box-outline",
}


class HbtnColorLight(CoordinatorEntity[HbtnCoordinator], LightEntity):
    """Representation of a Habitron RGB colour LED."""

    _attr_has_entity_name = True
    _attr_color_mode = ColorMode.RGB
    _attr_supported_color_modes = {ColorMode.RGB}

    def __init__(
        self, led: ColorLed, module: Module, coord: HbtnCoordinator, idx: int
    ) -> None:
        """Initialize an HbtnLight, pass coordinator to CoordinatorEntity."""
        super().__init__(coord, context=idx)
        self.idx: int = idx
        self._led = led
        self._module = module
        self._nmbr: int = led.nmbr
        key = "color_ambient" if led.nmbr == 0 else "color_corner"
        placeholders = {} if led.nmbr == 0 else {"nmbr": str(led.nmbr)}
        if led.name.strip():
            key = f"{key}_named"
            placeholders["name"] = led.name
        self._attr_translation_key = key
        self._attr_translation_placeholders = placeholders
        self._brightness: int = 255
        self._rgb_color: tuple[int, int, int] = (255, 255, 255)
        self._attr_unique_id: str | None = f"{module.uid}_rgb_led_{led.nmbr}"
        self._attr_device_info = hbtn_device_info(module.uid)
        if led.type < 0:
            self._attr_entity_registry_enabled_default = False
        if led.nmbr in _CORNER_ICONS:
            self._attr_icon = _CORNER_ICONS[led.nmbr]
        self._sync_color()

    async def async_added_to_hass(self) -> None:
        """Subscribe to the colour-LED's change notifications."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self._led, self._handle_coordinator_update)

    @property
    def is_on(self) -> bool | None:
        """Return status of output."""
        return self._led.is_on

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the colour of the light."""
        return self._rgb_color

    @property
    def brightness(self) -> int:
        """Return the brightness of the light."""
        return self._brightness

    def _sync_color(self) -> None:
        """Split the LED's dimmed colour into a full colour and a brightness."""
        red, green, blue = self._led.rgb[:3]
        max_channel = max(red, green, blue)
        # All channels off: keep the last colour and brightness for a plain turn_on.
        if max_channel > 0:
            self._brightness = max_channel
            self._rgb_color = (
                min(round(red / max_channel * 255), 255),
                min(round(green / max_channel * 255), 255),
                min(round(blue / max_channel * 255), 255),
            )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._sync_color()
        self.async_write_ha_state()

    @habitron_command
    async def async_turn_on(self, /, **kwargs: Any) -> None:
        """Instruct the light to turn on."""
        rgb_color = self._rgb_color
        brightness = self._brightness
        if ATTR_RGB_COLOR in kwargs:
            rgb = kwargs[ATTR_RGB_COLOR]
            max_channel = max(rgb)
            if ATTR_BRIGHTNESS not in kwargs and max_channel > 0:
                # Same split as _sync_color, so write and read-back agree.
                brightness = max_channel
                rgb_color = tuple(min(round(c / max_channel * 255), 255) for c in rgb)
            else:
                rgb_color = rgb
        if ATTR_BRIGHTNESS in kwargs:
            brightness = kwargs[ATTR_BRIGHTNESS]

        bright_factor = brightness / 255.0
        dimmed_col = [max(round(c * bright_factor), 1) for c in rgb_color]
        await self.coordinator.client.set_rgbval(
            self._module.addr, self._nmbr, dimmed_col
        )
        self._rgb_color = rgb_color
        self._brightness = brightness
        self._led.is_on = True
        self._led.rgb = [*dimmed_col, 0]
        self.async_write_ha_state()

    @habitron_command
    async def async_turn_off(self, /, **kwargs: Any) -> None:
        """Instruct the light to turn off."""
        await self.coordinator.client.set_rgb_output(
            self._module.addr, self._nmbr, False
        )
        self._led.is_on = False
        self.async_write_ha_state()
