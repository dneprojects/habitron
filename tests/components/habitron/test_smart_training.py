"""Tests for starting and stopping the Smart Training app."""

from collections.abc import Awaitable, Callable, Generator
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohasupervisor import SupervisorError
from aiohasupervisor.models import AddonState, SupervisorState
from freezegun.api import FrozenDateTimeFactory
from habitron_client import Module, Router
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.habitron.const import DOMAIN
from custom_components.habitron.smart_training.app import CHECK_INTERVAL
from homeassistant.components.hassio.const import EVENT_SUPERVISOR_EVENT
from homeassistant.config_entries import SOURCE_HASSIO
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .actuator_models import router_with, touch_controller
from .const import MOCK_SMHUB_INFO

APP = "aed76be6_smart_training"
STORE_KEY = f"{DOMAIN}.smart_training"

type Setup = Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]]


HUB = MOCK_SMHUB_INFO["software"]["slug"]


def _touch() -> Module:
    return touch_controller()


def _other() -> Module:
    return Module(uid="mod_out", addr=7, typ=b"\x0a\x01", name="Out")


class FakeSupervisor:
    """The Supervisor with the app and the state it reports."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Start with a stopped app on a running Supervisor."""
        self.hass = hass
        self.app = MagicMock(slug=APP, state=AddonState.STOPPED)
        self.other = MagicMock(slug=HUB, state=AddonState.STARTED)
        self.root = MagicMock(state=SupervisorState.RUNNING)
        self.info = AsyncMock(return_value=self.root)
        self.addons = MagicMock()
        self.addons.list = AsyncMock(return_value=[self.other, self.app])
        self.addons.start_addon = AsyncMock(side_effect=self._start)
        self.addons.stop_addon = AsyncMock(side_effect=self._stop)

    async def _start(self, slug: str) -> None:
        self.report(AddonState.STARTED)

    async def _stop(self, slug: str) -> None:
        self.report(AddonState.STOPPED)

    def report(self, state: AddonState) -> None:
        """Change the app's state and tell Home Assistant."""
        self.app.state = state
        async_dispatcher_send(
            self.hass,
            EVENT_SUPERVISOR_EVENT,
            {"event": "addon", "slug": APP, "state": state.value},
        )

    async def user(self, state: AddonState) -> None:
        """Let someone else start or stop the app."""
        self.report(state)
        await self.hass.async_block_till_done(wait_background_tasks=True)

    @property
    def calls(self) -> tuple[int, int]:
        """Return how often the app was started and stopped."""
        return self.addons.start_addon.await_count, self.addons.stop_addon.await_count


@pytest.fixture
def supervisor(hass: HomeAssistant) -> Generator[FakeSupervisor]:
    """Run Home Assistant with a Supervisor."""
    fake = FakeSupervisor(hass)
    hass.config.components.add("hassio")
    with patch(
        "custom_components.habitron.smart_training.app.get_supervisor_client",
        return_value=fake,
    ):
        yield fake


@pytest.fixture
def setup_hub(hass: HomeAssistant, real_setup: Setup) -> Setup:
    """Set up a hub that runs as an app and wait for the first check."""

    async def _setup(
        router: Router, *, is_addon: bool = True
    ) -> tuple[MockConfigEntry, AsyncMock]:
        result = await real_setup(router, is_addon=is_addon)
        await hass.async_block_till_done(wait_background_tasks=True)
        return result

    return _setup


@pytest.fixture
def next_check(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> Callable[[], Awaitable[None]]:
    """Return a function that runs the next regular check."""

    async def _next() -> None:
        freezer.tick(CHECK_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    return _next


@pytest.mark.parametrize(
    ("modules", "app_state", "calls"),
    [
        pytest.param((_other, _touch), AddonState.STOPPED, (1, 0), id="touch-start"),
        pytest.param((_touch,), AddonState.UNKNOWN, (1, 0), id="touch-never-ran"),
        pytest.param((_touch,), AddonState.ERROR, (1, 0), id="touch-power-loss"),
        pytest.param((_touch,), AddonState.STARTED, (0, 0), id="touch-runs"),
        pytest.param((_touch,), AddonState.STARTUP, (0, 0), id="touch-starts-up"),
        pytest.param((_other,), AddonState.STARTED, (0, 1), id="no-touch-stop"),
        pytest.param((_other,), AddonState.STOPPED, (0, 0), id="no-touch-stopped"),
        pytest.param((), AddonState.STARTED, (0, 0), id="no-module-list-runs"),
        pytest.param((), AddonState.STOPPED, (0, 0), id="no-module-list-stopped"),
    ],
)
async def test_app_follows_the_modules(
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    next_check: Callable[[], Awaitable[None]],
    modules: tuple[Callable[[], Module], ...],
    app_state: AddonState,
    calls: tuple[int, int],
) -> None:
    """A Smart Touch needs the app; without a module list nothing changes."""
    supervisor.app.state = app_state
    await setup_hub(router_with(*(module() for module in modules)))
    assert supervisor.calls == calls
    # The own start or stop is not taken for the user's.
    await next_check()
    assert supervisor.calls == calls


async def test_unreachable_touch_counts(
    supervisor: FakeSupervisor, setup_hub: Setup
) -> None:
    """A Smart Touch that does not answer still belongs to the installation."""
    router = router_with(_touch())
    router.modules[0].health.value = 0xFF
    supervisor.app.state = AddonState.STARTED
    await setup_hub(router)
    assert supervisor.calls == (0, 0)


async def test_app_not_installed(
    supervisor: FakeSupervisor, setup_hub: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    """Without the app nothing happens and nothing is reported."""
    supervisor.addons.list.return_value = [supervisor.other]
    await setup_hub(router_with(_touch()))
    assert supervisor.calls == (0, 0)
    assert "Smart Training" not in caplog.text


async def test_app_installed_later(
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    next_check: Callable[[], Awaitable[None]],
) -> None:
    """An app installed while Home Assistant runs is found and started."""
    supervisor.addons.list.return_value = [supervisor.other]
    await setup_hub(router_with(_touch()))
    supervisor.addons.list.return_value = [supervisor.other, supervisor.app]
    await next_check()
    assert supervisor.calls == (1, 0)
    supervisor.addons.start_addon.assert_awaited_once_with(APP)


async def test_no_supervisor(
    hass: HomeAssistant, setup_hub: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    """Without a Supervisor it is not even asked."""
    with patch(
        "custom_components.habitron.smart_training.app.get_supervisor_client"
    ) as client:
        await setup_hub(router_with(_touch()))
    client.assert_not_called()
    assert "Smart Training" not in caplog.text


async def test_hub_is_not_an_app(supervisor: FakeSupervisor, setup_hub: Setup) -> None:
    """A SmartHub device of its own does not run the training."""
    await setup_hub(router_with(_touch()), is_addon=False)
    supervisor.addons.list.assert_not_awaited()


@pytest.mark.parametrize(
    ("hub_slug", "calls"),
    [
        pytest.param(HUB, (1, 0), id="this-machine"),
        pytest.param("none", (1, 0), id="slug-not-known-yet"),
        pytest.param("aed76be6_other_hub", (0, 0), id="other-machine"),
    ],
)
async def test_hub_app_of_another_machine(
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    monkeypatch: pytest.MonkeyPatch,
    hub_slug: str,
    calls: tuple[int, int],
) -> None:
    """A hub that is the app of another Home Assistant is left alone."""
    monkeypatch.setitem(
        MOCK_SMHUB_INFO, "software", {**MOCK_SMHUB_INFO["software"], "slug": hub_slug}
    )
    await setup_hub(router_with(_touch()))
    assert supervisor.calls == calls


async def test_supervisor_does_not_answer(
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    next_check: Callable[[], Awaitable[None]],
) -> None:
    """An unanswered request changes nothing and is repeated."""
    supervisor.addons.list.side_effect = SupervisorError("down")
    await setup_hub(router_with(_touch()))
    assert supervisor.calls == (0, 0)
    supervisor.addons.list.side_effect = None
    await next_check()
    assert supervisor.calls == (1, 0)


async def test_failed_start_is_repeated_and_logged_once(
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    next_check: Callable[[], Awaitable[None]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed start is tried again without filling the log."""
    supervisor.addons.start_addon.side_effect = SupervisorError("no memory")
    await setup_hub(router_with(_touch()))
    await next_check()
    assert supervisor.calls == (2, 0)
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and "Smart Training" in record.message
    ]
    assert warnings == ["Could not start Smart Training: no memory"]


async def test_failed_stop_is_repeated(
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    next_check: Callable[[], Awaitable[None]],
) -> None:
    """A failed stop is tried again."""
    supervisor.app.state = AddonState.STARTED
    supervisor.addons.stop_addon.side_effect = SupervisorError("busy")
    await setup_hub(router_with(_other()))
    await next_check()
    assert supervisor.calls == (0, 2)


async def test_stopped_by_user_stays_stopped(
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    next_check: Callable[[], Awaitable[None]],
    hass_storage: dict[str, Any],
) -> None:
    """The user's stop holds until the user starts the app again."""
    await setup_hub(router_with(_touch()))
    await supervisor.user(AddonState.STOPPED)
    await next_check()
    assert supervisor.calls == (1, 0)
    assert hass_storage[STORE_KEY]["data"] == {"stopped_by_user": True}

    await supervisor.user(AddonState.STARTED)
    assert hass_storage[STORE_KEY]["data"] == {"stopped_by_user": False}


async def test_stopped_by_user_survives_a_restart(
    supervisor: FakeSupervisor, setup_hub: Setup, hass_storage: dict[str, Any]
) -> None:
    """After a restart the app stays stopped too."""
    hass_storage[STORE_KEY] = {
        "version": 1,
        "key": STORE_KEY,
        "data": {"stopped_by_user": True},
    }
    await setup_hub(router_with(_touch()))
    assert supervisor.calls == (0, 0)


async def test_stop_without_event_is_noticed(
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    next_check: Callable[[], Awaitable[None]],
) -> None:
    """The regular check finds the user's stop if its event got lost."""
    await setup_hub(router_with(_touch()))
    supervisor.app.state = AddonState.STOPPED
    await next_check()
    await next_check()
    assert supervisor.calls == (1, 0)


async def test_restart_by_user_or_update(
    hass: HomeAssistant,
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    hass_storage: dict[str, Any],
) -> None:
    """An app that comes back by itself does not count as stopped."""
    await setup_hub(router_with(_touch()))
    supervisor.report(AddonState.STOPPED)
    await supervisor.user(AddonState.STARTED)
    assert supervisor.calls == (1, 0)
    await hass.async_block_till_done()
    stored = hass_storage.get(STORE_KEY, {"data": {"stopped_by_user": False}})
    assert stored["data"] == {"stopped_by_user": False}


async def test_failed_app_is_not_restarted(
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    next_check: Callable[[], Awaitable[None]],
    hass_storage: dict[str, Any],
) -> None:
    """An error may be a stop that took too long, so the app stays off."""
    await setup_hub(router_with(_touch()))
    await supervisor.user(AddonState.ERROR)
    await next_check()
    assert supervisor.calls == (1, 0)
    assert STORE_KEY not in hass_storage


@pytest.mark.parametrize(
    "state", [SupervisorState.SHUTDOWN, SupervisorState.FREEZE, SupervisorState.STARTUP]
)
async def test_stop_by_the_supervisor(
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    next_check: Callable[[], Awaitable[None]],
    hass_storage: dict[str, Any],
    state: SupervisorState,
) -> None:
    """A shutdown or backup is not the user's stop, and nothing is started in it."""
    await setup_hub(router_with(_touch()))
    supervisor.root.state = state
    await supervisor.user(AddonState.STOPPED)
    assert supervisor.calls == (1, 0)
    assert STORE_KEY not in hass_storage

    supervisor.root.state = SupervisorState.RUNNING
    await next_check()
    assert supervisor.calls == (2, 0)


async def test_home_assistant_stopping(
    hass: HomeAssistant, supervisor: FakeSupervisor, setup_hub: Setup
) -> None:
    """While Home Assistant stops, the app is not looked at."""
    await setup_hub(router_with(_touch()))
    supervisor.addons.list.reset_mock()
    hass.set_state(CoreState.stopping)
    await supervisor.user(AddonState.STOPPED)
    hass.set_state(CoreState.running)
    supervisor.addons.list.assert_not_awaited()


async def test_other_events_are_ignored(
    hass: HomeAssistant, supervisor: FakeSupervisor, setup_hub: Setup
) -> None:
    """Only events of this app cause a check."""
    await setup_hub(router_with(_touch()))
    supervisor.addons.list.reset_mock()
    async_dispatcher_send(
        hass, EVENT_SUPERVISOR_EVENT, {"event": "addon", "slug": "core_ssh"}
    )
    async_dispatcher_send(hass, EVENT_SUPERVISOR_EVENT, {"event": "job"})
    await hass.async_block_till_done(wait_background_tasks=True)
    supervisor.addons.list.assert_not_awaited()


async def test_unload_ends_the_checks(
    hass: HomeAssistant,
    supervisor: FakeSupervisor,
    setup_hub: Setup,
    next_check: Callable[[], Awaitable[None]],
) -> None:
    """After an unload the app is left as it is."""
    entry, _client = await setup_hub(router_with(_touch()))
    assert await hass.config_entries.async_unload(entry.entry_id)
    supervisor.addons.list.reset_mock()
    await supervisor.user(AddonState.STOPPED)
    await next_check()
    supervisor.addons.list.assert_not_awaited()


@pytest.mark.usefixtures("setup_homeassistant")
async def test_discovery_shows_no_card(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """The app's sign-on ends without a card, an error or its key in the log."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_HASSIO},
        data=HassioServiceInfo(
            config={
                "smart_training": {
                    "host": "aed76be6-smart-training",
                    "ip": "172.30.33.5",
                    "port": 8098,
                    "key": "c" * 64,
                    "version": "0.1.0",
                    "api_version": 1,
                }
            },
            name="Smart Training",
            slug=APP,
            uuid="2",
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "smart_training"
    assert hass.config_entries.flow.async_progress() == []
    assert "c" * 64 not in caplog.text
