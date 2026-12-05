"""Base for entities served by a panel's websocket client."""

from typing import TYPE_CHECKING

from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .provider import SIGNAL_CLIENT_CHANGED

if TYPE_CHECKING:
    from .provider import HabitronWebRTCProvider


class HbtnPanelEntity(Entity):
    """Entity that is available while its panel client is connected."""

    _provider: HabitronWebRTCProvider
    _stream_name: str

    @property
    def available(self) -> bool:
        """Return True while the panel client is connected."""
        return (
            super().available
            and self._stream_name in self._provider.active_ws_connections
        )

    async def async_added_to_hass(self) -> None:
        """Write the state whenever the panel connects or disconnects."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CLIENT_CHANGED.format(self._stream_name),
                self.async_write_ha_state,
            )
        )
