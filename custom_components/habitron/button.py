"""Platform for button integration."""

from habitron_client import HbtnCommand, Logic, Module, Router, SmartController

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._helpers import habitron_command, hbtn_device_info
from .const import DOMAIN
from .coordinator import HabitronConfigEntry, HbtnCoordinator

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add button for passed config_entry in HA."""
    coordinator = entry.runtime_data
    hbtn_rt = coordinator.router

    new_devices: list[ButtonEntity] = []
    for hbt_module in hbtn_rt.modules:
        new_devices.extend(
            DirCmdButton(dir_cmd, hbt_module, coordinator)
            for dir_cmd in hbt_module.dir_commands
        )
        new_devices.extend(
            VisCmdButton(vis_cmd, hbt_module, coordinator)
            for vis_cmd in hbt_module.vis_commands
        )
        for mod_logic in hbt_module.logic:
            if mod_logic.type == 5:
                new_devices.append(CountUpButton(mod_logic, hbt_module, coordinator))
                new_devices.append(CountDownButton(mod_logic, hbt_module, coordinator))
        if (
            isinstance(hbt_module, SmartController)
            and hbt_module.mod_type == "Smart Controller Touch"
        ):
            new_devices.append(SpeechButton(hbt_module, coordinator))
        new_devices.append(RestartButton(hbt_module, coordinator))
    # Router-level commands as buttons
    new_devices.extend(
        CollCmdButton(coll_cmd, coordinator) for coll_cmd in hbtn_rt.coll_commands
    )
    new_devices.append(RestartButton(hbtn_rt, coordinator))
    new_devices.append(RestartFwdTableButton(hbtn_rt, coordinator))
    new_devices.append(RestartAllButton(hbtn_rt, coordinator))
    new_devices.append(RestartHubButton(coordinator))
    new_devices.append(RebootHubButton(coordinator))
    new_devices.extend(
        ResetChannelPowerButton(hbtn_rt, coordinator, ch + 1) for ch in range(4)
    )

    if new_devices:
        async_add_entities(new_devices)


class HbtnButton(CoordinatorEntity[HbtnCoordinator], ButtonEntity):
    """Base for Habitron buttons, available while the hub answers."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: HbtnCoordinator, device_uid: str) -> None:
        """Link the button to its device."""
        super().__init__(coordinator)
        self._attr_device_info = hbtn_device_info(device_uid)


class CollCmdButton(HbtnButton):
    """Button to trigger a collective (router) command."""

    _attr_translation_key = "collective_command"

    def __init__(self, coll_cmd: HbtnCommand, coordinator: HbtnCoordinator) -> None:
        """Initialize a collective-command button."""
        super().__init__(coordinator, coordinator.router.uid)
        self._nmbr = coll_cmd.nmbr
        self._attr_translation_placeholders = {
            "nmbr": str(self._nmbr),
            "name": coll_cmd.name,
        }
        self._attr_unique_id = f"{coordinator.uid}_collective_command_{self._nmbr}"

    @habitron_command
    async def async_press(self) -> None:
        """Handle the button press."""
        await self.coordinator.client.call_coll_command(self._nmbr)


class DirCmdButton(HbtnButton):
    """Button to trigger a direct command on a module."""

    _attr_translation_key = "direct_command"

    def __init__(
        self, dir_cmd: HbtnCommand, module: Module, coordinator: HbtnCoordinator
    ) -> None:
        """Initialize a direct-command button."""
        super().__init__(coordinator, module.uid)
        self._module = module
        self._nmbr = dir_cmd.nmbr
        self._attr_translation_placeholders = {
            "nmbr": str(self._nmbr),
            "name": dir_cmd.name,
        }
        self._attr_unique_id = f"{module.uid}_direct_command_{self._nmbr}"

    @habitron_command
    async def async_press(self) -> None:
        """Handle the button press."""
        await self.coordinator.client.call_dir_command(self._module.addr, self._nmbr)


class VisCmdButton(HbtnButton):
    """Button to trigger a visualization command on a module."""

    _attr_translation_key = "vis_command"

    def __init__(
        self, vis_cmd: HbtnCommand, module: Module, coordinator: HbtnCoordinator
    ) -> None:
        """Initialize a visualization-command button."""
        super().__init__(coordinator, module.uid)
        self._module = module
        self._nmbr = vis_cmd.nmbr
        no_hi, no_lo = divmod(self._nmbr, 256)
        self._attr_translation_placeholders = {
            "high": str(no_hi),
            "low": str(no_lo),
            "name": vis_cmd.name,
        }
        self._attr_unique_id = f"{module.uid}_vis_command_{self._nmbr}"

    @habitron_command
    async def async_press(self) -> None:
        """Handle the button press."""
        await self.coordinator.client.call_vis_command(self._module.addr, self._nmbr)


class RestartButton(HbtnButton):
    """Button to restart a single module or the router."""

    _attr_translation_key = "module_reset"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, target: Module | Router, coordinator: HbtnCoordinator) -> None:
        """Initialize a restart button for a module or the router."""
        super().__init__(coordinator, target.uid)
        self._target = target
        self._attr_unique_id = f"{target.uid}_restart"

    @habitron_command
    async def async_press(self) -> None:
        """Handle the button press."""
        if isinstance(self._target, Module):
            await self.coordinator.client.module_restart(self._target.addr)
        else:
            await self.coordinator.client.module_restart(0)


class RestartFwdTableButton(HbtnButton):
    """Button to restart the router forwarding table."""

    _attr_translation_key = "restart_fwd_table"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, router: Router, coordinator: HbtnCoordinator) -> None:
        """Initialize the forward-table restart button."""
        super().__init__(coordinator, router.uid)
        self._attr_unique_id = f"{router.uid}_restart_forward_table"

    @habitron_command
    async def async_press(self) -> None:
        """Handle the button press."""
        await self.coordinator.client.restart_fwd_tbl()


class RestartAllButton(HbtnButton):
    """Button to restart all modules."""

    _attr_translation_key = "router_reset_all"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, router: Router, coordinator: HbtnCoordinator) -> None:
        """Initialize the reset-all button."""
        super().__init__(coordinator, router.uid)
        self._attr_unique_id = f"{router.uid}_restart_all_modules"

    @habitron_command
    async def async_press(self) -> None:
        """Handle the button press."""
        await self.coordinator.client.module_restart(0xFF)


class RestartHubButton(HbtnButton):
    """Button to restart the SmartHub."""

    _attr_translation_key = "hub_restart"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: HbtnCoordinator) -> None:
        """Initialize the hub-restart button."""
        super().__init__(coordinator, coordinator.uid)
        self._attr_unique_id = f"{coordinator.uid}_restart"

    @habitron_command
    async def async_press(self) -> None:
        """Handle the button press."""
        await self.coordinator.restart()


class RebootHubButton(HbtnButton):
    """Button to reboot the SmartHub."""

    _attr_translation_key = "hub_reboot"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: HbtnCoordinator) -> None:
        """Initialize the hub-reboot button."""
        super().__init__(coordinator, coordinator.uid)
        self._attr_unique_id = f"{coordinator.uid}_reboot"

    @habitron_command
    async def async_press(self) -> None:
        """Handle the button press."""
        await self.coordinator.reboot()


class CountUpButton(HbtnButton):
    """Button to increment a counter."""

    _attr_translation_key = "count_up"

    def __init__(
        self, counter: Logic, module: Module, coordinator: HbtnCoordinator
    ) -> None:
        """Initialize a count-up button."""
        super().__init__(coordinator, module.uid)
        self._module = module
        self._nmbr = counter.nmbr + 1
        self._attr_translation_placeholders = {
            "nmbr": str(self._nmbr),
            "name": counter.name,
        }
        self._attr_unique_id = f"{module.uid}_counter_up_{self._nmbr}"

    @habitron_command
    async def async_press(self) -> None:
        """Handle the button press."""
        await self.coordinator.client.inc_dec_counter(self._module.addr, self._nmbr, 1)


class CountDownButton(HbtnButton):
    """Button to decrement a counter."""

    _attr_translation_key = "count_down"

    def __init__(
        self, counter: Logic, module: Module, coordinator: HbtnCoordinator
    ) -> None:
        """Initialize a count-down button."""
        super().__init__(coordinator, module.uid)
        self._module = module
        self._nmbr = counter.nmbr + 1
        self._attr_translation_placeholders = {
            "nmbr": str(self._nmbr),
            "name": counter.name,
        }
        self._attr_unique_id = f"{module.uid}_counter_down_{self._nmbr}"

    @habitron_command
    async def async_press(self) -> None:
        """Handle the button press."""
        await self.coordinator.client.inc_dec_counter(self._module.addr, self._nmbr, 2)


class ResetChannelPowerButton(HbtnButton):
    """Button to power-cycle a router channel."""

    _attr_translation_key = "power_cycle"

    def __init__(
        self, router: Router, coordinator: HbtnCoordinator, channel: int
    ) -> None:
        """Initialize a power-cycle button."""
        super().__init__(coordinator, router.uid)
        self._chan = channel
        self._attr_translation_placeholders = {"channel": str(channel)}
        self._attr_unique_id = f"{router.uid}_power_cycle_{self._chan}"

    @habitron_command
    async def async_press(self) -> None:
        """Handle the button press."""
        await self.coordinator.client.power_cycle_channel(self._chan)


class SpeechButton(HbtnButton):
    """Button to trigger a voice-input request on a Smart Controller Touch."""

    _attr_translation_key = "voice_input"

    def __init__(self, module: SmartController, coordinator: HbtnCoordinator) -> None:
        """Initialize a speech button."""
        super().__init__(coordinator, module.uid)
        self._module = module
        self._provider = coordinator.ws_provider
        self._attr_unique_id = f"{module.uid}_activate_voice_input"

    async def async_press(self) -> None:
        """Ask the panel's client to start listening."""
        stream_name = self._module.stream_name
        connections = self._provider.active_ws_connections if self._provider else {}
        if (ws_connection := connections.get(stream_name)) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="voice_no_client"
            )
        satellite = (
            self._provider.assist_satellites.get(stream_name)
            if self._provider
            else None
        )
        if satellite is None or satellite.recognition_disabled:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="voice_disabled"
            )
        ws_connection.send_message(
            {
                "type": "habitron/voice_activate_request",
                "payload": {"entity_id": satellite.entity_id},
            }
        )
