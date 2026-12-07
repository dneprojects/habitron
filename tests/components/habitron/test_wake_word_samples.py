"""Tests for the wake word clips a panel sends to Home Assistant."""

import base64
from collections.abc import Awaitable, Callable
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from habitron_client import Router, Sensor, SetValue, SmartController
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.habitron.ws_provider import wake_word_samples
from custom_components.habitron.ws_provider.handlers import register_handlers
from homeassistant.core import HomeAssistant

RealSetup = Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]]
STREAM = "touch_4"
AUDIO = b"RIFF" + bytes(64)
META = {"id": "ww_1", "probability": 0.955, "outcome": {"text_recognized": None}}


def _router() -> Router:
    module = SmartController(
        uid="MOD-T",
        addr=4,
        typ=b"",
        name="Touch",
        mod_type="Smart Controller Touch",
    )
    module.sensors = [Sensor(name=f"S{i}", nmbr=i, type=2, value=0) for i in range(4)]
    module.setvalues = [SetValue(name=f"T{i}", nmbr=i, value=20.0) for i in range(2)]
    router = Router(uid="rt_1")
    router.modules = [module]
    return router


@pytest.fixture
async def folder(hass: HomeAssistant, real_setup: RealSetup, tmp_path: Path) -> Path:
    """Set up a hub with one panel; clips go below a temporary config folder."""
    hass.config.config_dir = str(tmp_path)
    await real_setup(_router())
    register_handlers(hass)
    return tmp_path / "habitron" / "wakeword" / STREAM


@pytest.fixture
async def panel(
    hass: HomeAssistant, folder: Path, hass_ws_client: WebSocketGenerator
) -> Any:
    """Connect the panel app."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "habitron/register_stream", "stream_name": STREAM, "version": "1.5.7"}
    )
    assert (await client.receive_json())["success"]
    return client


async def _send(client: Any, sample_id: str, **fields: Any) -> dict[str, Any]:
    await client.send_json_auto_id(
        {
            "type": "habitron/wake_word_sample",
            "sample_id": sample_id,
            "meta": META,
            "audio": base64.b64encode(AUDIO).decode(),
            **fields,
        }
    )
    return await client.receive_json()


async def test_clip_is_stored_unchanged(panel: Any, folder: Path) -> None:
    """The clip and its metadata land in the panel's folder as sent."""
    assert (await _send(panel, "ww_1"))["success"]

    assert (folder / "ww_1.wav").read_bytes() == AUDIO
    assert json.loads((folder / "ww_1.json").read_text(encoding="utf-8")) == META


async def test_same_id_overwrites(panel: Any, folder: Path) -> None:
    """A repeated clip replaces the first one."""
    await _send(panel, "ww_1")
    result = await _send(panel, "ww_1", meta={"id": "ww_1", "retry": True})

    assert result["success"]
    assert json.loads((folder / "ww_1.json").read_text(encoding="utf-8")) == {
        "id": "ww_1",
        "retry": True,
    }


async def test_oldest_clips_beyond_the_limit_are_dropped(
    panel: Any, folder: Path
) -> None:
    """Only the newest clips stay, each with its metadata."""
    with patch.object(wake_word_samples, "MAX_SAMPLES", 2):
        for sample_id in ("ww_1", "ww_2", "ww_3"):
            await _send(panel, sample_id)

    assert sorted(path.name for path in folder.iterdir()) == [
        "ww_2.json",
        "ww_2.wav",
        "ww_3.json",
        "ww_3.wav",
    ]


async def test_near_misses_keep_their_own_limit(panel: Any, folder: Path) -> None:
    """Near misses never push out a trigger, only older near misses."""
    near_miss = {"id": "ww", "kind": "near_miss"}
    with patch.object(wake_word_samples, "MAX_SAMPLES", 1):
        await _send(panel, "ww_1", meta={"id": "ww_1", "kind": "trigger"})
        await _send(panel, "ww_2", meta=near_miss)
        await _send(panel, "ww_3", meta=near_miss)

    assert sorted(path.name for path in folder.glob("*.wav")) == ["ww_1.wav"]
    assert sorted(path.name for path in (folder / "near_miss").iterdir()) == [
        "ww_3.json",
        "ww_3.wav",
    ]


@pytest.mark.parametrize(
    ("sample_id", "fields"),
    [("../ww_1", {}), ("ww 1", {}), ("", {}), ("ww_1", {"audio": "no base64!"})],
    ids=["path", "space", "empty", "audio"],
)
async def test_invalid_clip_is_refused(
    panel: Any, folder: Path, sample_id: str, fields: dict[str, Any]
) -> None:
    """A clip with an unsafe id or broken audio is refused and not stored."""
    result = await _send(panel, sample_id, **fields)

    assert result["error"]["code"] == "invalid_format"
    assert not folder.exists()


async def test_write_failure_is_reported(panel: Any, folder: Path) -> None:
    """A clip that cannot be written fails, so the app retries later."""
    folder.parent.mkdir(parents=True)
    folder.write_bytes(b"")

    assert (await _send(panel, "ww_1"))["error"]["code"] == "storage_failed"


async def test_unregistered_connection_is_refused(
    hass: HomeAssistant, folder: Path, hass_ws_client: WebSocketGenerator
) -> None:
    """Only a registered panel may send clips."""
    client = await hass_ws_client(hass)

    assert (await _send(client, "ww_1"))["error"]["code"] == "unregistered"
    assert not folder.exists()
