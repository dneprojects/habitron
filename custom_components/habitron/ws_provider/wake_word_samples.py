"""Wake word clips the panels send, kept for retraining the wake word models."""

import json
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import slugify

from ..const import DOMAIN

MAX_SAMPLES = 500
NEAR_MISS = "near_miss"
# Becomes the file name, so nothing but these characters.
SAMPLE_ID_PATTERN = r"^[A-Za-z0-9_]{1,100}$"


def sample_folder(hass: HomeAssistant, stream_name: str) -> Path:
    """Return the panel's clip folder, reachable through the config share."""
    return Path(hass.config.path(DOMAIN, "wakeword", slugify(stream_name)))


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
    # Ids sort by time, so the first names are the oldest clips.
    for old in sorted(folder.glob("*.wav"))[:-MAX_SAMPLES]:
        old.unlink(missing_ok=True)
        old.with_suffix(".json").unlink(missing_ok=True)
