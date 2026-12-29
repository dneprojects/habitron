"""Tests for the connection between the Smart Training app, hub and panels."""

import asyncio
import base64
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass, field
import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from habitron_client import HabitronBusError, HabitronConnectionError, Router
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from pytest_homeassistant.typing import WebSocketGenerator
from yarl import URL

from custom_components.habitron.const import DOMAIN, KEY_PAIRING
from custom_components.habitron.diagnostics import async_get_config_entry_diagnostics
from custom_components.habitron.smart_training import nets, service
from custom_components.habitron.smart_training.service import (
    NETS_INTERVAL,
    REPORT_INTERVAL,
)
from custom_components.habitron.smart_training.training import ISSUE_VERSION, parse_info
from custom_components.habitron.ws_provider import wake_word_samples
from custom_components.habitron.ws_provider.handlers import register_handlers
from custom_components.habitron.ws_provider.provider import loaded_providers
from custom_components.habitron.ws_provider.voice_pipeline import run_voice_pipeline
from homeassistant.components.backup import CreateBackupEvent, IdleEvent
from homeassistant.components.backup.const import DATA_MANAGER
from homeassistant.components.backup.manager import CreateBackupState
from homeassistant.config_entries import SOURCE_HASSIO
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .actuator_models import TOUCH_ADDR, TOUCH_STREAM, router_with, touch_controller

KEY = "c" * 64
APP = "aed76be6_smart_training"
STORE_KEY = f"{DOMAIN}.smart_training"
WAKE_WORD = "hallo_habitron"
SIGN_ON = {
    "host": "aed76be6-smart-training",
    "ip": "172.30.33.5",
    "port": 8098,
    "key": KEY,
    "version": "0.1.0",
    "api_version": 1,
}
ANY_CALL = re.compile(r"^http://172\.30\.33\.\d:8098/v1/")
NEW_NET = "p19b-h20270104031500"
OLD_NET = "p19b-h20261220031500"
BASE = {"wake_word": WAKE_WORD, "stage": "base"}
PANEL = {
    "wake_words": [{"id": WAKE_WORD, "name": "Hallo Habitron"}],
    "active_wake_words": [WAKE_WORD],
    "wake_word_base_id": "p19b",
    "wake_word_custom_models": 1,
}
OLD_PANEL = {key: PANEL[key] for key in ("wake_words", "active_wake_words")}
DEVICES = {
    "devices": [
        {
            "device": TOUCH_STREAM,
            "wake_word": WAKE_WORD,
            "base_id": "p19b",
            "module": str(TOUCH_ADDR),
        }
    ]
}

type RealSetup = Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]]
type SignOn = Callable[..., Awaitable[None]]
type Tick = Callable[[Any], Awaitable[None]]


@dataclass
class TrainingApp:
    """The HTTP interface of Smart Training."""

    status: int = 200
    error: Exception | None = None
    calls: list[tuple[str, Any]] = field(default_factory=list)

    async def answer(
        self, method: str, url: URL, data: Any
    ) -> AiohttpClientMockResponse:
        """Note the call and answer as set."""
        self.calls.append((f"{method} {url.path}", data))
        return AiohttpClientMockResponse(
            method, url, status=self.status, json={}, exc=self.error
        )

    def of(self, call: str) -> list[Any]:
        """Return the bodies of one kind of call."""
        return [body for name, body in self.calls if name == call]


@pytest.fixture
def app(aioclient_mock: AiohttpClientMocker) -> TrainingApp:
    """Answer the calls to Smart Training."""
    training_app = TrainingApp()
    for method in ("put", "post"):
        aioclient_mock.request(method, ANY_CALL, side_effect=training_app.answer)
    return training_app


@pytest.fixture
def share(tmp_path: Path, hass: HomeAssistant) -> Generator[Path]:
    """Use temporary share and config folders."""
    hass.config.config_dir = str(tmp_path / "config")
    (tmp_path / "config").mkdir()
    folder = tmp_path / "share" / "habitron_training"
    folder.parent.mkdir()
    with (
        patch.object(nets, "SHARE", folder),
        patch.object(wake_word_samples, "SHARE", folder),
    ):
        yield folder


@pytest.fixture
def supervisor(hass: HomeAssistant) -> Generator[MagicMock]:
    """Run Home Assistant with a Supervisor and the installed app."""
    hass.config.components.add("hassio")
    client = MagicMock()
    client.addons.list = AsyncMock(
        return_value=[MagicMock(slug=APP), MagicMock(slug="habitron_smarthub")]
    )
    client.info = AsyncMock()
    with patch(
        "custom_components.habitron.smart_training.app.get_supervisor_client",
        return_value=client,
    ):
        yield client


async def _settle(hass: HomeAssistant) -> None:
    """Wait for everything but the pauses, which last as long as their reason."""
    await hass.async_block_till_done()
    while running := [
        task
        for task in hass._background_tasks
        if isinstance(task, asyncio.Task)
        and task.get_name().startswith("habitron smart training")
        and not task.get_name().endswith((" voice", " backup"))
    ]:
        await asyncio.wait(running)
    await hass.async_block_till_done()


@pytest.fixture
def tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> Tick:
    """Return a function that lets time pass."""

    async def _tick(delta: Any) -> None:
        freezer.tick(delta)
        async_fire_time_changed(hass)
        await _settle(hass)

    return _tick


@pytest.fixture
def sign_on(hass: HomeAssistant) -> SignOn:
    """Return a function that signs the app on through the Supervisor."""

    async def _sign_on(**changes: Any) -> None:
        await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_HASSIO},
            data=HassioServiceInfo(
                config={"smart_training": {**SIGN_ON, **changes}},
                name="Smart Training",
                slug=APP,
                uuid="2",
            ),
        )
        await _settle(hass)

    return _sign_on


@pytest.fixture
def setup_hub(
    hass: HomeAssistant, real_setup: RealSetup, share: Path, supervisor: MagicMock
) -> RealSetup:
    """Set up a paired hub app with one panel."""

    def _pair(entry: MockConfigEntry) -> None:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, KEY_PAIRING: "ab" * 32}
        )

    async def _setup(
        router: Router | None = None, **kwargs: Any
    ) -> tuple[MockConfigEntry, AsyncMock]:
        result = await real_setup(
            router or router_with(touch_controller()),
            **{"is_addon": True, "prepare": _pair, **kwargs},
        )
        register_handlers(hass)
        await _settle(hass)
        return result

    return _setup


class Panel:
    """A connected panel app."""

    def __init__(self, hass: HomeAssistant, client: Any) -> None:
        """Wrap the WebSocket connection."""
        self._hass = hass
        self._client = client
        self.nets: list[dict[str, Any]] = []

    async def call(self, command: str, **fields: Any) -> dict[str, Any]:
        """Send a command, return its result and note the nets told meanwhile."""
        await self._client.send_json_auto_id({"type": f"habitron/{command}", **fields})
        return await self._receive(lambda msg: msg["type"] == "result")

    async def told(self) -> list[dict[str, Any]]:
        """Return the nets told since the last call."""
        await _settle(self._hass)
        await self._client.send_json_auto_id({"type": "ping"})
        await self._receive(lambda msg: msg["type"] == "pong")
        nets_told, self.nets = self.nets, []
        return nets_told

    async def _receive(self, wanted: Callable[[Any], bool]) -> dict[str, Any]:
        while not wanted(msg := await self._client.receive_json()):
            assert msg["type"] == "habitron/wake_word_model"
            self.nets.append(msg["payload"])
        return msg


@pytest.fixture
def connect_panel(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> Callable[..., Awaitable[Panel]]:
    """Return a function that connects the panel app."""

    async def _connect(stream_name: str = TOUCH_STREAM, **fields: Any) -> Panel:
        panel = Panel(hass, await hass_ws_client(hass))
        result = await panel.call(
            "register_stream",
            stream_name=stream_name,
            version="1.6.0",
            **(fields or PANEL),
        )
        assert result["success"]
        await _settle(hass)
        return panel

    return _connect


def _net(share: Path, version: str, content: bytes) -> dict[str, Any]:
    """Store a net and describe it."""
    folder = share / "models" / WAKE_WORD
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{version}.onnx").write_bytes(content)
    return {
        "version": version,
        "base_id": "p19b",
        "file": f"{version}.onnx",
        "bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "threshold": 0.6,
        "mel_step": 8,
        "confirm_offset_ms": 10,
    }


def _publish(share: Path, stage: str, net: dict[str, Any], **fields: Any) -> None:
    """Write desired.json."""
    folder = share / "models" / WAKE_WORD
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "desired.json").write_text(
        json.dumps(
            {"format": 1, "wake_word": WAKE_WORD, "stage": stage, **net, **fields}
        ),
        encoding="utf-8",
    )


def _told(net: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in net.items() if key != "file"}


# ---------- sign-on ----------


async def test_sign_on_is_kept_without_reload(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    hass_storage: dict[str, Any],
    app: TrainingApp,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A new address is stored and sent on, the hub entry stays loaded."""
    caplog.set_level(logging.DEBUG)
    entry, client = await setup_hub()
    coordinator = entry.runtime_data
    client.send_training_info.assert_not_awaited()

    await sign_on()
    await sign_on(ip="172.30.33.9")

    assert hass_storage[STORE_KEY]["data"]["info"] == {**SIGN_ON, "ip": "172.30.33.9"}
    assert [call.args[0]["ip"] for call in client.send_training_info.await_args_list][
        :2
    ] == ["172.30.33.5", "172.30.33.9"]
    assert entry.runtime_data is coordinator
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert hass.config_entries.flow.async_progress() == []
    assert KEY not in str(entry.data)
    assert KEY not in caplog.text


@pytest.mark.parametrize(
    "changes",
    [
        {"ip": "8.8.8.8"},
        {"ip": "no address"},
        {"ip": "", "host": ""},
        {"host": "a/b"},
        {"port": 0},
        {"port": "8098"},
        {"port": True},
        {"key": ""},
        {"key": "short"},
        {"api_version": None},
    ],
    ids=str,
)
async def test_unusable_sign_on_is_refused(
    setup_hub: RealSetup,
    sign_on: SignOn,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    changes: dict[str, Any],
) -> None:
    """Broken data are neither stored nor sent on, and the key is not logged."""
    _entry, client = await setup_hub()
    await sign_on(**changes)
    assert STORE_KEY not in hass_storage
    client.send_training_info.assert_not_awaited()
    assert "Sign-on of Smart Training refused" in caplog.text
    assert KEY not in caplog.text


def test_sign_on_must_be_an_object() -> None:
    """Anything but an object is refused; the key hides in the text form."""
    with pytest.raises(ValueError, match="no object"):
        parse_info([])
    assert KEY not in repr(parse_info(SIGN_ON))


async def test_other_interface_version(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    share: Path,
    connect_panel: Callable[..., Awaitable[Panel]],
) -> None:
    """A version that does not fit is reported and not controlled."""
    _publish(share, "shadow", _net(share, NEW_NET, b"new"))
    _entry, client = await setup_hub()
    await sign_on(api_version=2)
    panel = await connect_panel()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_VERSION)
    assert issue is not None
    assert app.calls == []
    assert await panel.told() == []
    assert wake_word_samples.sample_folder(hass, TOUCH_STREAM).is_relative_to(
        hass.config.config_dir
    )
    # The hub shows it too.
    assert client.send_training_info.await_args.args[0]["api_version"] == 2

    await sign_on()
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_VERSION) is None


async def test_diagnostics_hide_the_key(
    hass: HomeAssistant, setup_hub: RealSetup, sign_on: SignOn, app: TrainingApp
) -> None:
    """The diagnostics show the connection without its key."""
    entry, _client = await setup_hub()
    await sign_on()
    data = await async_get_config_entry_diagnostics(hass, entry)
    assert data["smart_training"]["app"]["ip"] == "172.30.33.5"
    assert KEY not in json.dumps(data)


# ---------- hub ----------


def _stored(info: dict[str, Any]) -> dict[str, Any]:
    return {"version": 1, "key": STORE_KEY, "data": {"info": info}}


@pytest.mark.parametrize("info", [SIGN_ON, {}], ids=["signed-on", "removed"])
async def test_hub_gets_the_data_on_every_connect(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    hass_storage: dict[str, Any],
    app: TrainingApp,
    supervisor: MagicMock,
    info: dict[str, Any],
) -> None:
    """Each setup sends the stored data once, the key last."""
    hass_storage[STORE_KEY] = _stored(info)
    _entry, client = await setup_hub()
    client.send_training_info.assert_awaited_once_with(info)
    assert list(client.send_training_info.await_args.args[0])[-1:] in ([], ["key"])


async def test_hub_is_told_that_the_app_is_gone(
    setup_hub: RealSetup,
    sign_on: SignOn,
    supervisor: MagicMock,
    hass_storage: dict[str, Any],
    app: TrainingApp,
    tick: Tick,
) -> None:
    """After an uninstall address and key are forgotten everywhere."""
    hass_storage[STORE_KEY] = _stored(SIGN_ON)
    hass_storage[STORE_KEY]["data"]["stopped_by_user"] = True
    _entry, client = await setup_hub()
    await sign_on()
    supervisor.addons.list.return_value = [MagicMock(slug="habitron_smarthub")]
    await tick(REPORT_INTERVAL)
    assert client.send_training_info.await_args.args == ({},)
    assert hass_storage[STORE_KEY]["data"] == {"stopped_by_user": False, "info": {}}


@pytest.mark.parametrize(
    "kwargs",
    [{"is_addon": False}, {"prepare": lambda _entry: None}],
    ids=["own-device", "not-paired"],
)
async def test_key_stays_on_this_machine(
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    hass_storage: dict[str, Any],
    kwargs: dict[str, Any],
) -> None:
    """A hub of its own or an unpaired one does not get the key."""
    hass_storage[STORE_KEY] = _stored(SIGN_ON)
    _entry, client = await setup_hub(**kwargs)
    await sign_on(ip="172.30.33.9")
    client.send_training_info.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "calls"),
    [
        pytest.param(
            HabitronBusError("Unknown API admin command: 60 0 6"), 1, id="hub-4.0.12"
        ),
        pytest.param(HabitronBusError("Error: invalid ip"), 2, id="refused"),
        pytest.param(HabitronConnectionError("lost"), 3, id="not-reached"),
    ],
)
async def test_hub_does_not_take_the_data(
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    tick: Tick,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    calls: int,
) -> None:
    """A hub without the command is asked once per connection, without a warning."""
    entry, client = await setup_hub()
    client.send_training_info.side_effect = error
    await sign_on()
    await sign_on(ip="172.30.33.9")
    await tick(REPORT_INTERVAL)
    assert client.send_training_info.await_count == calls
    assert entry.state.recoverable
    assert [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and record.name.startswith("custom_components.habitron.smart_training")
    ] == []


# ---------- clips ----------


def _clip(folder: Path, name: str, *, meta: bool = True) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.wav").write_bytes(name.encode())
    (folder / f"{name}.txt").write_text("other", encoding="utf-8")
    for _ in range(meta):
        (folder / f"{name}.json").write_text(f'{{"id": "{name}"}}', encoding="utf-8")


def _files(folder: Path) -> list[str]:
    return sorted(
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_file()
    )


async def test_collected_clips_move_to_the_app(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    share: Path,
    app: TrainingApp,
) -> None:
    """With the first sign-on complete clips move, anything else stays."""
    old = Path(hass.config.path(DOMAIN, "wakeword"))
    _clip(old / TOUCH_STREAM, "ww_1")
    _clip(old / TOUCH_STREAM / "near_miss", "ww_2")
    _clip(old / TOUCH_STREAM, "ww_3", meta=False)
    await setup_hub()
    assert not share.exists()

    await sign_on()

    clips = share / "clips" / TOUCH_STREAM
    assert _files(clips) == [
        "near_miss/ww_2.json",
        "near_miss/ww_2.wav",
        "ww_1.json",
        "ww_1.wav",
    ]
    assert (clips / "ww_1.wav").read_bytes() == b"ww_1"
    assert _files(old / TOUCH_STREAM) == [
        "near_miss/ww_2.txt",
        "ww_1.txt",
        "ww_3.txt",
        "ww_3.wav",
    ]


async def test_moved_clips_keep_the_limit(tmp_path: Path) -> None:
    """The move goes on after an interruption and keeps only the newest clips."""
    source, target = tmp_path / "old", tmp_path / "new"
    _clip(source / "touch_4", "ww_2")
    _clip(source / "touch_4", "ww_3")
    # Copied before the interruption, not yet deleted.
    _clip(target / "touch_4", "ww_2")
    _clip(target / "touch_4", "ww_1")
    with patch.object(wake_word_samples, "MAX_SAMPLES", 2):
        assert wake_word_samples.move_samples(source, target) == 2
    assert sorted(path.name for path in (target / "touch_4").glob("*.wav")) == [
        "ww_2.wav",
        "ww_3.wav",
    ]
    assert wake_word_samples.move_samples(source, target) == 0


async def test_clips_that_cannot_move_stay(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    share: Path,
    app: TrainingApp,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A full or missing share loses no clip."""
    old = Path(hass.config.path(DOMAIN, "wakeword")) / TOUCH_STREAM
    _clip(old, "ww_1")
    share.write_bytes(b"in the way")
    await setup_hub()
    await sign_on()
    assert (old / "ww_1.wav").exists()
    assert "Could not move the wake word clips" in caplog.text


async def test_new_clips_go_to_the_app(
    setup_hub: RealSetup,
    sign_on: SignOn,
    share: Path,
    app: TrainingApp,
    connect_panel: Callable[..., Awaitable[Panel]],
) -> None:
    """A clip of the panel lands in the app's folder, its metadata unchanged."""
    await setup_hub()
    await sign_on()
    panel = await connect_panel()
    meta = {"kind": "near_miss", "touched": False, "model_version": NEW_NET}
    result = await panel.call(
        "wake_word_sample",
        sample_id="ww_20261229_101112_123",
        meta=meta,
        audio=base64.b64encode(b"RIFF").decode(),
    )
    assert result["success"]
    folder = share / "clips" / TOUCH_STREAM / "near_miss"
    assert (folder / "ww_20261229_101112_123.wav").read_bytes() == b"RIFF"
    stored = (folder / "ww_20261229_101112_123.json").read_text(encoding="utf-8")
    assert json.loads(stored) == meta


# ---------- devices ----------


async def test_devices_are_reported_on_every_change(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    aioclient_mock: AiohttpClientMocker,
    connect_panel: Callable[..., Awaitable[Panel]],
    tick: Tick,
) -> None:
    """The app learns the active wake word once, and again when it signs on."""
    await setup_hub()
    await sign_on()
    assert app.of("PUT /v1/devices") == []
    panel = await connect_panel()
    await tick(REPORT_INTERVAL)
    assert app.of("PUT /v1/devices") == [DEVICES]
    assert aioclient_mock.mock_calls[0][3] == {
        "Authorization": f"Bearer {KEY}",
        "X-Habitron-Client": "integration",
    }

    await panel.call("wake_words", **{**PANEL, "active_wake_words": []})
    await _settle(hass)
    await sign_on()
    assert app.of("PUT /v1/devices")[1:] == [{"devices": []}, {"devices": []}]


async def test_loading_panel_stays_on_the_list(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    connect_panel: Callable[..., Awaitable[Panel]],
) -> None:
    """A restarted panel app names its net late; that ends no training."""
    await setup_hub()
    await sign_on()
    await connect_panel()
    loading = {key: PANEL[key] for key in PANEL if key != "wake_word_base_id"}
    panel = await connect_panel(**loading)
    assert app.of("PUT /v1/devices") == [DEVICES]
    # Switched off, there is no net to wait for.
    await panel.call("wake_words", **{**loading, "active_wake_words": []})
    await _settle(hass)
    assert app.of("PUT /v1/devices") == [DEVICES, {"devices": []}]


async def test_devices_are_known_after_a_restart(
    setup_hub: RealSetup, app: TrainingApp, hass_storage: dict[str, Any], tick: Tick
) -> None:
    """A panel that is not connected yet is reported, a removed one is not."""
    known = {
        key: value for key, value in DEVICES["devices"][0].items() if key != "device"
    }
    hass_storage[STORE_KEY] = _stored(SIGN_ON)
    hass_storage[STORE_KEY]["data"]["devices"] = {
        TOUCH_STREAM: known,
        "removed_9": known,
    }
    await setup_hub()
    assert DEVICES["devices"][0] in app.of("PUT /v1/devices")[0]["devices"]
    await tick(REPORT_INTERVAL)
    assert app.of("PUT /v1/devices")[-1] == DEVICES


async def test_address_only_for_panels_of_the_hub_app(
    setup_hub: RealSetup,
    app: TrainingApp,
    hass_storage: dict[str, Any],
    connect_panel: Callable[..., Awaitable[Panel]],
) -> None:
    """The app hub would take the address of another hub's panel for its own."""
    other = touch_controller()
    other.uid, other.name = "mod_other", "Other"
    other_router = router_with(other)
    other_router.uid = "rt_other"
    other_stream = f"other_{TOUCH_ADDR}"
    known = {
        key: value for key, value in DEVICES["devices"][0].items() if key != "device"
    }
    hass_storage[STORE_KEY] = _stored(SIGN_ON)
    # Stored by 3.5.5b1, which named the address of every panel.
    hass_storage[STORE_KEY]["data"]["devices"] = {
        TOUCH_STREAM: known,
        other_stream: known,
    }
    await setup_hub(other_router, is_addon=False, mac="AA:BB:CC:DD:EE:01")
    await setup_hub()
    await connect_panel()
    await connect_panel(other_stream)

    without = {key: value for key, value in known.items() if key != "module"}
    told = [body["devices"] for body in app.of("PUT /v1/devices")]
    assert told[-1] == [{"device": other_stream, **without}, *DEVICES["devices"]]
    # A panel missing in between would end its training.
    assert all(len(devices) == 2 for devices in told)
    assert hass_storage[STORE_KEY]["data"]["devices"] == {
        TOUCH_STREAM: known,
        other_stream: without,
    }


async def test_unreachable_app_gets_the_devices_later(
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    connect_panel: Callable[..., Awaitable[Panel]],
    tick: Tick,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A stopped app disturbs nothing and is told once it answers."""
    app.error = aiohttp.ClientConnectionError(f"Bearer {KEY}")
    caplog.set_level(logging.DEBUG, "custom_components.habitron")
    await setup_hub()
    await sign_on()
    await connect_panel()
    app.calls.clear()
    app.error = None
    await tick(REPORT_INTERVAL)
    await tick(REPORT_INTERVAL)
    assert app.of("PUT /v1/devices") == [DEVICES]
    assert KEY not in caplog.text


@pytest.mark.parametrize(
    "fields", [OLD_PANEL, {"extra": 1}], ids=["no-base-id", "no-wake-words"]
)
async def test_older_panels_are_left_alone(
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    share: Path,
    connect_panel: Callable[..., Awaitable[Panel]],
    tick: Tick,
    fields: dict[str, Any],
) -> None:
    """A panel app without the new fields gets no net and is not trained for."""
    _publish(share, "active", _net(share, NEW_NET, b"new"))
    await setup_hub()
    await sign_on()
    panel = await connect_panel(**fields)
    await tick(NETS_INTERVAL)
    assert await panel.told() == []
    assert app.of("PUT /v1/devices") == [{"devices": []}]


# ---------- pauses ----------


async def _voice_run(hass: HomeAssistant, accept: Any) -> asyncio.Task[None]:
    provider = loaded_providers(hass)[0]
    satellite = MagicMock(panel_run=None)
    satellite.async_accept_pipeline_from_satellite = accept
    provider.assist_satellites[TOUCH_STREAM] = satellite
    task = asyncio.create_task(
        run_voice_pipeline(
            provider,
            MagicMock(),
            TOUCH_STREAM,
            Context(),
            asyncio.Queue(),
            asyncio.Event(),
        )
    )
    await _settle(hass)
    return task


async def _never(*_args: Any, **_kwargs: Any) -> None:
    """Last until cancelled."""
    await asyncio.Event().wait()


PAUSE = ("POST /v1/pause", {"reason": "voice", "ttl_s": 60})
RESUME = ("POST /v1/resume", {"reason": "voice"})


@pytest.mark.parametrize(
    "outcome", [None, RuntimeError("broken")], ids=["done", "error"]
)
async def test_voice_command_pauses_the_training(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    outcome: Exception | None,
) -> None:
    """The training pauses for the run and goes on after it, whatever happened."""
    await setup_hub()
    await sign_on()
    speaking = asyncio.Event()

    async def _accept(*_args: Any, **_kwargs: Any) -> None:
        await speaking.wait()

    accept = AsyncMock(side_effect=_accept)
    task = await _voice_run(hass, accept)
    assert app.calls == [PAUSE]
    accept.side_effect = outcome
    speaking.set()
    await task
    await _settle(hass)
    # A second run right after it.
    await (await _voice_run(hass, accept))
    await _settle(hass)
    assert app.calls[:2] == [PAUSE, RESUME]
    assert app.calls[-1] == RESUME


async def test_aborted_voice_command_ends_the_pause(
    hass: HomeAssistant, setup_hub: RealSetup, sign_on: SignOn, app: TrainingApp
) -> None:
    """The last of two overlapping runs ends the pause, also when aborted."""
    await setup_hub()
    await sign_on()
    first, second = await _voice_run(hass, _never), await _voice_run(hass, _never)
    first.cancel()
    await _settle(hass)
    assert RESUME not in app.calls
    second.cancel()
    await asyncio.wait((first, second))
    await _settle(hass)
    assert app.calls[-1] == RESUME


async def test_voice_command_never_waits_for_the_app(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """An app that does not answer does not delay the run."""
    await setup_hub()
    hang = AsyncMock(side_effect=_never)
    aioclient_mock.request("post", ANY_CALL, side_effect=hang)
    await sign_on()
    task = await _voice_run(hass, AsyncMock())
    assert hang.await_count == 1
    assert task.done()
    assert task.exception() is None


async def test_long_pause_is_renewed(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pause is renewed before it expires and ends with the hub."""
    monkeypatch.setattr(service, "VOICE_TTL_S", 0.04)
    entry, _client = await setup_hub()
    await sign_on()
    task = await _voice_run(hass, _never)
    await asyncio.sleep(0.1)
    assert len(app.of("POST /v1/pause")) >= 3
    assert app.of("POST /v1/resume") == []
    assert await hass.config_entries.async_unload(entry.entry_id)
    await _settle(hass)
    assert app.calls[-1] == RESUME
    task.cancel()


async def test_backup_pauses_the_training(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
) -> None:
    """The app rests while Home Assistant makes a backup."""
    creating = CreateBackupEvent(
        reason=None, stage=None, state=CreateBackupState.IN_PROGRESS
    )
    manager = MagicMock(last_event=creating)
    hass.data[DATA_MANAGER] = manager
    hass.config.components.add("backup")
    await setup_hub()
    # Signed on while the backup runs already.
    await sign_on()
    pause = {"reason": "backup", "ttl_s": 600}
    assert app.of("POST /v1/pause") == [pause]

    on_event = manager.async_subscribe_events.call_args.args[0]
    on_event(creating)
    on_event(IdleEvent())
    on_event(IdleEvent())
    await _settle(hass)
    assert app.of("POST /v1/resume") == [{"reason": "backup"}]


# ---------- nets ----------


async def test_panel_gets_both_nets(
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    share: Path,
    connect_panel: Callable[..., Awaitable[Panel]],
    tick: Tick,
) -> None:
    """A new net runs along beside the one that decides; both can be fetched."""
    new, old = _net(share, NEW_NET, b"new"), _net(share, OLD_NET, b"old")
    _net(share, "p19b-other", b"other")
    _publish(share, "shadow", new, active=old, devices={})
    await setup_hub()
    await sign_on()
    panel = await connect_panel()
    wish = {
        "wake_word": WAKE_WORD,
        "stage": "shadow",
        **_told(new),
        "active": _told(old),
        "trial": None,
    }
    assert await panel.told() == [wish]

    for version, content in ((NEW_NET, b"new"), (OLD_NET, b"old")):
        result = await panel.call(
            "wake_word_model_file", wake_word=WAKE_WORD, version=version
        )
        assert result["result"] == {
            "version": version,
            "data": base64.b64encode(content).decode(),
        }
    result = await panel.call(
        "wake_word_model_file", wake_word=WAKE_WORD, version="p19b-other"
    )
    assert result["error"]["code"] == "not_found"

    # A report changes the file, but not the wish.
    _publish(share, "shadow", new, active=old, devices={TOUCH_STREAM: {}})
    await tick(NETS_INTERVAL)
    assert await panel.told() == []
    _publish(share, "active", new, active=None)
    await tick(NETS_INTERVAL)
    assert await panel.told() == [{**wish, "stage": "active", "active": None}]
    _publish(share, "base", {})
    await tick(NETS_INTERVAL)
    assert await panel.told() == [BASE]


async def test_trial_reaches_the_panel(
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    share: Path,
    connect_panel: Callable[..., Awaitable[Panel]],
    tick: Tick,
) -> None:
    """The limits of a trial are passed on, also when only they change."""
    new, old = _net(share, NEW_NET, b"new"), _net(share, OLD_NET, b"old")
    trial = {"min_false": 3, "false_factor": 2.0, "min_calls": 5}
    _publish(share, "shadow", new, active=old, trial=trial)
    await setup_hub()
    await sign_on()
    panel = await connect_panel()
    wish = {
        "wake_word": WAKE_WORD,
        "stage": "shadow",
        **_told(new),
        "active": _told(old),
        "trial": trial,
    }
    assert await panel.told() == [wish]
    await tick(NETS_INTERVAL)
    assert await panel.told() == []

    changed = {**trial, "min_calls": 6}
    _publish(share, "shadow", new, active=old, trial={**changed, "later": 1})
    await tick(NETS_INTERVAL)
    assert await panel.told() == [{**wish, "trial": changed}]
    _publish(share, "shadow", new, active=old, trial=None)
    await tick(NETS_INTERVAL)
    assert await panel.told() == [{**wish, "trial": None}]
    # The control may be the shipped net.
    _publish(share, "shadow", new, active=None, trial=trial)
    await tick(NETS_INTERVAL)
    assert await panel.told() == [{**wish, "active": None, "trial": trial}]
    _publish(share, "active", new, trial=trial)
    await tick(NETS_INTERVAL)
    assert await panel.told() == [
        {**wish, "stage": "active", "active": None, "trial": None}
    ]


@pytest.mark.parametrize(
    "trial",
    [
        True,
        [3, 2.0, 5],
        {},
        {"min_false": 3, "false_factor": 2.0},
        {"min_false": 0, "false_factor": 2.0, "min_calls": 5},
        {"min_false": 3, "false_factor": -2.0, "min_calls": 5},
        {"min_false": 3, "false_factor": float("inf"), "min_calls": 5},
        {"min_false": 3, "false_factor": float("nan"), "min_calls": 5},
        {"min_false": 10**400, "false_factor": 2.0, "min_calls": 5},
        {"min_false": True, "false_factor": 2.0, "min_calls": 5},
        {"min_false": 3, "false_factor": "2", "min_calls": 5},
    ],
    ids=lambda trial: str(trial)[:60],
)
def test_unusable_trial_is_left_out(share: Path, trial: object) -> None:
    """The new net then runs along as it does without a trial."""
    new, old = _net(share, NEW_NET, b"new"), _net(share, OLD_NET, b"old")
    _publish(share, "shadow", new, active=old, trial=trial)
    wish = nets.read_wish(share, WAKE_WORD)
    assert wish is not None
    assert wish.payload == {
        "wake_word": WAKE_WORD,
        "stage": "shadow",
        **_told(new),
        "active": _told(old),
        "trial": None,
    }
    assert [net.version for net in wish.nets] == [NEW_NET, OLD_NET]


async def test_wish_after_every_registration(
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    connect_panel: Callable[..., Awaitable[Panel]],
) -> None:
    """Each new connection and each other wake word gets the current wish."""
    await setup_hub()
    await sign_on()
    panel = await connect_panel()
    assert await panel.told() == [BASE]
    await panel.call(
        "register_stream", stream_name=TOUCH_STREAM, version="1.6.0", **PANEL
    )
    assert await panel.told() == [BASE]
    await panel.call("wake_words", **PANEL)
    assert await panel.told() == []
    await panel.call("wake_words", **{**PANEL, "active_wake_words": ["okay"]})
    assert await panel.told() == [{"wake_word": "okay", "stage": "base"}]


@pytest.mark.parametrize(
    "changes",
    [
        {"format": 2},
        {"wake_word": "other"},
        {"stage": "later"},
        {"file": "../p19b.onnx"},
        {"file": "missing.onnx"},
        {"version": "a/b"},
        {"bytes": 4},
        {"bytes": "3"},
        {"sha256": "0" * 64},
        {"sha256": "x"},
        {"threshold": float("nan")},
        {"threshold": 10**400},
        {"mel_step": True},
        {"active": "p19b"},
        {"active": {"version": OLD_NET}},
    ],
    ids=str,
)
async def test_unusable_net_is_not_passed_on(
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    share: Path,
    connect_panel: Callable[..., Awaitable[Panel]],
    tick: Tick,
    caplog: pytest.LogCaptureFixture,
    changes: dict[str, Any],
) -> None:
    """With a broken wish the shipped net holds; it is reported once."""
    _publish(share, "shadow", {**_net(share, NEW_NET, b"new"), **changes})
    await setup_hub()
    await sign_on()
    panel = await connect_panel()
    assert await panel.told() == [BASE]
    await tick(NETS_INTERVAL)
    assert await panel.told() == []
    assert caplog.text.count("Net of Smart Training for hallo_habitron not used") == 1
    result = await panel.call(
        "wake_word_model_file", wake_word=WAKE_WORD, version=NEW_NET
    )
    assert result["error"]["code"] == "not_found"


async def test_unclear_wish_changes_nothing(
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    share: Path,
    connect_panel: Callable[..., Awaitable[Panel]],
    tick: Tick,
) -> None:
    """Without the share nobody knows the wish, so the panel keeps its net."""
    await setup_hub()
    await sign_on()
    share.parent.rmdir()
    panel = await connect_panel()
    assert await panel.told() == []
    # A file in place of the folder cannot be read either.
    share.parent.mkdir()
    share.write_bytes(b"")
    await tick(NETS_INTERVAL)
    assert await panel.told() == []


async def test_removed_app_brings_the_shipped_net_back(
    setup_hub: RealSetup,
    sign_on: SignOn,
    supervisor: MagicMock,
    app: TrainingApp,
    share: Path,
    connect_panel: Callable[..., Awaitable[Panel]],
    tick: Tick,
) -> None:
    """After an uninstall the files left in the share no longer count."""
    _publish(share, "active", _net(share, NEW_NET, b"new"))
    await setup_hub()
    await sign_on()
    panel = await connect_panel()
    assert [wish["stage"] for wish in await panel.told()] == ["active"]
    supervisor.addons.list.return_value = [MagicMock(slug="habitron_smarthub")]
    await tick(REPORT_INTERVAL)
    assert await panel.told() == [BASE]


def test_wish_replaced_while_reading(share: Path) -> None:
    """The app deletes the old net right after a new wish; that is no error."""
    new = _net(share, NEW_NET, b"new")
    _publish(share, "active", {**new, "version": OLD_NET, "file": f"{OLD_NET}.onnx"})
    parse = nets._parse

    def _parse(folder: Path, wake_word: str, raw: bytes) -> nets.Wish:
        _publish(share, "active", new)
        return parse(folder, wake_word, raw)

    with patch.object(nets, "_parse", side_effect=_parse):
        wish = nets.read_wish(share, WAKE_WORD)
    assert wish is not None
    assert wish.payload["version"] == NEW_NET


# ---------- reports of the panels ----------

STATS = {
    "hours": 12.5,
    "calls_lost": 0,
    "calls_gained": 3,
    "false_new": 1,
    "false_shipped": 2,
}


async def test_reports_of_both_nets_reach_the_app(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    connect_panel: Callable[..., Awaitable[Panel]],
) -> None:
    """Each net is reported under its version, only with the known numbers."""
    await setup_hub()
    await sign_on()
    panel = await connect_panel()
    for version, state in ((NEW_NET, "shadow"), (OLD_NET, "active")):
        result = await panel.call(
            "wake_word_model_report",
            wake_word=WAKE_WORD,
            version=version,
            state=state,
            reason=None,
            stats={**STATS, "text": "secret"},
        )
        assert result["success"]
        await _settle(hass)
        assert app.of(f"POST /v1/models/{WAKE_WORD}/{version}/report") == [
            {"device": TOUCH_STREAM, "state": state, "stats": STATS}
        ]


@pytest.mark.parametrize(
    ("status", "error", "calls"),
    [
        pytest.param(200, aiohttp.ClientConnectionError(), 1, id="not-reached"),
        pytest.param(200, TimeoutError(), 1, id="no-answer"),
        pytest.param(500, None, 1, id="app-error"),
        pytest.param(401, None, 1, id="old-key"),
        pytest.param(409, None, 0, id="unknown-net"),
    ],
)
async def test_report_waits_for_the_app(
    hass: HomeAssistant,
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    connect_panel: Callable[..., Awaitable[Panel]],
    tick: Tick,
    status: int,
    error: Exception | None,
    calls: int,
) -> None:
    """The newest report is repeated until the app has decided about it."""
    await setup_hub()
    await sign_on()
    panel = await connect_panel()
    app.status, app.error = status, error
    for state in ("shadow", "rolled_back"):
        await panel.call(
            "wake_word_model_report", wake_word=WAKE_WORD, version=NEW_NET, state=state
        )
        await _settle(hass)
    app.status, app.error = 200, None
    app.calls.clear()
    await tick(REPORT_INTERVAL)
    await tick(REPORT_INTERVAL)
    reports = app.of(f"POST /v1/models/{WAKE_WORD}/{NEW_NET}/report")
    assert reports == [
        {"device": TOUCH_STREAM, "state": "rolled_back", "stats": {}}
    ] * (calls)


@pytest.mark.parametrize(
    "changes",
    [{"state": "good"}, {"version": "../x"}, {"wake_word": "a/b"}, {"stats": []}],
    ids=str,
)
async def test_unusable_report_is_refused(
    setup_hub: RealSetup,
    sign_on: SignOn,
    app: TrainingApp,
    connect_panel: Callable[..., Awaitable[Panel]],
    changes: dict[str, Any],
) -> None:
    """Names that do not fit into the address of the call are refused."""
    await setup_hub()
    await sign_on()
    panel = await connect_panel()
    report = {"wake_word": WAKE_WORD, "version": NEW_NET, "state": "shadow", **changes}
    result = await panel.call("wake_word_model_report", **report)
    assert result["error"]["code"] == "invalid_format"
