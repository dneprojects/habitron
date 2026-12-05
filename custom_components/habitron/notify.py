"""Platform for notification integration."""

from habitron_client import HbtnCommand, Module

from homeassistant.components.notify import NotifyEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_platform, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._helpers import (
    async_show_on_display,
    habitron_command,
    hbtn_device_info,
    resolve_stored_message,
    selected_message_id,
)
from .const import DOMAIN, SERVICE_CLEAR_SENT_MESSAGE, SERVICE_SEND_SELECTED_MESSAGE
from .coordinator import HabitronConfigEntry, HbtnCoordinator
from .text import DISPLAY_TYPES

PARALLEL_UPDATES = 1
GSM_TYPE = b"\x1e\x03"


def _gsm_unique_id(module: Module, gsm_number: HbtnCommand) -> str:
    """Return the SMS target's unique id, keyed by the stable number index."""
    return f"{module.uid}_sms_{gsm_number.nmbr}"


def _async_migrate_gsm_unique_ids(hass: HomeAssistant, modules: list[Module]) -> None:
    """Move SMS targets from the number text to the number index as unique id."""
    registry = er.async_get(hass)
    for module in modules:
        if module.typ != GSM_TYPE:
            continue
        for gsm_number in module.gsm_numbers:
            text = gsm_number.name.replace(" ", "").replace("-", "")
            old_uid = f"{module.uid}_sms_{text}"
            new_uid = _gsm_unique_id(module, gsm_number)
            if old_uid == new_uid or registry.async_get_entity_id(
                "notify", DOMAIN, new_uid
            ):
                continue
            if entity_id := registry.async_get_entity_id("notify", DOMAIN, old_uid):
                registry.async_update_entity(entity_id, new_unique_id=new_uid)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add notification entities for display and GSM modules."""
    coordinator = entry.runtime_data
    _async_migrate_gsm_unique_ids(hass, coordinator.router.modules)
    new_devices: list[NotifyEntity] = []
    for hbt_module in coordinator.router.modules:
        if hbt_module.typ in DISPLAY_TYPES:
            new_devices.append(HbtnDisplayMessage(hbt_module, coordinator))
        if hbt_module.typ == GSM_TYPE:
            new_devices.extend(
                HbtnGSMMessage(hbt_module, sms, coordinator)
                for sms in hbt_module.gsm_numbers
            )

    if new_devices:
        async_add_entities(new_devices)

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_SEND_SELECTED_MESSAGE, None, "async_send_selected_message"
    )
    platform.async_register_entity_service(
        SERVICE_CLEAR_SENT_MESSAGE, None, "async_clear_sent_message"
    )


class HbtnGSMMessage(CoordinatorEntity[HbtnCoordinator], NotifyEntity):
    """Representation of a Habitron GSM SMS target."""

    _attr_has_entity_name = True

    def __init__(
        self, module: Module, gsm_number: HbtnCommand, coordinator: HbtnCoordinator
    ) -> None:
        """Initialize a GSM SMS notify entity."""
        super().__init__(coordinator)
        self._module = module
        self.messages = module.messages
        self.sms_id = gsm_number.nmbr
        self._attr_name = f"SMS {gsm_number.name}"
        self._attr_unique_id = _gsm_unique_id(module, gsm_number)

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        return hbtn_device_info(self._module.uid)

    @habitron_command
    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Send a stored message as SMS; free text cannot be sent."""
        msg_id, _label = resolve_stored_message(self.messages, message)
        if msg_id is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_stored_message",
                translation_placeholders={"message": message},
            )
        await self.coordinator.client.send_sms(self._module.addr, msg_id, self.sms_id)

    async def async_clear_sent_message(self) -> None:
        """Refuse: an SMS cannot be taken back once it has been sent."""
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="sms_cannot_be_cleared"
        )

    @habitron_command
    async def async_send_selected_message(self) -> None:
        """Send whatever is picked in the module's message list to this number.

        The list says *what*, this entity says *to whom* -- which is why the
        action sits here and not on the list: one module's messages can go to
        any of its numbers.
        """
        await self.coordinator.client.send_sms(
            self._module.addr,
            selected_message_id(self.hass, self._module.uid),
            self.sms_id,
        )


class HbtnDisplayMessage(CoordinatorEntity[HbtnCoordinator], NotifyEntity):
    """A message on a module display, as a notify target.

    Sits beside ``text.<module>_message``: the text entity is the field you
    type into, this one is what an automation or a notification group sends
    to. Both take the same payload and end up on the same display.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "display_message"

    def __init__(self, module: Module, coordinator: HbtnCoordinator) -> None:
        """Initialize the display notify target."""
        super().__init__(coordinator)
        self._module = module
        self._attr_unique_id = f"{module.uid}_message"

    @property
    def device_info(self) -> DeviceInfo:
        """Return information to link this entity with the correct device."""
        return hbtn_device_info(self._module.uid)

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Show ``message`` on the display.

        A stored message is resolved to its text; anything else goes out
        unchanged. An empty message clears the display.
        """
        del title
        await async_show_on_display(self.hass, self._module.uid, message)

    async def async_send_selected_message(self) -> None:
        """Show whatever is currently picked in the module's message list."""
        nmbr = selected_message_id(self.hass, self._module.uid)
        name = next(
            (msg.name for msg in self._module.messages if msg.nmbr == nmbr), str(nmbr)
        )
        await async_show_on_display(self.hass, self._module.uid, name)

    async def async_clear_sent_message(self) -> None:
        """Clear the display, and the text entity's value with it."""
        await async_show_on_display(self.hass, self._module.uid, "")
