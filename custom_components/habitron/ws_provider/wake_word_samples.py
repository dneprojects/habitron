"""Wake word clips the panels send, kept for retraining the wake word models."""

import asyncio
import json
import logging
from pathlib import Path
import shutil
from typing import Any, Final

from homeassistant.core import HomeAssistant
from homeassistant.util import slugify
from homeassistant.util.hass_dict import HassKey

from ..const import DOMAIN
from ..smart_training.const import SHARE
from ..smart_training.training import async_loaded_training

_LOGGER = logging.getLogger(__name__)

MAX_SAMPLES = 500
NEAR_MISS = "near_miss"
# Becomes the file name, so nothing but these characters.
SAMPLE_ID_PATTERN = r"^[A-Za-z0-9_]{1,100}$"


_DATA_MOVE_LOCK: Final[HassKey[asyncio.Lock]] = HassKey(f"{DOMAIN}_move_samples")


def _config_root(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(DOMAIN, "wakeword"))


def sample_folder(hass: HomeAssistant, stream_name: str) -> Path:
    """Return the panel's clip folder: of Smart Training, else below config."""
    training = async_loaded_training(hass)
    signed_on = training is not None and training.usable is not None
    root = SHARE / "clips" if signed_on else _config_root(hass)
    return root / slugify(stream_name)


def store_sample(
    folder: Path, sample_id: str, meta: dict[str, Any], audio: bytes
) -> None:
    """Write one clip with its metadata and drop the oldest beyond the limit."""
    # Near misses keep their own folder and limit, so they never push out triggers.
    if meta.get("kind") == NEAR_MISS:
        folder = folder / NEAR_MISS
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{sample_id}.wav").write_bytes(audio)
    (folder / f"{sample_id}.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8"
    )
    _drop_oldest(folder)


def _drop_oldest(folder: Path) -> None:
    """Keep the newest clips of a folder."""
    # Ids sort by time, so the first names are the oldest clips.
    for old in sorted(folder.glob("*.wav"))[:-MAX_SAMPLES]:
        old.unlink(missing_ok=True)
        old.with_suffix(".json").unlink(missing_ok=True)


async def async_move_samples(hass: HomeAssistant) -> None:
    """Hand the clips collected so far to Smart Training."""
    async with hass.data.setdefault(_DATA_MOVE_LOCK, asyncio.Lock()):
        try:
            count = await hass.async_add_executor_job(
                move_samples, _config_root(hass), SHARE / "clips"
            )
        except OSError as err:
            # Tried again with the next sign-on.
            _LOGGER.warning("Could not move the wake word clips: %s", err)
            return
    if count:
        _LOGGER.info("Moved %d wake word clips to Smart Training", count)


def move_samples(source: Path, target: Path) -> int:
    """Move all clips; an interrupted move goes on with the next call."""
    count = 0
    # The metadata complete a clip; without them it may still be being written.
    for meta in sorted(
        (*source.glob("*/*.json"), *source.glob(f"*/{NEAR_MISS}/*.json"))
    ):
        wav = meta.with_suffix(".wav")
        if not wav.is_file():
            continue
        folder = target / wav.parent.relative_to(source)
        folder.mkdir(parents=True, exist_ok=True)
        # Another file system, so copied; the originals go last.
        shutil.copyfile(wav, folder / wav.name)
        shutil.copyfile(meta, folder / meta.name)
        wav.unlink()
        meta.unlink()
        count += 1
    for folder in {path.parent for path in target.glob("**/*.wav")} if count else ():
        _drop_oldest(folder)
    return count
