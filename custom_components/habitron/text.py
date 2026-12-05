"""Text platform for Habitron module displays."""

from habitron_client import Module

from homeassistant.components.text import TextEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._helpers import habitron_command, hbtn_device_info, resolve_stored_message
from .coordinator import HabitronConfigEntry, HbtnCoordinator

PARALLEL_UPDATES = 1

# Module types whose display is driven by the bus ``send_message_text``
# command: the Smart Controllers, incl. Smart Touch (b"\x01\x04").
DISPLAY_TYPES = (b"\x01\x02", b"\x01\x03", b"\x01\x04", b"\x32\x01")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a display-text entity for each display-capable module."""
    coordinator = entry.runtime_data
    new_devices = [
        HbtnDisplayText(hbt_module, coordinator)
        for hbt_module in coordinator.router.modules
        if hbt_module.typ in DISPLAY_TYPES
    ]
    if new_devices:
        async_add_entities(new_devices)


class HbtnDisplayText(CoordinatorEntity[HbtnCoordinator], TextEntity):
    """Free-text message shown on a Habitron module display."""

    _attr_has_entity_name = True
    _attr_translation_key = "message"
    _attr_native_value = ""

    def __init__(self, module: Module, coordinator: HbtnCoordinator) -> None:
        """Initialize the display-text entity."""
        super().__init__(coordinator)
        self._module = module
        self._attr_unique_id = f"{module.uid}_message"
        self._attr_device_info = hbtn_device_info(module.uid)

    @habitron_command
    async def async_set_value(self, value: str) -> None:
        """Show ``value``, resolved against the stored messages, on the display.

        Sent as text: the hub acknowledges but never forwards ``1E 11 03``.
        """
        _nmbr, label = resolve_stored_message(self._module.messages, value)
        await self.coordinator.client.send_message_text(self._module.addr, label)
        self._attr_native_value = label
        self.async_write_ha_state()
