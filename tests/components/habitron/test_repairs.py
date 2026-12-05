"""Tests for the Habitron module-fault repair flow (repairs.py)."""

from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import HabitronTimeoutError, Module, Router, SmartController
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.habitron import repairs
from custom_components.habitron.const import DOMAIN
from custom_components.habitron.repairs import ModuleFaultRepairFlow, _channel_and_peers
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir


def _module(uid: str = "MOD-1", name: str = "Mod", addr: int = 5) -> Module:
    """Build a v2 model module (mod_id = addr - 0)."""
    return Module(uid=uid, addr=addr, typ=b"\x01\x02", name=name)


def _flow(hass: HomeAssistant) -> ModuleFaultRepairFlow:
    """Build a flow wired to a hass, with stub issue data."""
    flow = ModuleFaultRepairFlow(
        "module_fault_MOD-1", {"entry_id": "e", "module_uid": "MOD-1"}
    )
    flow.hass = hass
    return flow


# ---------------------------------------------------------------------------
# _channel_and_peers
# ---------------------------------------------------------------------------


def test_channel_and_peers_maps_module_to_channel() -> None:
    """The module's channel and the other modules on it are returned."""
    router = Router(uid="R")
    target = _module(uid="A", name="A", addr=5)  # mod_id 5
    peer = _module(uid="B", name="B", addr=7)  # mod_id 7, same channel
    router.modules = [target, peer]
    router.chan_list = [[5, 7], [], [], []]
    channel, peers = _channel_and_peers(router, target)
    assert channel == 1
    assert peers == ["B"]


def test_channel_and_peers_unknown_channel() -> None:
    """A module not present in any channel yields (None, [])."""
    router = Router(uid="R")
    target = _module(addr=5)
    router.modules = [target]
    router.chan_list = [[], [], [], []]
    assert _channel_and_peers(router, target) == (None, [])


# ---------------------------------------------------------------------------
# ModuleFaultRepairFlow
# ---------------------------------------------------------------------------


async def test_non_comm_fault_offers_and_runs_restart(hass: HomeAssistant) -> None:
    """A reachable fault offers a restart/ignore menu and restarts the module."""
    module = _module()
    module.health.value = 0x10  # F16 only -> module reachable
    coordinator = MagicMock()
    coordinator.client.module_restart = AsyncMock()
    flow = _flow(hass)
    with patch.object(repairs, "_resolve_module", return_value=(coordinator, module)):
        menu = await flow.async_step_init()
        assert menu["type"] == "menu"
        assert menu["step_id"] == "confirm_restart"
        assert set(menu["menu_options"]) == {"restart", "ignore"}
        assert "F16: Fehler Leistungsteil" in menu["description_placeholders"]["faults"]
        result = await flow.async_step_restart()
    coordinator.client.module_restart.assert_awaited_once_with(module.addr)
    assert result["type"] == "create_entry"


async def test_comm_timeout_offers_and_runs_power_cycle(hass: HomeAssistant) -> None:
    """F1 offers a power-cycle/ignore menu, warns about peers, cycles the channel."""
    module = _module(addr=5)  # mod_id 5
    module.health.value = 0x01 | 0x10  # F1 dominates even with F16 present
    peer = _module(uid="MOD-2", name="Neighbor", addr=6)  # mod_id 6
    router = Router(uid="R")
    router.modules = [module, peer]
    router.chan_list = [[5, 6], [], [], []]
    coordinator = MagicMock()
    coordinator.router = router
    coordinator.client.power_cycle_channel = AsyncMock()
    flow = _flow(hass)
    with patch.object(repairs, "_resolve_module", return_value=(coordinator, module)):
        menu = await flow.async_step_init()
        assert menu["type"] == "menu"
        assert menu["step_id"] == "confirm_power_cycle"
        assert set(menu["menu_options"]) == {"power_cycle", "ignore"}
        assert menu["description_placeholders"]["channel"] == "1"
        assert "Neighbor" in menu["description_placeholders"]["others"]
        result = await flow.async_step_power_cycle()
    coordinator.client.power_cycle_channel.assert_awaited_once_with(1)
    assert result["type"] == "create_entry"


async def test_room_controller_comm_timeout_offers_ignore(hass: HomeAssistant) -> None:
    """F1 on a room controller shows an info step (no power cycle) and ignores."""
    module = SmartController(uid="MOD-1", addr=5, typ=b"\x01\x02", name="Living")
    module.health.value = 0x01  # F1
    coordinator = MagicMock()
    flow = _flow(hass)
    with (
        patch.object(repairs, "_resolve_module", return_value=(coordinator, module)),
        patch.object(repairs.ir, "async_ignore_issue") as ignore,
    ):
        form = await flow.async_step_init()
        assert form["type"] == "form"
        assert form["step_id"] == "room_controller_unreachable"
        # No channel power cycle is offered for a 230 V-supplied room controller.
        assert "channel" not in form["description_placeholders"]
        coordinator.client.power_cycle_channel.assert_not_called()
        result = await flow.async_step_room_controller_unreachable({})
    ignore.assert_called_once_with(hass, repairs.DOMAIN, "module_fault_MOD-1", True)
    assert result["type"] == "abort"
    assert result["reason"] == "ignored"


async def test_ignore_step_ignores_issue(hass: HomeAssistant) -> None:
    """The ignore menu option ignores the issue via the issue registry."""
    flow = _flow(hass)
    with patch.object(repairs.ir, "async_ignore_issue") as ignore:
        result = await flow.async_step_ignore()
    ignore.assert_called_once_with(hass, repairs.DOMAIN, "module_fault_MOD-1", True)
    assert result["type"] == "abort"
    assert result["reason"] == "ignored"


async def test_cleared_fault_completes_flow(hass: HomeAssistant) -> None:
    """If the fault already cleared, the flow completes so HA drops the issue."""
    module = _module()
    module.health.value = 0
    flow = _flow(hass)
    with patch.object(repairs, "_resolve_module", return_value=(MagicMock(), module)):
        result = await flow.async_step_init()
    assert result["type"] == "create_entry"


def _issue(hass: HomeAssistant) -> None:
    """Create the issue the stub flow belongs to."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        "module_fault_MOD-1",
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="module_fault",
        data={"entry_id": "e", "module_uid": "MOD-1"},
    )


@pytest.mark.parametrize(
    ("entry_state", "issue_kept"),
    [
        pytest.param(None, False, id="entry_deleted"),
        pytest.param(ConfigEntryState.LOADED, False, id="module_removed"),
        pytest.param(ConfigEntryState.NOT_LOADED, True, id="hub_unloaded"),
    ],
)
async def test_unavailable_module_aborts(
    hass: HomeAssistant, entry_state: ConfigEntryState | None, issue_kept: bool
) -> None:
    """An unresolvable module aborts; the issue stays only while the hub is unloaded."""
    if entry_state is not None:
        MockConfigEntry(domain=DOMAIN, entry_id="e", state=entry_state).add_to_hass(
            hass
        )
    _issue(hass)
    flow = _flow(hass)
    with patch.object(repairs, "_resolve_module", return_value=None):
        result = await flow.async_step_init()
    assert result["type"] == "abort"
    assert result["reason"] == "module_unavailable"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "module_fault_MOD-1")
    assert (issue is not None) is issue_kept


@pytest.mark.parametrize(
    ("step", "method"),
    [
        pytest.param("async_step_restart", "module_restart", id="restart"),
        pytest.param("async_step_power_cycle", "power_cycle_channel", id="power_cycle"),
    ],
)
async def test_failed_command_aborts(
    hass: HomeAssistant, step: str, method: str
) -> None:
    """A bus command that fails aborts the flow with its cause."""
    module = _module(addr=5)
    router = Router(uid="R")
    router.modules = [module]
    router.chan_list = [[5], [], [], []]
    coordinator = MagicMock()
    coordinator.router = router
    setattr(
        coordinator.client,
        method,
        AsyncMock(side_effect=HabitronTimeoutError("no answer")),
    )
    flow = _flow(hass)
    with patch.object(repairs, "_resolve_module", return_value=(coordinator, module)):
        result = await getattr(flow, step)()
    assert result["type"] == "abort"
    assert result["reason"] == "command_failed"
    assert result["description_placeholders"] == {"error": "no answer"}


async def test_power_cycle_alone_on_its_channel(hass: HomeAssistant) -> None:
    """Without peers the confirm step has no list of other modules."""
    module = _module(addr=5)
    module.health.value = 0x01
    router = Router(uid="R")
    router.modules = [module]
    router.chan_list = [[5], [], [], []]
    coordinator = MagicMock()
    coordinator.router = router
    flow = _flow(hass)
    with patch.object(repairs, "_resolve_module", return_value=(coordinator, module)):
        menu = await flow.async_step_init()
    assert menu["step_id"] == "confirm_power_cycle_alone"
    assert menu["description_placeholders"] == {"module": "Mod", "channel": "1"}


async def test_power_cycle_unknown_channel_aborts(hass: HomeAssistant) -> None:
    """F1 on a module without a mapped channel aborts instead of guessing."""
    module = _module(addr=5)
    module.health.value = 0x01
    router = Router(uid="R")
    router.modules = [module]
    router.chan_list = [[], [], [], []]
    coordinator = MagicMock()
    coordinator.router = router
    flow = _flow(hass)
    with patch.object(repairs, "_resolve_module", return_value=(coordinator, module)):
        result = await flow.async_step_init()
    assert result["type"] == "abort"
    assert result["reason"] == "channel_unknown"
