"""Keeps the Smart Training app and the panels informed about each other."""

import asyncio
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util.hass_dict import HassKey

from ..const import CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_SEA
from ..ws_provider.provider import loaded_providers
from ..ws_provider.wake_word_samples import async_move_samples
from .const import (
    SIGNAL_NET_REPORT,
    SIGNAL_PANEL_REPORT,
    SIGNAL_SIGN_ON,
    SIGNAL_VOICE_RUN,
)
from .nets import NetDistribution
from .reports import DeviceReport, Hold, NetReports
from .training import SmartTraining

if TYPE_CHECKING:
    from homeassistant.components.backup.manager import ManagerStateEvent

NETS_INTERVAL: Final = timedelta(minutes=1)
# Repeats reports the app did not take.
REPORT_INTERVAL: Final = timedelta(minutes=5)
VOICE_TTL_S: Final = 60
BACKUP_TTL_S: Final = 600


class TrainingService:
    """Serves the panels of all hubs, so it runs once per Home Assistant."""

    def __init__(self, hass: HomeAssistant, training: SmartTraining) -> None:
        """Initialize; started with the first hub."""
        self._hass = hass
        self._training = training
        self._voice = Hold(training, "voice", VOICE_TTL_S)
        self._backup = Hold(training, "backup", BACKUP_TTL_S)
        self._devices = DeviceReport(training)
        self._net_reports = NetReports(training)
        self._nets = NetDistribution(hass, training)
        self._nets_lock = asyncio.Lock()
        self._backing_up = False
        self._hubs = 0
        self._unsubscribe: list[CALLBACK_TYPE] = []

    @callback
    def async_attach(self) -> CALLBACK_TYPE:
        """Serve one more hub; return the function that ends it."""
        self._hubs += 1
        if self._hubs == 1:
            self._async_start()

        @callback
        def _detach() -> None:
            self._hubs -= 1
            if not self._hubs:
                self._async_stop()

        return _detach

    @callback
    def _async_start(self) -> None:
        hass = self._hass
        self._unsubscribe = [
            async_dispatcher_connect(hass, SIGNAL_SIGN_ON, self._async_signed_on),
            async_dispatcher_connect(hass, SIGNAL_PANEL_REPORT, self._async_panel),
            async_dispatcher_connect(hass, SIGNAL_VOICE_RUN, self._async_voice_run),
            async_dispatcher_connect(hass, SIGNAL_NET_REPORT, self._async_net_report),
            async_track_time_interval(
                hass, self._async_nets, NETS_INTERVAL, cancel_on_shutdown=True
            ),
            async_track_time_interval(
                hass, self._async_reports, REPORT_INTERVAL, cancel_on_shutdown=True
            ),
        ]
        self._async_watch_backups()
        self._async_signed_on()

    @callback
    def _async_stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        self._voice.async_end_all()
        self._backup.async_end_all()
        self._backing_up = False

    @callback
    def _async_watch_backups(self) -> None:
        """Report backups of Home Assistant, a running one too."""
        if "backup" not in self._hass.config.components:
            return
        # Loaded already, and not present in every installation.
        from homeassistant.components.backup import async_get_manager  # noqa: PLC0415

        manager = async_get_manager(self._hass)
        self._unsubscribe.append(manager.async_subscribe_events(self._async_backup))
        self._async_backup(manager.last_event)

    @callback
    def _async_backup(self, event: ManagerStateEvent) -> None:
        backing_up = event.manager_state == "create_backup"
        if backing_up == self._backing_up:
            return
        self._backing_up = backing_up
        if backing_up:
            self._backup.async_start()
        else:
            self._backup.async_end()

    @callback
    def _async_voice_run(self, started: bool) -> None:
        if started:
            self._voice.async_start()
        else:
            self._voice.async_end()

    @callback
    def _async_signed_on(self) -> None:
        """Tell a (re)started app everything, or the panels that it is gone."""
        self._devices.async_forget_told()
        self._voice.async_renew()
        self._backup.async_renew()
        self._async_reports()
        self._async_nets()
        if self._training.usable is not None:
            self._async_run(async_move_samples(self._hass), "clips")

    @callback
    def _async_panel(self, stream_name: str, registered: bool) -> None:
        """A panel registered or reported its wake words."""
        if registered:
            self._nets.async_forget_told(stream_name)
        self._async_nets()
        self._async_run(self._async_update_device(stream_name), "devices")

    async def _async_update_device(self, stream_name: str) -> None:
        for provider in loaded_providers(self._hass):
            if (module := provider.module_by_stream(stream_name)) is None:
                continue
            wake_word = provider.active_wake_word(stream_name)
            nets = provider.wake_word_nets.get(stream_name)
            # A panel still loading its net names none yet. Taking it off the list
            # meanwhile would cancel a running training.
            if not (nets and nets.custom and nets.base_id is None and wake_word):
                await self._devices.async_update(
                    stream_name,
                    wake_word,
                    nets.base_id if nets else None,
                    # The hub app looks the address up among its own modules.
                    str(module.addr) if provider.is_addon else None,
                )
            break
        await self._async_send_devices()

    async def _async_send_devices(self) -> None:
        # Panels of a hub that is not loaded are missing only for now.
        if all(
            entry.state is ConfigEntryState.LOADED
            for entry in self._hass.config_entries.async_entries(
                DOMAIN, include_ignore=False, include_disabled=False
            )
            if entry.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_SEA
        ):
            await self._devices.async_drop_missing(
                stream_name
                for provider in loaded_providers(self._hass)
                for stream_name in provider.panel_streams()
            )
        await self._devices.async_send()

    @callback
    def _async_net_report(
        self,
        wake_word: str,
        version: str,
        stream_name: str,
        state: str,
        stats: dict[str, Any],
    ) -> None:
        self._net_reports.async_add(wake_word, version, stream_name, state, stats)
        self._async_run(self._net_reports.async_send(), "net report")

    @callback
    def _async_reports(self, _now: datetime | None = None) -> None:
        self._async_run(self._async_send_devices(), "devices")
        self._async_run(self._net_reports.async_send(), "net report")

    @callback
    def _async_nets(self, _now: datetime | None = None) -> None:
        async def _update() -> None:
            async with self._nets_lock:
                await self._nets.async_update()

        self._async_run(_update(), "nets")

    @callback
    def _async_run(self, coro: Coroutine[Any, Any, None], name: str) -> None:
        self._hass.async_create_background_task(coro, f"habitron smart training {name}")


_DATA_SERVICE: HassKey[TrainingService] = HassKey(f"{DOMAIN}_smart_training_service")


@callback
def async_attach_service(
    hass: HomeAssistant, training: SmartTraining
) -> Callable[[], None]:
    """Serve one more hub; return the function that ends it."""
    if _DATA_SERVICE not in hass.data:
        hass.data[_DATA_SERVICE] = TrainingService(hass, training)
    return hass.data[_DATA_SERVICE].async_attach()
