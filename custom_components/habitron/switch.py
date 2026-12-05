"""Platform for switch integration."""

from typing import TYPE_CHECKING, Any, cast

from habitron_client import Flag, Led, Module, Output, SmartController

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._helpers import (
    HabitronEntity,
    HbtnAreaMixin,
    async_deviating_area,
    async_known_unique_ids,
    habitron_command,
    hbtn_device_info,
)
from .const import CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_SEA
from .coordinator import HabitronConfigEntry, HbtnCoordinator
from .sea import SEA_SWITCHES, SeaConfigEntry, SeaSwitch

if TYPE_CHECKING:
    from .ws_provider import HabitronWebRTCProvider

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add switches for passed config_entry in HA."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
        sea_entry = cast(SeaConfigEntry, entry)
        async_add_entities(
            SeaSwitch(sea_entry.runtime_data, description)
            for description in SEA_SWITCHES
        )
        return
    coordinator = entry.runtime_data
    router = coordinator.router
    coord = coordinator
    # Snapshot before adding so an output's deviating area is stamped only at
    # first creation and a reload never overwrites a later user area choice.
    known_unique_ids = async_known_unique_ids(hass, entry.entry_id)

    new_devices: list[SwitchEntity] = []
    for module in router.modules:
        for output in module.outputs:
            if abs(output.type) == 1:  # standard relay output
                switched = SwitchedOutput(coord, module, output, len(new_devices))
                if switched.unique_id not in known_unique_ids:
                    switched.set_initial_area(
                        async_deviating_area(hass, router, output.area, module.area)
                    )
                new_devices.append(switched)
        for led in module.leds:
            if led.type != 0:
                continue
            if module.typ == b"\x01\x04" and led.nmbr == 0:
                # CLED 0 is the ambient light on the Touch, not a switchable LED.
                continue
            new_devices.append(SwitchedLed(coord, module, led, len(new_devices)))
        for flag in module.flags:
            new_devices.append(
                HbtnFlag(
                    coord,
                    flag,
                    device_uid=module.uid,
                    mod_addr=module.addr,
                    idx=len(new_devices),
                )
            )
        if module.mod_type.startswith("Smart Controller"):
            new_devices.append(ClimateCtlSwitch(coord, module, len(new_devices)))
        if (
            isinstance(module, SmartController)
            and module.mod_type == "Smart Controller Touch"
            and coordinator.ws_provider is not None
        ):
            new_devices.append(MicrophoneSwitch(coord, module, coordinator.ws_provider))

    for flag in router.flags:
        new_devices.append(
            HbtnFlag(
                coord,
                flag,
                device_uid=router.uid,
                # The router answers as address 0 on the bus, like it does
                # for a device-registry push or a restart.
                mod_addr=0,
                idx=len(new_devices),
            )
        )

    if new_devices:
        async_add_entities(new_devices)


class SwitchedOutput(HbtnAreaMixin, HabitronEntity, SwitchEntity):
    """Representation of a Habitron relay output as a switch."""

    # Bus updates create hidden duplicate outputs; extend the area to them too.
    _initial_area_propagate = True

    def __init__(
        self, coordinator: HbtnCoordinator, module: Module, output: Output, idx: int
    ) -> None:
        """Initialize the output switch."""
        super().__init__(coordinator, module, output, idx)
        self._output = output
        self._nmbr = output.nmbr
        self._attr_name = (
            output.name if output.name.strip() else f"Out {output.nmbr + 1}"
        )
        self._attr_unique_id = f"{module.uid}_output_{output.nmbr}"
        if output.type < 0:
            self._attr_entity_registry_enabled_default = False

    @property
    def is_on(self) -> bool:
        """Return whether the output is on."""
        return self._output.is_on

    @habitron_command
    async def async_turn_on(self, /, **kwargs: Any) -> None:
        """Turn the output on."""
        await self.client.set_output(self._module.addr, self._nmbr + 1, True)

    @habitron_command
    async def async_turn_off(self, /, **kwargs: Any) -> None:
        """Turn the output off."""
        await self.client.set_output(self._module.addr, self._nmbr + 1, False)


class SwitchedLed(HabitronEntity, SwitchEntity):
    """Representation of a Habitron module background LED as a switch."""

    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self, coordinator: HbtnCoordinator, module: Module, led: Led, idx: int
    ) -> None:
        """Initialize the LED switch."""
        super().__init__(coordinator, module, led, idx)
        self._led = led
        self._nmbr = led.nmbr
        key = "led_white" if led.nmbr == 0 else "led_red"
        placeholders = {} if led.nmbr == 0 else {"nmbr": str(led.nmbr)}
        if led.name.strip():
            key = f"{key}_named"
            placeholders["name"] = led.name
        self._attr_translation_key = key
        self._attr_translation_placeholders = placeholders
        self._attr_unique_id = f"{module.uid}_led_{led.nmbr}"

    @property
    def is_on(self) -> bool:
        """Return whether the LED is on."""
        return self._led.is_on

    @property
    def icon(self) -> str:
        """Icon of the LED, based on number and state."""
        if (self._nmbr > 0) & self.is_on:
            return "mdi:circle-double"
        if (self._nmbr > 0) & (not self.is_on):
            return "mdi:circle-outline"
        if self.is_on:
            return "mdi:white-balance-sunny"
        return "mdi:circle-medium"

    @habitron_command
    async def async_turn_on(self, /, **kwargs: Any) -> None:
        """Turn the LED on."""
        await self.client.set_output(
            self._module.addr, self._module.led_output(self._nmbr), True
        )

    @habitron_command
    async def async_turn_off(self, /, **kwargs: Any) -> None:
        """Turn the LED off."""
        await self.client.set_output(
            self._module.addr, self._module.led_output(self._nmbr), False
        )


class HbtnFlag(CoordinatorEntity[HbtnCoordinator], SwitchEntity):
    """Representation of a Habitron flag (module or router) as a switch."""

    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_has_entity_name = True
    _attr_translation_key = "habitron_flag"

    def __init__(
        self,
        coordinator: HbtnCoordinator,
        flag: Flag,
        *,
        device_uid: str,
        mod_addr: int,
        idx: int,
    ) -> None:
        """Initialize the flag switch (router flags use the router address)."""
        super().__init__(coordinator, context=idx)
        self.idx = idx
        self._flag = flag
        self._mod_addr = mod_addr
        self._nmbr = flag.nmbr
        self._attr_name = flag.name
        self._attr_unique_id = f"{device_uid}_flag_{flag.nmbr}"
        self._attr_device_info = hbtn_device_info(device_uid)

    async def async_added_to_hass(self) -> None:
        """Subscribe to the flag's change notifications."""
        await super().async_added_to_hass()
        self._flag.add_listener(self.async_write_ha_state)

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe the flag listener."""
        self._flag.remove_listener(self.async_write_ha_state)
        await super().async_will_remove_from_hass()

    @property
    def is_on(self) -> bool:
        """Return whether the flag is set."""
        return self._flag.value == 1

    @habitron_command
    async def async_turn_on(self, /, **kwargs: Any) -> None:
        """Set the flag."""
        await self.coordinator.client.set_flag(self._mod_addr, self._nmbr, True)

    @habitron_command
    async def async_turn_off(self, /, **kwargs: Any) -> None:
        """Clear the flag."""
        await self.coordinator.client.set_flag(self._mod_addr, self._nmbr, False)


class ClimateCtlSwitch(CoordinatorEntity[HbtnCoordinator], SwitchEntity):
    """Switch to select the second climate controller of a Smart Controller."""

    _attr_has_entity_name = True
    _attr_translation_key = "climate_ctl"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False

    def __init__(
        self, coordinator: HbtnCoordinator, module: Module, idx: int = 0
    ) -> None:
        """Initialize the climate-control switch."""
        super().__init__(coordinator, context=idx)
        self.idx = idx
        self._module = module
        self._attr_unique_id = f"{module.uid}_climate_controller_2"
        self._attr_device_info = hbtn_device_info(module.uid)

    @property
    def is_on(self) -> bool:
        """Return whether the second climate controller is active."""
        return self._module.climate_ctl12 == 2

    async def _set_ctl12(self, ctl12: int) -> None:
        """Send the controller choice, then record it."""
        await self.coordinator.client.set_climate_mode(
            self._module.addr, self._module.climate_settings, ctl12
        )
        self._module.climate_ctl12 = ctl12
        self.async_write_ha_state()

    @habitron_command
    async def async_turn_on(self, /, **kwargs: Any) -> None:
        """Activate the second climate controller."""
        await self._set_ctl12(2)

    @habitron_command
    async def async_turn_off(self, /, **kwargs: Any) -> None:
        """Activate the first climate controller."""
        await self._set_ctl12(1)


class MicrophoneSwitch(CoordinatorEntity[HbtnCoordinator], SwitchEntity, RestoreEntity):
    """Switch to toggle the WebRTC microphone of a Smart Controller Touch."""

    _attr_has_entity_name = True
    _attr_translation_key = "microphone"

    def __init__(
        self,
        coordinator: HbtnCoordinator,
        module: SmartController,
        provider: HabitronWebRTCProvider,
    ) -> None:
        """Initialize the microphone switch."""
        super().__init__(coordinator)
        self._module = module
        self._provider = provider
        self._attr_unique_id = f"{module.uid}_microphone_mode"
        self._attr_device_info = hbtn_device_info(module.uid)
        self._attr_is_on = False

    async def async_added_to_hass(self) -> None:
        """Restore the last mode across a restart of Home Assistant."""
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            self._attr_is_on = last_state.state == STATE_ON

    def _send_audio_mode(self, *, enabled: bool) -> None:
        """Send the audio-mode command over the module's websocket."""
        ws_connection = self._provider.active_ws_connections.get(
            self._module.stream_name
        )
        if ws_connection is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="microphone_no_client"
            )
        ws_connection.send_message(
            {"type": "habitron/set_webrtc_audio_mode", "audio_enabled": enabled}
        )
        self._attr_is_on = enabled
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the microphone."""
        self._send_audio_mode(enabled=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the microphone."""
        self._send_audio_mode(enabled=False)
