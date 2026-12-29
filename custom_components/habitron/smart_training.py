"""Run the Smart Training app only while a Smart Controller Touch is installed."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import Any, Final

from aiohasupervisor import SupervisorClient, SupervisorError
from aiohasupervisor.models import AddonState, InstalledAddon, SupervisorState

from homeassistant.components.hassio import get_supervisor_client
from homeassistant.components.hassio.const import EVENT_ADDON, EVENT_SUPERVISOR_EVENT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.hassio import is_hassio
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .coordinator import HabitronConfigEntry, HbtnCoordinator

_LOGGER = logging.getLogger(__name__)

# The Supervisor prefixes the slug with the app repository.
_SLUG_SUFFIX: Final = "smart_training"
# Finds a newly installed app and retries after a Supervisor error.
CHECK_INTERVAL: Final = timedelta(minutes=5)

_STORAGE_VERSION: Final = 1
_KEY_STOPPED_BY_USER: Final = "stopped_by_user"


@dataclass
class _AppState:
    """What is known about the app; outlives a reload of the entry."""

    store: Store[dict[str, bool]]
    # None until read from the store.
    stopped_by_user: bool | None = None
    # Last seen running, and not stopped by this integration since.
    running: bool = False
    # Ended with an error while watched: a crash, or a stop that took too long.
    failed: bool = False
    # A failed start or stop is reported once, not on every check.
    failure_logged: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def async_load(self) -> None:
        """Read the user's stop from the store."""
        if self.stopped_by_user is None:
            stored = await self.store.async_load() or {}
            self.stopped_by_user = stored.get(_KEY_STOPPED_BY_USER, False)

    async def async_set_stopped_by_user(self, stopped: bool) -> None:
        """Remember the user's stop over a restart."""
        if stopped != self.stopped_by_user:
            self.stopped_by_user = stopped
            await self.store.async_save({_KEY_STOPPED_BY_USER: stopped})


_DATA_APP_STATE: HassKey[_AppState] = HassKey(f"{DOMAIN}_smart_training")


@callback
def async_setup_smart_training(
    hass: HomeAssistant, entry: HabitronConfigEntry, coordinator: HbtnCoordinator
) -> None:
    """Keep the app running or stopped as the installed modules require."""
    if not coordinator.is_addon or not is_hassio(hass):
        return
    if _DATA_APP_STATE not in hass.data:
        hass.data[_DATA_APP_STATE] = _AppState(
            Store(hass, _STORAGE_VERSION, f"{DOMAIN}.smart_training")
        )

    @callback
    def _check(_now: datetime | None = None) -> None:
        entry.async_create_background_task(
            hass, _async_check(hass, coordinator), "habitron smart training"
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


async def _async_check(hass: HomeAssistant, coordinator: HbtnCoordinator) -> None:
    """Compare the app with the installed modules and start or stop it."""
    state = hass.data[_DATA_APP_STATE]
    async with state.lock:
        if hass.is_stopping:
            return
        client = get_supervisor_client(hass)
        try:
            app = await _async_find_app(client, coordinator)
            if app is None:
                return
            # Read after the app: a shutdown is announced before apps are stopped.
            supervisor = (await client.info()).state
        except SupervisorError as err:
            _LOGGER.debug("Could not read the state of Smart Training: %s", err)
            return
        await state.async_load()
        if supervisor is not SupervisorState.RUNNING:
            # Shutdown, backup or restore: a stop now is not the user's.
            state.running = False
            return
        await _async_track_user(state, app.state)
        await _async_apply(client, coordinator, state, app.slug)


async def _async_find_app(
    client: SupervisorClient, coordinator: HbtnCoordinator
) -> InstalledAddon | None:
    """Return the installed app, if the hub is an app of this machine too."""
    apps = await client.addons.list()
    # The hub may be the app of another Home Assistant; it knows its slug late.
    if (hub_slug := coordinator.addon_slug) and all(
        app.slug != hub_slug for app in apps
    ):
        return None
    return next((app for app in apps if app.slug.endswith(_SLUG_SUFFIX)), None)


async def _async_track_user(state: _AppState, app_state: AddonState) -> None:
    """Notice that the user stopped the app, or started it again."""
    if app_state in (AddonState.STARTED, AddonState.STARTUP):
        state.running = True
        state.failed = False
        await state.async_set_stopped_by_user(False)
        return
    if state.running:
        if app_state is AddonState.STOPPED:
            _LOGGER.debug("Smart Training was stopped by the user")
            await state.async_set_stopped_by_user(True)
        elif app_state is AddonState.ERROR:
            # Restarting is up to the user or the Supervisor's watchdog.
            state.failed = True
    state.running = False


async def _async_apply(
    client: SupervisorClient,
    coordinator: HbtnCoordinator,
    state: _AppState,
    slug: str,
) -> None:
    """Start or stop the app, depending on the installed modules."""
    modules = coordinator.router.modules
    if not modules:
        return
    wanted = any(module.is_touch for module in modules)
    if wanted == state.running:
        return
    if wanted and (state.stopped_by_user or state.failed):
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
