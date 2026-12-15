"""Shared helpers for the Habitron entity platforms."""

from collections.abc import Awaitable, Callable, Coroutine
from functools import partial, wraps
from typing import TYPE_CHECKING, Any, Concatenate

from habitron_client import (
    BusMember,
    HabitronClient,
    HabitronError,
    HbtnCommand,
    Module,
    Router,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTR_MESSAGE_ID, DOMAIN, TYPE_COMPACT


def is_controller(typ: bytes) -> bool:
    """Return True for every Smart Controller: XL, Touch and Compact."""
    return typ[:1] == b"\x01" or typ == TYPE_COMPACT


def habitron_command[_E: Entity, **_P, _R](
    func: Callable[Concatenate[_E, _P], Awaitable[_R]],
) -> Callable[Concatenate[_E, _P], Coroutine[Any, Any, _R]]:
    """Raise library errors of an entity command as a translated error."""

    @wraps(func)
    async def wrapper(entity: _E, /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return await func(entity, *args, **kwargs)
        except HabitronError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    return wrapper


@callback
def async_subscribe_member(
    entity: Entity, member: BusMember, listener: Callable[[], None]
) -> None:
    """Listen to ``member`` until ``entity`` is removed."""
    member.add_listener(listener)
    entity.async_on_remove(partial(member.remove_listener, listener))


@callback
def async_deviating_area(
    hass: HomeAssistant, router: Router, area_index: int, area_member: int
) -> str | None:
    """Return the HA area a new entity deviates into, creating only that area."""
    if area_index in (0, area_member):
        return None
    for area in router.areas:
        if area.nmbr == area_index:
            return ar.async_get(hass).async_get_or_create(area.name).id
    return None


class NewEntityAreas:
    """Deviating areas of a platform's new entities, so user moves survive reloads.

    Stamped on registry creation, since a disabled entity is never added. A
    deleted entity counts as known: re-adding it restores the user's settings.
    ``propagate`` extends the area to hidden same-named entities of the device.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        domain: Platform,
        *,
        propagate: bool = False,
    ) -> None:
        """Note the unique ids the registry already knows for this platform."""
        self._hass = hass
        self._entry = entry
        self._domain = domain
        self._propagate = propagate
        self._registry = er.async_get(hass)
        self._known = {
            registered.unique_id
            for registered in er.async_entries_for_config_entry(
                self._registry, entry.entry_id
            )
            if registered.domain == domain
        } | {
            unique_id
            for deleted_domain, platform, unique_id in self._registry.deleted_entities
            if deleted_domain == domain and platform == DOMAIN
        }
        self._areas: dict[str, str] = {}

    @callback
    def add(
        self, unique_id: str | None, router: Router, area_index: int, area_member: int
    ) -> None:
        """Remember the area of a new entity that sits elsewhere than its module."""
        if (
            unique_id is not None
            and unique_id not in self._known
            and (
                area_id := async_deviating_area(
                    self._hass, router, area_index, area_member
                )
            )
        ):
            self._areas[unique_id] = area_id

    @callback
    def async_listen(self) -> None:
        """Stamp the remembered areas as the entities are registered."""
        if self._areas:
            self._entry.async_on_unload(
                self._hass.bus.async_listen(
                    er.EVENT_ENTITY_REGISTRY_UPDATED, self._async_stamp
                )
            )

    @callback
    def _async_stamp(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        if event.data["action"] != "create":
            return
        registered = self._registry.async_get(event.data["entity_id"])
        if (
            registered is None
            or registered.config_entry_id != self._entry.entry_id
            or registered.domain != self._domain
            or not (area_id := self._areas.pop(registered.unique_id, None))
        ):
            return
        self._registry.async_update_entity(registered.entity_id, area_id=area_id)
        if not self._propagate or not registered.hidden or not registered.device_id:
            return
        for dev_entity in er.async_entries_for_device(
            self._registry, registered.device_id
        ):
            if dev_entity.original_name == registered.original_name:
                self._registry.async_update_entity(
                    dev_entity.entity_id, area_id=area_id
                )


if TYPE_CHECKING:
    from .coordinator import HbtnCoordinator


def hbtn_device_info(uid: str) -> DeviceInfo:
    """Return the ``DeviceInfo`` that links an entity to its Habitron device."""
    return DeviceInfo(identifiers={(DOMAIN, uid)})


class HabitronEntity(CoordinatorEntity["HbtnCoordinator"]):
    """Base for Habitron entities bound to a single model member."""

    _attr_has_entity_name = True
    # Members the bus does not push are only refreshed by the poll.
    _follows_member = True

    def __init__(
        self,
        coordinator: HbtnCoordinator,
        module: Module | Router,
        member: BusMember,
        idx: int,
    ) -> None:
        """Initialize and link the entity to its module device."""
        super().__init__(coordinator, context=idx)
        self.idx = idx
        self._module = module
        self._member = member
        self._nmbr = member.nmbr
        self._attr_device_info = hbtn_device_info(module.uid)
        if member.type < 0:
            # Negative type marks a disabled bus member.
            self._attr_entity_registry_enabled_default = False

    @property
    def client(self) -> HabitronClient:
        """Return the bus client, for sending commands."""
        return self.coordinator.client

    def _name_from_bus(self, name: str, unnamed_key: str) -> None:
        """Take the bus name; without one, a translated name with the number."""
        self._attr_translation_placeholders = {"nmbr": str(self._nmbr + 1)}
        if name.strip():
            self._attr_name = name
        else:
            self._attr_translation_key = unnamed_key

    async def async_added_to_hass(self) -> None:
        """Follow the member's pushed changes."""
        await super().async_added_to_hass()
        if self._follows_member:
            async_subscribe_member(self, self._member, self._handle_member_update)

    @callback
    def _handle_member_update(self) -> None:
        """Take a pushed change like a poll result."""
        self._handle_coordinator_update()


def resolve_stored_message(
    messages: list[HbtnCommand], payload: str
) -> tuple[int | None, str]:
    """Resolve what the user typed against a module's stored messages.

    Returns ``(nmbr or None, label)``. Names win over numbers, since a message
    may be called "3"; spaces are ignored.
    """
    stripped = payload.strip()
    squashed = stripped.replace(" ", "")
    for msg in messages:
        if squashed == msg.name.replace(" ", ""):
            return msg.nmbr, msg.name
    if stripped.isdigit():
        wanted = int(stripped)
        for msg in messages:
            if msg.nmbr == wanted:
                return msg.nmbr, msg.name
    return None, payload


def selected_message_id(hass: HomeAssistant, module_uid: str) -> int:
    """Return the stored-message id the module's message list select holds."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"{module_uid}_stored_message"
    )
    state = hass.states.get(entity_id) if entity_id else None
    message_id = state.attributes.get(ATTR_MESSAGE_ID) if state else None
    if message_id is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="no_message_selected"
        )
    return int(message_id)


async def async_show_on_display(
    hass: HomeAssistant, module_uid: str, value: str
) -> None:
    """Put ``value`` on a module's display through its text entity.

    The text entity must stay the one place knowing what the display shows.
    """
    entity_id = er.async_get(hass).async_get_entity_id(
        "text", DOMAIN, f"{module_uid}_message"
    )
    if entity_id is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="no_display_entity"
        )
    await hass.services.async_call(
        "text", "set_value", {"entity_id": entity_id, "value": value}, blocking=True
    )
