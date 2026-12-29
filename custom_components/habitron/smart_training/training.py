"""Sign-on data of the Smart Training app, their store and calls to the app."""

from dataclasses import asdict, dataclass, field
from ipaddress import ip_address
import logging
import re
from typing import Any, Final

import aiohttp
from yarl import URL

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.singleton import singleton
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from ..const import DOMAIN
from .const import API_VERSION, SIGNAL_SIGN_ON

_LOGGER = logging.getLogger(__name__)

ISSUE_VERSION: Final = "smart_training_version"

_TIMEOUT: Final = aiohttp.ClientTimeout(total=10, connect=5)
_STORAGE_VERSION: Final = 1

# The same limits as in the hub.
_HOST: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
_KEY: Final = re.compile(r"[\x21-\x7e]{16,256}")
_VERSION: Final = re.compile(r"[\x20-\x7e]{0,32}")


@dataclass(frozen=True)
class TrainingInfo:
    """Where the app listens, and the key it wants."""

    host: str
    ip: str
    port: int
    version: str
    api_version: int
    # Last: a hub that does not know the command logs only its beginning.
    key: str = field(repr=False)


def _text(raw: dict[str, Any], name: str, form: re.Pattern[str]) -> str:
    value = raw.get(name, "")
    if not isinstance(value, str) or (value and not form.fullmatch(value)):
        raise ValueError(f"invalid {name}")
    return value


def _number(raw: dict[str, Any], name: str, high: int) -> int:
    value = raw.get(name)
    if type(value) is not int or not 1 <= value <= high:
        raise ValueError(f"invalid {name}")
    return value


def _private_ip(raw: dict[str, Any]) -> str:
    """Only an address of a private network gets the key."""
    value = raw.get("ip", "")
    if value == "":
        return ""
    if isinstance(value, str) and ip_address(value).is_private:
        return value
    raise ValueError("invalid ip")


def parse_info(raw: object) -> TrainingInfo:
    """Check sign-on data; ValueError names the field, never the key."""
    if not isinstance(raw, dict):
        raise ValueError("no object")  # noqa: TRY004
    info = TrainingInfo(
        host=_text(raw, "host", _HOST),
        ip=_private_ip(raw),
        port=_number(raw, "port", 65535),
        version=_text(raw, "version", _VERSION),
        api_version=_number(raw, "api_version", 10**6),
        key=_text(raw, "key", _KEY),
    )
    if not info.key:
        raise ValueError("no key")
    if not info.host and not info.ip:
        raise ValueError("no address")
    return info


class SmartTraining:
    """What is known about the app; outlives a reload of the entry."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize without data."""
        self.hass = hass
        # Kept beside the entry: a new address must not reload it.
        self._store: Store[dict[str, Any]] = Store(
            hass, _STORAGE_VERSION, f"{DOMAIN}.smart_training", private=True
        )
        self._session = async_get_clientsession(hass)
        self.info: TrainingInfo | None = None
        # Was signed on once and is uninstalled now.
        self.removed = False
        self.stopped_by_user = False
        # Active wake word and net by panel; None: none to train.
        self.devices: dict[str, dict[str, str] | None] = {}

    async def async_load(self) -> None:
        """Read the store."""
        stored = await self._store.async_load() or {}
        self.stopped_by_user = stored.get("stopped_by_user", False)
        self.devices = stored.get("devices", {})
        if (info := stored.get("info")) is None:
            return
        self.removed = not info
        if info:
            try:
                self.info = parse_info(info)
            except ValueError as err:
                _LOGGER.warning("Stored data of Smart Training ignored: %s", err)
        self._async_update_issue()

    async def async_save(self) -> None:
        """Write the store."""
        data: dict[str, Any] = {"stopped_by_user": self.stopped_by_user}
        if self.devices:
            data["devices"] = self.devices
        if (info := self.hub_info) is not None:
            data["info"] = info
        await self._store.async_save(data)

    @property
    def hub_info(self) -> dict[str, Any] | None:
        """Data for the hub: empty if the app is gone, None if it never came."""
        if self.info is not None:
            return asdict(self.info)
        return {} if self.removed else None

    @property
    def usable(self) -> TrainingInfo | None:
        """The data, if the app is signed on and speaks this interface."""
        if self.info is not None and self.info.api_version == API_VERSION:
            return self.info
        return None

    async def async_sign_on(self, raw: object) -> None:
        """Take over the data of a sign-on; ValueError if they are unusable."""
        info = parse_info(raw)
        changed = info != self.info
        self.info = info
        self.removed = False
        if changed:
            await self.async_save()
        self._async_update_issue()
        async_dispatcher_send(self.hass, SIGNAL_SIGN_ON)

    async def async_app_removed(self) -> None:
        """Forget address and key of an uninstalled app."""
        self.info = None
        self.removed = True
        # Installed again, it starts afresh.
        self.stopped_by_user = False
        await self.async_save()
        self._async_update_issue()
        async_dispatcher_send(self.hass, SIGNAL_SIGN_ON)

    async def async_set_stopped_by_user(self, stopped: bool) -> None:
        """Remember the user's stop over a restart."""
        if stopped != self.stopped_by_user:
            self.stopped_by_user = stopped
            await self.async_save()

    @callback
    def _async_update_issue(self) -> None:
        """Ask for an update if app and integration do not fit together."""
        if self.info is None or self.usable:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_VERSION)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_VERSION,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_VERSION,
            translation_placeholders={"version": self.info.version},
        )

    async def async_call(
        self, method: str, path: str, body: dict[str, Any]
    ) -> int | None:
        """Call the app; None if it is not signed on or does not answer.

        It may be stopped at any time, so a failure is nothing to warn about.
        """
        if (info := self.usable) is None:
            return None
        url = URL.build(
            scheme="http", host=info.ip or info.host, port=info.port, path=path
        )
        try:
            async with self._session.request(
                method,
                url,
                json=body,
                headers={
                    "Authorization": f"Bearer {info.key}",
                    "X-Habitron-Client": "integration",
                },
                timeout=_TIMEOUT,
                # The key is for this address only.
                allow_redirects=False,
            ) as response:
                if response.status >= 400:
                    _LOGGER.debug(
                        "Smart Training refused %s: %s %.200s",
                        path,
                        response.status,
                        await response.text(errors="replace"),
                    )
                return response.status
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("No answer to %s: %s", path, type(err).__name__)
            return None


_DATA_TRAINING: HassKey[SmartTraining] = HassKey(f"{DOMAIN}_smart_training")


@singleton(_DATA_TRAINING, async_=True)
async def async_get_training(hass: HomeAssistant) -> SmartTraining:
    """Return what is known about the app, read from the store once."""
    training = SmartTraining(hass)
    await training.async_load()
    return training


@callback
def async_loaded_training(hass: HomeAssistant) -> SmartTraining | None:
    """Return what is known about the app, if it has been read already."""
    training = hass.data.get(_DATA_TRAINING)
    # A future while it is being read.
    return training if isinstance(training, SmartTraining) else None
