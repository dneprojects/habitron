"""Tests for the Habitron coordinator."""

from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import (
    Diagnostic,
    HabitronAuthError,
    HabitronBusError,
    HabitronConnectionError,
    HabitronError,
    HabitronProtocolError,
    HabitronTimeoutError,
    Module,
    Router,
    SmartHub,
)
import pytest

from custom_components.habitron.const import DOMAIN, SCAN_INTERVAL
from custom_components.habitron.coordinator import (
    FW_POLL_INTERVAL,
    HbtnCoordinator,
    HbtnFirmwareCoordinator,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import UpdateFailed

from .const import MOCK_HOST


def _make_coord(hass: HomeAssistant) -> HbtnCoordinator:
    """Build a coordinator with the bus refresh and host readings stubbed.

    The coordinator owns the connection now, so there is no transport to swap;
    only the two calls a tick makes are replaced.
    """
    entry = MagicMock()
    entry.data = {"host": "192.168.1.50"}
    coord = HbtnCoordinator(hass, entry)
    coord._client = AsyncMock()
    coord.async_system_update = AsyncMock(return_value=4711)  # type: ignore[method-assign]
    coord.update = AsyncMock()  # type: ignore[method-assign]
    return coord


async def test_coordinator_normal_update(hass: HomeAssistant) -> None:
    """``_async_update_data`` returns the compact status and forwards to the library."""
    coord = _make_coord(hass)
    result = await coord._async_update_data()
    assert result.crc == 4711
    coord.async_system_update.assert_awaited_once()


async def test_host_state_travels_in_the_coordinator_data(hass: HomeAssistant) -> None:
    """A host failure has to change the data, or no entity hears about it.

    ``always_update=False`` fans out to the entities only when the returned
    data differs from the previous tick. On a quiet bus the status CRC does not
    move, so a host state that lived outside the data would leave the hub's
    readings showing a stale value as if it were live.
    """
    coord = _make_coord(hass)
    healthy = await coord._async_update_data()
    assert healthy.host_readings_ok is True

    # The real host refresh, with the library failing: the flag is set by the
    # production path, not by the test.
    del coord.update
    with patch(
        "custom_components.habitron.coordinator.async_refresh_hub",
        new=AsyncMock(side_effect=HabitronError("boom")),
    ):
        stale = await coord._async_update_data()
    assert stale.host_readings_ok is False
    assert stale != healthy, "same data despite a failed host poll: no fanout"


async def test_coordinator_change_detection(hass: HomeAssistant) -> None:
    """``always_update`` is False so the heartbeat only fans out on changes."""
    coord = _make_coord(hass)
    assert coord.always_update is False


async def test_coordinator_uses_fixed_scan_interval(hass: HomeAssistant) -> None:
    """The coordinator's interval is the integration's hard-coded SCAN_INTERVAL."""
    coord = _make_coord(hass)
    assert coord.update_interval == SCAN_INTERVAL


@pytest.mark.parametrize(
    ("configured", "source_ip_calls", "dns_calls"),
    [
        pytest.param(MOCK_HOST, 0, 0, id="literal-ip"),
        pytest.param("local", 1, 0, id="local-sentinel"),
        pytest.param("smarthub.local", 0, 1, id="hostname"),
    ],
)
async def test_host_resolution(
    hass: HomeAssistant, configured: str, source_ip_calls: int, dns_calls: int
) -> None:
    """A literal address is used as-is; the sentinel and a name are resolved."""
    entry = MagicMock()
    entry.data = {"host": configured}
    coord = HbtnCoordinator(hass, entry)
    with (
        patch(
            "custom_components.habitron.coordinator.network.async_get_source_ip",
            new=AsyncMock(return_value=MOCK_HOST),
        ) as source_ip,
        patch(
            "custom_components.habitron.coordinator.get_host_ip",
            new=AsyncMock(return_value=MOCK_HOST),
        ) as host_ip,
    ):
        assert await coord._async_resolve_host() == MOCK_HOST

    assert source_ip.await_count == source_ip_calls
    assert host_ip.await_count == dns_calls


async def test_host_readings_reach_the_hub_members(hass: HomeAssistant) -> None:
    """The library writes the readings; the coordinator only drives the poll."""
    entry = MagicMock()
    entry.data = {"host": MOCK_HOST}
    coord = HbtnCoordinator(hass, entry)
    coord._client = AsyncMock()
    coord.hub.diags = [Diagnostic(name="CPU load", nmbr=0, type=10)]

    async def _apply(client: object, hub: SmartHub, *, hbtn_version: str) -> None:
        hub.diags[0].value = 12.0
        hub.host_valid = True

    with patch("custom_components.habitron.coordinator.async_refresh_hub", new=_apply):
        await coord.update()

    assert coord.hub.diags[0].value == 12.0
    assert coord.host_readings_ok is True


@pytest.mark.parametrize(
    ("side_effect", "expected_key", "placeholders"),
    [
        (TimeoutError("hub silent"), "update_timeout", None),
        (HabitronTimeoutError("no response"), "update_timeout", None),
        (OSError("dns down"), "update_network_error", {"error": "dns down"}),
        (
            HabitronConnectionError("bus down"),
            "update_network_error",
            {"error": "bus down"},
        ),
        # The hub answered, but the answer was unusable.
        (
            HabitronProtocolError("bad marker"),
            "update_protocol_error",
            {"error": "bad marker"},
        ),
        (
            HabitronBusError("router error"),
            "update_protocol_error",
            {"error": "router error"},
        ),
    ],
)
async def test_update_translates_poll_failures(
    hass: HomeAssistant,
    side_effect: Exception,
    expected_key: str,
    placeholders: dict[str, str] | None,
) -> None:
    """A failed poll raises ``UpdateFailed`` with a translated reason and its cause."""
    coord = _make_coord(hass)
    coord.async_system_update.side_effect = side_effect
    with pytest.raises(UpdateFailed) as exc_info:
        await coord._async_update_data()
    assert exc_info.value.translation_key == expected_key
    assert exc_info.value.translation_placeholders == placeholders


async def test_router_system_error_raises_and_clears_a_repair_issue(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """An active fault is an ERROR issue naming the hub; a healthy poll clears it."""
    coord = _make_coord(hass)
    coord.entry.title = "Living room hub"
    coord.router = Router(uid="rt_1", sys_ok=False)
    coord.client.get_module_errors.return_value = {}

    data = await coord._async_update_data()
    issue = issue_registry.async_get_issue(DOMAIN, "router_system_error_rt_1")
    assert data.sys_ok is False
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.ERROR
    assert issue.translation_placeholders == {"name": "Living room hub", "errors": "-"}

    coord.router.sys_ok = True
    assert (await coord._async_update_data()).sys_ok is True
    assert issue_registry.async_get_issue(DOMAIN, "router_system_error_rt_1") is None


@pytest.mark.parametrize(
    ("module_errors", "expected"),
    [
        pytest.param(
            AsyncMock(return_value={19: 0x01}),
            "- 19 Office guests: F1 Timeout Modulkommunikation",
            id="named-module",
        ),
        pytest.param(
            AsyncMock(return_value={19: 0x01, 40: 0x12}),
            "- 19 Office guests: F1 Timeout Modulkommunikation\n"
            "- 40: F2 Fehler Modulkommunikation, F16 Fehler Leistungsteil",
            id="unknown-module-two-faults",
        ),
        pytest.param(
            AsyncMock(side_effect=HabitronError("no answer")),
            "-",
            id="error-list-unreadable",
        ),
    ],
)
async def test_router_issue_lists_the_module_faults(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    module_errors: AsyncMock,
    expected: str,
) -> None:
    """The issue shows the router's module faults like the hub does."""
    coord = _make_coord(hass)
    coord.router = Router(uid="rt_1", sys_ok=False)
    coord.router.modules = [MagicMock(addr=19)]
    coord.router.modules[0].name = "Office guests"
    coord.client.get_module_errors = module_errors

    await coord._async_update_data()

    issue = issue_registry.async_get_issue(DOMAIN, "router_system_error_rt_1")
    assert issue is not None
    assert issue.translation_placeholders["errors"] == expected


async def test_router_module_errors_are_read_once_per_fault(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Reading the errors switches the router, so it happens once per fault."""
    coord = _make_coord(hass)
    coord.router = Router(uid="rt_1", sys_ok=False)
    coord.client.get_module_errors.return_value = {19: 0x01}

    await coord._async_update_data()
    await coord._async_update_data()
    assert coord.client.get_module_errors.await_count == 1

    coord.router.sys_ok = True
    await coord._async_update_data()
    coord.router.sys_ok = False
    await coord._async_update_data()
    assert coord.client.get_module_errors.await_count == 2
    issue = issue_registry.async_get_issue(DOMAIN, "router_system_error_rt_1")
    assert issue is not None
    assert (
        issue.translation_placeholders["errors"]
        == "- 19: F1 Timeout Modulkommunikation"
    )


async def test_router_issue_is_cleared_on_unload(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """No later tick can clear the issue of a removed entry."""
    coord = _make_coord(hass)
    coord.router = Router(uid="rt_1", sys_ok=False)
    coord.client.get_module_errors.return_value = {}
    await coord._async_update_data()
    assert issue_registry.async_get_issue(DOMAIN, "router_system_error_rt_1")

    coord.async_clear_router_issue()
    assert issue_registry.async_get_issue(DOMAIN, "router_system_error_rt_1") is None


@pytest.mark.parametrize(
    ("side_effect", "expected_key", "placeholders"),
    [
        (TimeoutError("silent"), "connect_timeout", None),
        (HabitronTimeoutError("silent"), "connect_timeout", None),
        (ConnectionRefusedError("refused"), "connect_refused", {"error": "refused"}),
        (OSError("dns down"), "connect_error", {"error": "dns down"}),
        (HabitronConnectionError("glitch"), "connect_error", {"error": "glitch"}),
        (HabitronAuthError("refused"), "pairing_refused", None),
    ],
)
async def test_setup_translates_connection_errors(
    hass: HomeAssistant,
    side_effect: Exception,
    expected_key: str,
    placeholders: dict[str, str] | None,
) -> None:
    """A connect or build failure becomes a translated ``ConfigEntryNotReady``."""
    coord = _make_coord(hass)
    with (
        patch.object(
            HbtnCoordinator, "async_setup", new=AsyncMock(side_effect=side_effect)
        ),
        patch("custom_components.habitron.coordinator.async_report_refused"),
        pytest.raises(ConfigEntryNotReady) as exc_info,
    ):
        await coord._async_setup()
    assert exc_info.value.translation_key == expected_key
    assert exc_info.value.translation_placeholders == placeholders


# ---------- HbtnFirmwareCoordinator ----------


def _make_fw_status(resp: bytes = b"1.0.0\n2.0.0") -> MagicMock:
    """Stub status parent with a router + one module, both read via handle_firmware."""
    status = MagicMock()
    router = Router(uid="ROUTER-1", name="Router")
    router.modules = [Module(uid="MOD-1", addr=5, typ=b"\x01\x02", name="Mod 1")]
    status.router = router
    status.handle_firmware = AsyncMock(return_value=resp)
    return status


async def test_fw_coordinator_uses_slow_interval(hass: HomeAssistant) -> None:
    """The firmware coordinator runs on the dedicated FW_POLL_INTERVAL."""
    coord = HbtnFirmwareCoordinator(hass, MagicMock(), _make_fw_status())
    assert coord.update_interval == FW_POLL_INTERVAL


async def test_fw_coordinator_reads_one_target_per_cycle(hass: HomeAssistant) -> None:
    """Each refresh reads a single target and records its versions."""
    status = _make_fw_status()
    coord = HbtnFirmwareCoordinator(hass, MagicMock(), status)
    data = await coord._async_update_data()
    assert data == {"ROUTER-1": ("1.0.0", "2.0.0")}
    status.handle_firmware.assert_awaited_once_with(0)


async def test_fw_coordinator_round_robin_wraps(hass: HomeAssistant) -> None:
    """Successive refreshes rotate router -> module -> router."""
    status = _make_fw_status()
    coord = HbtnFirmwareCoordinator(hass, MagicMock(), status)
    await coord._async_update_data()
    await coord._async_update_data()
    await coord._async_update_data()
    assert [c.args[0] for c in status.handle_firmware.await_args_list] == [0, 5, 0]
    assert coord.data["MOD-1"] == ("1.0.0", "2.0.0")


async def test_fw_coordinator_empty_response_keeps_data(hass: HomeAssistant) -> None:
    """An empty (crc-unchanged) response records nothing for that target."""
    coord = HbtnFirmwareCoordinator(hass, MagicMock(), _make_fw_status(resp=b""))
    assert await coord._async_update_data() == {}


async def test_fw_coordinator_read_error_is_swallowed(hass: HomeAssistant) -> None:
    """A bus error during a firmware read does not fail the refresh."""
    status = _make_fw_status()
    status.handle_firmware = AsyncMock(side_effect=OSError("bus"))
    coord = HbtnFirmwareCoordinator(hass, MagicMock(), status)
    assert await coord._async_update_data() == {}  # no raise


async def test_fw_coordinator_library_error_is_swallowed(hass: HomeAssistant) -> None:
    """A client timeout during a firmware read does not fail the refresh."""
    status = _make_fw_status()
    status.handle_firmware = AsyncMock(side_effect=HabitronTimeoutError("no response"))
    coord = HbtnFirmwareCoordinator(hass, MagicMock(), status)
    assert await coord._async_update_data() == {}  # no raise
