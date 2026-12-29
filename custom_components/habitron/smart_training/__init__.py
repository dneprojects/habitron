"""Connection of the Smart Training app with the hub and the Smart Touch panels."""

from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.helpers.hassio import is_hassio

from .app import async_setup_app_control
from .hub import async_setup_hub_link
from .service import async_attach_service
from .training import async_get_training

if TYPE_CHECKING:
    from ..coordinator import HabitronConfigEntry, HbtnCoordinator

__all__ = ["async_get_training", "async_setup_smart_training"]


async def async_setup_smart_training(
    hass: HomeAssistant, entry: HabitronConfigEntry, coordinator: HbtnCoordinator
) -> None:
    """Serve the app for a hub that is an app too."""
    if not coordinator.is_addon or not is_hassio(hass):
        return
    training = await async_get_training(hass)
    async_setup_hub_link(hass, entry, coordinator, training)
    entry.async_on_unload(async_attach_service(hass, training))
    async_setup_app_control(hass, entry, coordinator, training)
