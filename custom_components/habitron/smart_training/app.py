"""Run the Smart Training app only while a Smart Controller Touch is installed."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any, Final

from aiohasupervisor import SupervisorClient, SupervisorError
from aiohasupervisor.models import AddonState, SupervisorState

from homeassistant.components.hassio import get_supervisor_client
from homeassistant.components.hassio.const import EVENT_ADDON, EVENT_SUPERVISOR_EVENT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util.hass_dict import HassKey

from ..const import DOMAIN
from .training import SmartTraining

if TYPE_CHECKING:
    from ..coordinator import HabitronConfigEntry, HbtnCoordinator

_LOGGER = logging.getLogger(__name__)

# The Supervisor prefixes the slug with the app repository.
_SLUG_SUFFIX: Final = "smart_training"
# Finds a newly installed app and retries after a Supervisor error.
CHECK_INTERVAL: Final = timedelta(minutes=5)


@dataclass
class _AppState:
    """What was seen of the app; outlives a reload of the entry."""

    # Last seen running, and not stopped by this integration since.
    running: bool = False
    # Ended with an error while watched: a crash, or a stop that took too long.
    failed: bool = False
    # A failed start or stop is reported once, not on every check.
    failure_logged: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_DATA_APP_STATE: HassKey[_AppState] = HassKey(f"{DOMAIN}_smart_training_app")


@callback
def async_setup_app_control(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    coordinator: HbtnCoordinator,
    training: SmartTraining,
) -> None:
    """Keep the app running or stopped as the installed modules require."""
    hass.data.setdefault(_DATA_APP_STATE, _AppState())

    @callback
    def _check(_now: datetime | None = None) -> None:
        entry.async_create_background_task(
            hass,
            _async_check(hass, coordinator, training),
            "habitron smart training",
        )

    @callback
    def _supervisor_event(event: dict[str, Any]) -> None:
        if event.get("event") == EVENT_ADDON and str(event.get("slug")).endswith(
            _SLUG_SUFFIX
        ):
            _check()

    entry.async_on_unload(
        async_dispatcher_connect(hass, EVENT_SUPERVISOR_EVENT, _supervisor_event)
    )
    entry.async_on_unload(
        async_track_time_interval(hass, _check, CHECK_INTERVAL, cancel_on_shutdown=True)
    )
    _check()


async def _async_check(
    hass: HomeAssistant, coordinator: HbtnCoordinator, training: SmartTraining
) -> None:
    """Compare the app with the installed modules and start or stop it."""
    state = hass.data[_DATA_APP_STATE]
    async with state.lock:
        if hass.is_stopping:
            return
        client = get_supervisor_client(hass)
        signed_on = training.info
        try:
            apps = await client.addons.list()
            app = next((app for app in apps if app.slug.endswith(_SLUG_SUFFIX)), None)
            if app is None:
                # Unless it signed on during the request.
                if signed_on is not None and training.info is signed_on:
                    await training.async_app_removed()
                return
            # The hub may be the app of another Home Assistant; it knows its slug late.
            if (hub_slug := coordinator.addon_slug) and all(
                other.slug != hub_slug for other in apps
            ):
                return
            # Read after the app: a shutdown is announced before apps are stopped.
            supervisor = (await client.info()).state
        except SupervisorError as err:
            _LOGGER.debug("Could not read the state of Smart Training: %s", err)
            return
        if supervisor is not SupervisorState.RUNNING:
            # Shutdown, backup or restore: a stop now is not the user's.
            state.running = False
            return
        await _async_track_user(state, training, app.state)
        await _async_apply(client, coordinator, state, training, app.slug)


async def _async_track_user(
    state: _AppState, training: SmartTraining, app_state: AddonState
) -> None:
    """Notice that the user stopped the app, or started it again."""
    if app_state in (AddonState.STARTED, AddonState.STARTUP):
        state.running = True
        state.failed = False
        await training.async_set_stopped_by_user(False)
        return
    if state.running:
        if app_state is AddonState.STOPPED:
            _LOGGER.debug("Smart Training was stopped by the user")
            await training.async_set_stopped_by_user(True)
        elif app_state is AddonState.ERROR:
            # Restarting is up to the user or the Supervisor's watchdog.
            state.failed = True
    state.running = False


async def _async_apply(
    client: SupervisorClient,
    coordinator: HbtnCoordinator,
    state: _AppState,
    training: SmartTraining,
    slug: str,
) -> None:
    """Start or stop the app, depending on the installed modules."""
    modules = coordinator.router.modules
    if not modules:
        return
    wanted = any(module.is_touch for module in modules)
    if wanted == state.running:
        return
    if wanted and (training.stopped_by_user or state.failed):
        return
    # Before the request, so that the own stop is not taken for the user's.
    state.running = False
    try:
        if wanted:
            await client.addons.start_addon(slug)
        else:
            await client.addons.stop_addon(slug)
    except SupervisorError as err:
        level = logging.DEBUG if state.failure_logged else logging.WARNING
        state.failure_logged = True
        _LOGGER.log(
            level,
            "Could not %s Smart Training: %s",
            "start" if wanted else "stop",
            err,
        )
        return
    state.failure_logged = False
    state.running = wanted
    _LOGGER.info("Smart Training %s", "started" if wanted else "stopped")
