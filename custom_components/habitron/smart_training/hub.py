"""Hand address and key of the Smart Training app on to the hub."""

from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Final

from habitron_client import HabitronBusError, HabitronError

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval

from ..pairing import entry_secret
from .const import SIGNAL_SIGN_ON
from .training import SmartTraining, async_get_training

if TYPE_CHECKING:
    from ..coordinator import HabitronConfigEntry, HbtnCoordinator

_LOGGER = logging.getLogger(__name__)

RETRY_INTERVAL: Final = timedelta(minutes=5)


async def async_send_to_hub(hass: HomeAssistant, coordinator: HbtnCoordinator) -> None:
    """Send the data once per connection, and again when they change.

    Only signed, to an app: the pairing secret comes from this machine's
    Supervisor, so a paired hub runs here and the key stays on the machine.
    """
    if not coordinator.is_addon or entry_secret(coordinator.entry) is None:
        return
    info = (await async_get_training(hass)).hub_info
    if info is None or coordinator.training_unknown:
        return
    if info == coordinator.training_sent:
        return
    try:
        await coordinator.client.send_training_info(info)
    except HabitronBusError as err:
        # Hubs up to 4.0.12 do not know the command and leave the operate mode
        # for it, so they are not asked again until the next connect.
        coordinator.training_unknown = not str(err).startswith("Error")
        _LOGGER.debug("Hub does not accept the data of Smart Training: %s", err)
    except (HabitronError, OSError) as err:
        _LOGGER.debug("Data of Smart Training not sent to the hub: %s", err)
        return
    coordinator.training_sent = info


@callback
def async_setup_hub_link(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    coordinator: HbtnCoordinator,
    training: SmartTraining,
) -> None:
    """Send a new address or key at once, and what did not arrive again."""

    @callback
    def _send(_now: datetime | None = None) -> None:
        if training.hub_info != coordinator.training_sent:
            entry.async_create_background_task(
                hass,
                async_send_to_hub(hass, coordinator),
                "habitron smart training hub",
            )

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_SIGN_ON, _send))
    entry.async_on_unload(
        async_track_time_interval(hass, _send, RETRY_INTERVAL, cancel_on_shutdown=True)
    )
    # A sign-on while the hub was read in.
    _send()
