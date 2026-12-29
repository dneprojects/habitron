"""Wake word nets the Smart Training app wants the panels to use."""

from dataclasses import dataclass
import hashlib
import json
import logging
import math
from pathlib import Path
import re
from typing import Any, Final

from homeassistant.core import HomeAssistant, callback

from ..ws_provider.provider import loaded_providers
from .const import NAME, SHARE
from .training import SmartTraining, async_loaded_training

_LOGGER = logging.getLogger(__name__)

_BASE: Final = "base"
_SHADOW: Final = "shadow"
_ACTIVE: Final = "active"
_CHECKSUM: Final = re.compile(r"[0-9a-f]{64}")
_MAX_BYTES: Final = 10_000_000
# When a panel goes back to its former net while a new one is on trial.
_TRIAL: Final = ("min_false", "false_factor", "min_calls")
# The app may replace the file while it is read.
_TRIES: Final = 3


@dataclass(frozen=True)
class Net:
    """A net file the panels may fetch."""

    version: str
    path: Path
    size: int
    sha256: str

    def read(self) -> bytes:
        """Return the content; ValueError if it is not what was announced."""
        try:
            if self.path.is_symlink() or self.path.stat().st_size != self.size:
                raise ValueError(f"wrong size of {self.path.name}")
            data = self.path.read_bytes()
        except OSError as err:
            raise ValueError(f"{self.path.name} not readable") from err
        if hashlib.sha256(data).hexdigest() != self.sha256:
            raise ValueError(f"wrong checksum of {self.path.name}")
        return data


@dataclass(frozen=True)
class Wish:
    """What the panels get to know, and the nets that go with it."""

    payload: dict[str, Any]
    nets: tuple[Net, ...] = ()


def base_wish(wake_word: str) -> Wish:
    """Return the wish for the net the panels ship with."""
    return Wish({"wake_word": wake_word, "stage": _BASE})


def _is_number(value: object) -> bool:
    """Return whether a JSON value is a finite number."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _trial(entry: object) -> dict[str, Any] | None:
    """Return the limits of a trial; None if there is none or it is unusable."""
    if entry is None:
        return None
    if isinstance(entry, dict) and all(
        _is_number(entry.get(name)) and entry[name] > 0 for name in _TRIAL
    ):
        return {name: entry[name] for name in _TRIAL}
    # The net is still good to run along without deciding.
    _LOGGER.debug("Trial of a net ignored: %s", entry)
    return None


def _net(folder: Path, entry: object) -> tuple[dict[str, Any], Net]:
    """Check one net: names, values and file."""
    if not isinstance(entry, dict):
        raise ValueError("net expected")  # noqa: TRY004
    for name in ("version", "base_id", "file"):
        if not isinstance(entry.get(name), str) or not NAME.match(entry[name]):
            raise ValueError(f"invalid {name}")
    for name in ("threshold", "mel_step", "confirm_offset_ms"):
        if not _is_number(entry.get(name)):
            raise ValueError(f"invalid {name}")
    size, checksum = entry.get("bytes"), entry.get("sha256")
    if type(size) is not int or not 0 < size <= _MAX_BYTES:
        raise ValueError("invalid bytes")
    if not isinstance(checksum, str) or not _CHECKSUM.fullmatch(checksum):
        raise ValueError("invalid sha256")
    net = Net(entry["version"], folder / entry["file"], size, checksum)
    net.read()
    return {
        name: entry[name]
        for name in (
            "version",
            "base_id",
            "bytes",
            "sha256",
            "threshold",
            "mel_step",
            "confirm_offset_ms",
        )
    }, net


def _parse(folder: Path, wake_word: str, raw: bytes) -> Wish:
    """Check desired.json; ValueError if the panels must not follow it."""
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("format") != 1:
        raise ValueError("unknown format")
    if data.get("wake_word") != wake_word:
        raise ValueError("wrong wake word")
    stage = data.get("stage")
    if stage == _BASE:
        return base_wish(wake_word)
    if stage not in (_SHADOW, _ACTIVE):
        raise ValueError("unknown stage")
    values, net = _net(folder, data)
    payload = {
        "wake_word": wake_word,
        "stage": stage,
        **values,
        "active": None,
        "trial": _trial(data.get("trial")) if stage == _SHADOW else None,
    }
    if stage == _ACTIVE or data.get("active") is None:
        return Wish(payload, (net,))
    payload["active"], active = _net(folder, data["active"])
    return Wish(payload, (net, active))


def read_wish(share: Path, wake_word: str) -> Wish | None:
    """Return what holds for a wake word; None if that is unclear.

    ValueError if the file is there but unusable.
    """
    folder = share / "models" / wake_word
    seen: bytes | None = None
    for _ in range(_TRIES):
        try:
            raw = (folder / "desired.json").read_bytes()
        except FileNotFoundError:
            return base_wish(wake_word) if share.parent.is_dir() else None
        except OSError:
            return None
        try:
            return _parse(folder, wake_word, raw)
        except ValueError:
            if raw == seen:
                raise
            # The app removes old nets right after a new wish.
            seen = raw
    return None


async def async_read_net(
    hass: HomeAssistant, wake_word: str, version: str
) -> bytes | None:
    """Return a net the panels are to use, None for any other."""
    training = async_loaded_training(hass)
    if training is None or training.usable is None:
        return None

    def _read() -> bytes | None:
        try:
            if (wish := read_wish(SHARE, wake_word)) is not None:
                for net in wish.nets:
                    if net.version == version:
                        return net.read()
        except ValueError as err:
            _LOGGER.debug("Net %s not handed out: %s", version, err)
        return None

    return await hass.async_add_executor_job(_read)


class NetDistribution:
    """Tells each panel which net its active wake word is to use."""

    def __init__(self, hass: HomeAssistant, training: SmartTraining) -> None:
        """Initialize; no panel told yet."""
        self._hass = hass
        self._training = training
        self._told: dict[str, tuple[object, dict[str, Any]]] = {}
        # Reported once, not on every look.
        self._unusable: dict[str, str] = {}

    @callback
    def async_forget_told(self, stream_name: str) -> None:
        """Tell a panel again: it registered."""
        self._told.pop(stream_name, None)

    async def async_update(self) -> None:
        """Read the wishes and tell the panels what is new to them."""
        wishes = {
            wake_word: await self._async_wish(wake_word)
            for wake_word in {
                wake_word
                for provider in loaded_providers(self._hass)
                for wake_word in provider.net_panels().values()
            }
        }
        for provider in loaded_providers(self._hass):
            for stream_name, wake_word in provider.net_panels().items():
                # A wake word chosen meanwhile has its own update.
                if (wish := wishes.get(wake_word)) is None:
                    continue
                connection = provider.active_ws_connections[stream_name]
                told = (connection, wish.payload)
                if self._told.get(stream_name) == told:
                    continue
                self._told[stream_name] = told
                connection.send_message(
                    {"type": "habitron/wake_word_model", "payload": wish.payload}
                )

    async def _async_wish(self, wake_word: str) -> Wish | None:
        """Return the wish for a wake word, None to leave the panels alone."""
        if self._training.removed or not NAME.match(wake_word):
            return base_wish(wake_word)
        if self._training.info is not None and self._training.usable is None:
            return None
        try:
            wish = await self._hass.async_add_executor_job(read_wish, SHARE, wake_word)
        except ValueError as err:
            if self._unusable.get(wake_word) != str(err):
                self._unusable[wake_word] = str(err)
                _LOGGER.warning(
                    "Net of Smart Training for %s not used: %s", wake_word, err
                )
            return base_wish(wake_word)
        self._unusable.pop(wake_word, None)
        return wish
