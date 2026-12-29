"""Reports to the Smart Training app: pauses, panels and their nets."""

import asyncio
from collections.abc import Iterable
import contextlib
from typing import Any, Final

from homeassistant.core import callback

from .const import NAME, REPORT_STATS
from .training import SmartTraining

# Renewed after this part of its time.
_RENEW: Final = 0.75


class Hold:
    """Keeps the training paused for as long as anyone needs it.

    Nobody waits for the app: one task sends pause and resume in order.
    """

    def __init__(self, training: SmartTraining, reason: str, ttl_s: int) -> None:
        """Initialize without a pause."""
        self._training = training
        self._reason = reason
        self._ttl_s = ttl_s
        self._holders = 0
        self._changed = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @callback
    def async_start(self) -> None:
        """Pause; every start needs its end."""
        self._holders += 1
        self._changed.set()
        if self._task is None:
            self._task = self._training.hass.async_create_background_task(
                self._async_keep(), f"habitron smart training {self._reason}"
            )

    @callback
    def async_end(self) -> None:
        """End one start; the last one lets the training go on."""
        self._holders = max(0, self._holders - 1)
        self._changed.set()

    @callback
    def async_end_all(self) -> None:
        """End the pause, whoever holds it."""
        self._holders = 0
        self._changed.set()

    @callback
    def async_renew(self) -> None:
        """Pause again: the app was restarted."""
        self._changed.set()

    async def _async_keep(self) -> None:
        """Pause, renew in time and resume."""
        try:
            while True:
                self._changed.clear()
                if not self._holders:
                    await self._async_call("resume")
                    if not self._holders:
                        return
                    continue
                await self._async_call("pause", ttl_s=self._ttl_s)
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(self._ttl_s * _RENEW):
                        await self._changed.wait()
        finally:
            self._task = None

    async def _async_call(self, action: str, **fields: int) -> None:
        await self._training.async_call(
            "POST", f"/v1/{action}", {"reason": self._reason, **fields}
        )


class DeviceReport:
    """Tells the app the active wake word of all panels."""

    def __init__(self, training: SmartTraining) -> None:
        """Initialize; nothing told yet."""
        self._training = training
        self._told: list[dict[str, str]] | None = None
        self._lock = asyncio.Lock()

    @callback
    def async_forget_told(self) -> None:
        """Tell everything again: the app was restarted."""
        self._told = None

    async def async_update(
        self,
        stream_name: str,
        wake_word: str | None,
        base_id: str | None,
        module: str | None,
    ) -> None:
        """Note what a panel reported; without both names there is nothing to train."""
        device: dict[str, str] | None = None
        if wake_word and base_id and NAME.match(wake_word) and NAME.match(base_id):
            device = {"wake_word": wake_word, "base_id": base_id}
            if module is not None:
                device["module"] = module
        known = self._training.devices
        if stream_name in known and known[stream_name] == device:
            return
        known[stream_name] = device
        await self._training.async_save()

    async def async_drop_missing(self, streams: Iterable[str]) -> None:
        """Forget panels that no longer belong to the installation."""
        known = self._training.devices
        if missing := known.keys() - set(streams):
            for stream_name in missing:
                del known[stream_name]
            await self._training.async_save()

    async def async_send(self) -> None:
        """Send the list, unless the app has it already."""
        async with self._lock:
            if not (known := self._training.devices):
                return
            devices = [
                {"device": stream_name, **device}
                for stream_name, device in sorted(known.items())
                if device and NAME.match(stream_name)
            ]
            if devices == self._told:
                return
            status = await self._training.async_call(
                "PUT", "/v1/devices", {"devices": devices}
            )
            if status == 200:
                self._told = devices


class NetReports:
    """Passes on what the panels do with their nets; the newest per net counts."""

    def __init__(self, training: SmartTraining) -> None:
        """Initialize without reports."""
        self._training = training
        self._waiting: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    @callback
    def async_add(
        self,
        wake_word: str,
        version: str,
        stream_name: str,
        state: str,
        stats: dict[str, Any],
    ) -> None:
        """Note a report for sending."""
        self._waiting[wake_word, version, stream_name] = {
            "device": stream_name,
            "state": state,
            "stats": {
                name: stats[name]
                for name in REPORT_STATS
                if type(stats.get(name)) in (int, float)
            },
        }

    async def async_send(self) -> None:
        """Send all reports; those the app did not take wait for the next time."""
        async with self._lock:
            for key, body in list(self._waiting.items()):
                wake_word, version, _stream_name = key
                status = await self._training.async_call(
                    "POST", f"/v1/models/{wake_word}/{version}/report", body
                )
                if status is None or status == 401 or status >= 500:
                    return
                # Refused for good, e.g. a net the app no longer knows.
                if self._waiting.get(key) is body:
                    del self._waiting[key]
