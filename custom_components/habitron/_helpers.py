"""Shared helpers for the Habitron entity platforms.

* :class:`HabitronEntity` is the common base for every coordinator-driven
  Habitron entity: it links to the module device and binds a model member's
  change listener to ``async_write_ha_state`` (the v2 ``habitron_client`` model
  fires per-member listeners instead of the old descriptor callbacks).
* ``HbtnAreaMixin`` / ``deviating_area_id`` stamp an entity's deviating HA area
  (derived from the bus-side area index / module / router area names) once, at
  first creation, from ``async_added_to_hass``.
* ``hbtn_device_info`` builds the ``DeviceInfo`` dict linking an entity to its
  module device.
"""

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

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTR_MESSAGE_ID, DOMAIN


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


def deviating_area_id(
    area_index: int, area_member: int, area_ids: dict[int, str]
) -> str | None:
    """Return the HA area id an entity deviates into, or ``None``.

    ``area_index`` is the bus-side area number. It is a real deviation only when
    it is known and differs from the module's own ``area_member``; otherwise the
    entity inherits the device area (``None``).
    """
    if area_index in (0, area_member) or area_index not in area_ids:
        return None
    return area_ids[area_index]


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


@callback
def async_known_unique_ids(hass: HomeAssistant, entry_id: str) -> set[str]:
    """Return the unique ids already registered for a config entry."""
    return {
        registered.unique_id
        for registered in er.async_entries_for_config_entry(
            er.async_get(hass), entry_id
        )
    }


class HbtnAreaMixin(Entity):
    """Stamp a deviating area onto the entity, once, at first creation.

    The platform calls ``set_initial_area`` only for a newly-created entity (it
    snapshots the already-registered ids before adding). Applying it here in
    ``async_added_to_hass`` -- which runs *after* the entity is registered,
    unlike a pass right after ``async_add_entities`` -- means the area lands
    reliably on first creation and is never re-stamped on a reload, so a later
    user area move (or clearing it to the device area) survives.

    ``_initial_area_propagate`` extends the area to every *hidden* entity on the
    same device that shares the original name (bus updates create such duplicate
    hidden entities on the ``switch`` platform).
    """

    _initial_area_id: str | None = None
    _initial_area_propagate: bool = False

    def set_initial_area(self, area_id: str | None) -> None:
        """Stamp the area to apply once, when this entity is first created.

        The unique id only exists once the entity is built, so the platform
        cannot decide "newly created" before construction -- hence a setter
        rather than a constructor argument.
        """
        self._initial_area_id = area_id

    async def async_added_to_hass(self) -> None:
        """Apply the first-creation area after the base registration."""
        await super().async_added_to_hass()
        entry = self.registry_entry
        if self._initial_area_id is None or entry is None:
            return
        registry = er.async_get(self.hass)
        registry.async_update_entity(entry.entity_id, area_id=self._initial_area_id)
        if (
            not self._initial_area_propagate
            or not entry.hidden
            or entry.device_id is None
        ):
            return
        for dev_entity in er.async_entries_for_device(registry, entry.device_id):
            if dev_entity.original_name == entry.original_name:
                registry.async_update_entity(
                    dev_entity.entity_id, area_id=self._initial_area_id
                )


if TYPE_CHECKING:
    from .coordinator import HbtnCoordinator


def hbtn_device_info(uid: str) -> DeviceInfo:
    """Return the ``DeviceInfo`` dict that links an entity to its Habitron device.

    All Habitron entities live underneath the module identified by
    ``(DOMAIN, uid)`` in the HA device registry.
    """
    return DeviceInfo(identifiers={(DOMAIN, uid)})


class HabitronEntity(CoordinatorEntity["HbtnCoordinator"]):
    """Base for Habitron entities bound to a single model member.

    Holds the parsed :class:`~habitron_client.Module` and one of its members,
    links to the module device and—on add—subscribes the member's change
    listener so the HbtnCoordinator's pushed updates write HA state immediately. The
    commands are sent through ``self.client`` (the coordinator owns it); the
    model itself carries no back-reference.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: HbtnCoordinator,
        module: Module,
        member: BusMember,
        idx: int,
    ) -> None:
        """Initialize and link the entity to its module device."""
        super().__init__(coordinator, context=idx)
        self.idx = idx
        self._module = module
        self._member = member
        self._attr_device_info = hbtn_device_info(module.uid)

    @property
    def client(self) -> HabitronClient:
        """Return the bus client, for sending commands.

        Commands go straight to the library: a module's ``addr`` is its bus
        address and the wire semantics live there, so there is nothing for the
        integration to adapt on the way out.
        """
        return self.coordinator.client

    async def async_added_to_hass(self) -> None:
        """Subscribe to the member's change notifications (push updates)."""
        await super().async_added_to_hass()
        self._member.add_listener(self.async_write_ha_state)

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe the member listener."""
        self._member.remove_listener(self.async_write_ha_state)
        await super().async_will_remove_from_hass()


def resolve_stored_message(
    messages: list[HbtnCommand], payload: str
) -> tuple[int | None, str]:
    """Resolve what the user typed against a module's stored messages.

    Returns ``(nmbr, label)``: the id of the stored message to trigger, or
    ``None`` when the payload matches none of them, plus the text to show as
    the resolved value -- the stored message's name when one was found, the
    payload itself otherwise.

    The name is tried before the number on purpose. A stored message may well
    be called "3", and reading that as an index would hide it behind the
    message that happens to carry id 3. Spaces are ignored on both sides: the
    display notify has always compared that way, and a name typed with one
    space too few should still find its message.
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
    """Return the stored-message id the module's message list currently holds.

    The list entity is the only place this lives -- it is a select, and its
    option *is* the choice, so keeping a second copy elsewhere would just be
    another thing to get out of step. It is found by its unique_id, which is
    stable whatever the user renames the entity to, and carries the id as an
    attribute so nothing has to parse the label back apart.
    """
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

    Everything that writes to a display goes this way -- the notify target and
    its actions included -- so the text entity stays the one place that knows
    what was last sent there. Writing to the bus directly would leave its value
    standing while the display already showed something else.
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
