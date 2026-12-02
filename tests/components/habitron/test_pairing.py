"""Tests for the pairing with the SmartHub app (discovery, secret, issues)."""

import socket
from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import HabitronAuthError, HabitronConnectionError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.habitron import pairing
from custom_components.habitron.config_flow import (
    CannotConnect,
    HostNotFound,
    _async_validate_paired,
    validate_input,
)
from custom_components.habitron.const import (
    CONF_DEFAULT_HOST,
    DOMAIN,
    KEY_PAIRING,
    KEY_TOKEN,
)
from custom_components.habitron.coordinator import HbtnCoordinator
from homeassistant.config_entries import SOURCE_HASSIO, SOURCE_SSDP, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
from homeassistant.helpers.update_coordinator import UpdateFailed

from .const import MOCK_CONFIG_DATA, MOCK_HOST, MOCK_MAC, MOCK_SMHUB_INFO, MOCK_UID

SECRET = bytes(range(32)).hex()
NEW_SECRET = bytes(range(1, 33)).hex()


def _discovery(**override: str) -> HassioServiceInfo:
    config = {"key_id": "630dcd29", "secret": SECRET, "mac": MOCK_MAC}
    config.update(override)
    return HassioServiceInfo(
        config={"smarthub": config}, name="Smart Hub", slug="smart_hub", uuid="1"
    )


async def _discover(hass: HomeAssistant, info: HassioServiceInfo) -> dict:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_HASSIO}, data=info
    )


# ---------- helpers ----------


def test_clean_mac() -> None:
    """Separators go, letters are lower case, as in the unique id."""
    assert pairing.clean_mac("AA:BB-cc:DD:EE:FF") == "aabbccddeeff"


@pytest.mark.parametrize(
    ("secret", "valid"),
    [(SECRET, True), ("ab", False), ("zz" * 32, False), (None, False), (5, False)],
)
def test_valid_secret(secret: object, valid: bool) -> None:
    """Only 32 bytes in hex count as a secret."""
    assert pairing.valid_secret(secret) is valid


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({}, None),
        ({KEY_PAIRING: ""}, None),
        ({KEY_PAIRING: "nonsense"}, None),
        ({KEY_PAIRING: SECRET}, bytes(range(32))),
    ],
)
def test_entry_secret(data: dict, expected: bytes | None) -> None:
    """A missing or broken secret means no pairing."""
    entry = MagicMock()
    entry.data = data
    assert pairing.entry_secret(entry) == expected


@pytest.mark.parametrize(
    ("is_addon", "hub_pairs", "data", "raised"),
    [
        (True, False, {}, True),
        (True, False, {KEY_PAIRING: SECRET}, False),
        (True, True, {}, False),
        (False, False, {}, False),
    ],
)
async def test_hub_update_issue(
    hass: HomeAssistant, is_addon: bool, hub_pairs: bool, data: dict, raised: bool
) -> None:
    """Old app on this machine without secret: ask for a hub update."""
    entry = MockConfigEntry(domain=DOMAIN, title="Hub", data=data)
    entry.add_to_hass(hass)
    issue_id = f"{pairing.ISSUE_HUB_UPDATE}_{entry.entry_id}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=pairing.ISSUE_HUB_UPDATE,
    )
    pairing.async_check_hub_pairing(hass, entry, is_addon, hub_pairs, "3.6.7")
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert (issue is not None) is raised
    if raised:
        assert issue.translation_placeholders == {"name": "Hub", "version": "3.6.7"}


# ---------- discovery ----------


@pytest.mark.usefixtures("setup_homeassistant")
async def test_discovery_pairs_the_known_hub(hass: HomeAssistant) -> None:
    """The entry of this hub gets the secret without any question."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=MOCK_UID, data=MOCK_CONFIG_DATA)
    entry.add_to_hass(hass)
    result = await _discover(hass, _discovery())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[KEY_PAIRING] == SECRET
    assert entry.data[CONF_HOST] == MOCK_CONFIG_DATA[CONF_HOST]
    # A reset on the hub hands a new secret over.
    await _discover(hass, _discovery(secret=NEW_SECRET))
    assert entry.data[KEY_PAIRING] == NEW_SECRET


@pytest.mark.usefixtures("setup_homeassistant")
async def test_discovery_pairs_the_local_entry_with_an_older_id(
    hass: HomeAssistant,
) -> None:
    """An entry keyed by serial or host is the local hub all the same."""
    local = MockConfigEntry(
        domain=DOMAIN,
        unique_id="HBT-123456",
        data={CONF_HOST: CONF_DEFAULT_HOST, KEY_TOKEN: ""},
    )
    remote = MockConfigEntry(
        domain=DOMAIN, unique_id="other", data={CONF_HOST: MOCK_HOST, KEY_TOKEN: ""}
    )
    local.add_to_hass(hass)
    remote.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_schedule_reload"):
        result = await _discover(hass, _discovery())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert local.data[KEY_PAIRING] == SECRET
    assert local.unique_id == MOCK_UID
    assert KEY_PAIRING not in remote.data


@pytest.mark.usefixtures("setup_homeassistant")
@pytest.mark.parametrize(
    "override", [{"mac": ""}, {"secret": "short"}, {"secret": "zz" * 32}]
)
async def test_discovery_with_bad_data_aborts(
    hass: HomeAssistant, override: dict[str, str]
) -> None:
    """Incomplete pairing data is not taken."""
    result = await _discover(hass, _discovery(**override))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_discovery"


@pytest.mark.usefixtures("setup_homeassistant", "mock_coordinator_setup")
async def test_discovery_adds_a_new_hub(hass: HomeAssistant) -> None:
    """Without an entry the hub is confirmed and added with its secret."""
    result = await _discover(hass, _discovery())
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "hub_pairing_confirm"
    hub_info = AsyncMock(side_effect=[HabitronAuthError("refused"), MOCK_SMHUB_INFO])
    with (
        patch("custom_components.habitron.config_flow._async_hub_info", new=hub_info),
        patch(
            "custom_components.habitron.config_flow.network.async_get_source_ip",
            new=AsyncMock(return_value="192.168.1.10"),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "smarthub"
    assert result["data"] == {
        CONF_HOST: CONF_DEFAULT_HOST,
        KEY_TOKEN: "",
        KEY_PAIRING: SECRET,
    }
    assert result["result"].unique_id == MOCK_UID
    assert hub_info.await_args.args == ("192.168.1.10", bytes(range(32)))


# ---------- client and refusals ----------


async def test_client_signs_with_the_entry_secret(hass: HomeAssistant) -> None:
    """The client gets the stored secret."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={**MOCK_CONFIG_DATA, KEY_PAIRING: SECRET}
    )
    hass.data.setdefault("integrations", {})["habitron"] = MagicMock(
        manifest={"version": "3.4.3"}
    )
    coord = HbtnCoordinator(hass, entry)
    with (
        patch("custom_components.habitron.coordinator.HabitronClient") as client_cls,
        patch(
            "custom_components.habitron.coordinator.get_host_ip",
            new=AsyncMock(return_value=MOCK_HOST),
        ),
        patch(
            "custom_components.habitron.coordinator.network.async_get_source_ip",
            new=AsyncMock(return_value="192.168.1.10"),
        ),
    ):
        client_cls.return_value.connect = AsyncMock()
        await coord._async_connect()
    assert client_cls.call_args.kwargs == {"secret": bytes(range(32))}


async def test_refused_update_raises_and_clears_the_issue(
    hass: HomeAssistant,
) -> None:
    """A refusal raises the issue, the next good update clears it."""
    entry = MockConfigEntry(domain=DOMAIN, title="Hub", data=MOCK_CONFIG_DATA)
    entry.add_to_hass(hass)
    hass.data.setdefault("integrations", {})["habitron"] = MagicMock(
        manifest={"version": "3.4.3"}
    )
    coord = HbtnCoordinator(hass, entry)
    coord._client = AsyncMock()
    coord.update = AsyncMock()  # type: ignore[method-assign]
    coord.async_system_update = AsyncMock(  # type: ignore[method-assign]
        side_effect=[HabitronAuthError("refused"), HabitronConnectionError("x"), 1]
    )
    issues = ir.async_get(hass)
    issue_id = f"{pairing.ISSUE_REFUSED}_{entry.entry_id}"

    with pytest.raises(UpdateFailed) as exc_info:
        await coord._async_update_data()
    assert exc_info.value.translation_key == "pairing_refused"
    assert issues.async_get_issue(DOMAIN, issue_id) is not None
    # Another error says nothing about the pairing: the issue stays.
    with pytest.raises(UpdateFailed):
        await coord._async_update_data()
    assert issues.async_get_issue(DOMAIN, issue_id) is not None
    await coord._async_update_data()
    assert issues.async_get_issue(DOMAIN, issue_id) is None
    assert coord.auth_refused is False


async def test_setup_refused_marks_retry_with_issue(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_config_entry: MockConfigEntry,
    mock_habitron_client: MagicMock,
    mock_ws_provider: MagicMock,
) -> None:
    """A refused setup is retried and raises the issue."""
    mock_config_entry.add_to_hass(hass)
    issue_id = f"{pairing.ISSUE_REFUSED}_{mock_config_entry.entry_id}"
    with patch(
        "custom_components.habitron.coordinator.HbtnCoordinator.async_setup",
        side_effect=HabitronAuthError("refused"),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None


@pytest.mark.parametrize(("flag", "pairs"), [(True, True), (None, False)])
async def test_hub_info_tells_whether_it_pairs(
    hass: HomeAssistant, flag: bool | None, pairs: bool
) -> None:
    """The hub says in its info that it pairs."""
    hass.data.setdefault("integrations", {})["habitron"] = MagicMock(
        manifest={"version": "3.4.3"}
    )
    coord = HbtnCoordinator(hass, MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG_DATA))
    info = {**MOCK_SMHUB_INFO, "software": {**MOCK_SMHUB_INFO["software"]}}
    if flag is not None:
        info["software"]["pairing"] = flag
    coord._client = AsyncMock()
    coord._client.get_smhub_info = AsyncMock(return_value=info)
    await coord._async_read_hub_info()
    assert coord.hub_pairs is pairs


# ---------- paired entries in the other flows ----------


async def test_discovery_without_mac_pairs_the_local_entry(
    hass: HomeAssistant, setup_homeassistant: None
) -> None:
    """A hub without LAN port reports no MAC; its local entry is paired."""
    local = MockConfigEntry(
        domain=DOMAIN, unique_id="HBT-1", data={CONF_HOST: CONF_DEFAULT_HOST}
    )
    local.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_schedule_reload"):
        result = await _discover(hass, _discovery(mac=""))
    assert result["reason"] == "already_configured"
    assert local.data[KEY_PAIRING] == SECRET
    assert local.unique_id == "HBT-1"
    # Discovery repeats on every start: the same secret reloads nothing.
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        result = await _discover(hass, _discovery(mac=""))
    assert result["reason"] == "already_configured"
    reload.assert_not_called()


@pytest.mark.usefixtures("setup_homeassistant", "mock_coordinator_setup")
async def test_newest_pairing_discovery_wins(hass: HomeAssistant) -> None:
    """A confirm form with an older secret gives way to the new one."""
    first = await _discover(hass, _discovery())
    assert first["step_id"] == "hub_pairing_confirm"
    second = await _discover(hass, _discovery(secret=NEW_SECRET))
    assert second["step_id"] == "hub_pairing_confirm"
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["flow_id"] for flow in flows] == [second["flow_id"]]


@pytest.mark.usefixtures("setup_homeassistant", "mock_habitron_client")
@pytest.mark.parametrize(
    ("host", "signed"), [("192.168.1.10", True), (MOCK_HOST, False)]
)
async def test_ssdp_probe_of_the_local_hub_is_signed(
    hass: HomeAssistant, host: str, signed: bool
) -> None:
    """A paired hub refuses unsigned probes and asks for an update."""
    local = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_UID,
        data={CONF_HOST: CONF_DEFAULT_HOST, KEY_TOKEN: "", KEY_PAIRING: SECRET},
    )
    local.add_to_hass(hass)
    hub_mac = AsyncMock(return_value=None)
    with patch("custom_components.habitron.config_flow._async_hub_mac", new=hub_mac):
        await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_SSDP},
            data=SsdpServiceInfo(
                ssdp_usn="uuid:1::urn:habitron-com:device:SmartHub:1",
                ssdp_st="urn:habitron-com:device:SmartHub:1",
                ssdp_location=f"http://{host}:80/desc.xml",
                upnp={},
            ),
        )
    assert hub_mac.await_args.args == (host, bytes(range(32)) if signed else None)


async def test_removed_entry_drops_its_issues(hass: HomeAssistant) -> None:
    """No pairing issue outlives its entry."""
    entry = MockConfigEntry(domain=DOMAIN, title="Hub", data=MOCK_CONFIG_DATA)
    entry.add_to_hass(hass)
    pairing.async_report_refused(hass, entry)
    pairing.async_check_hub_pairing(hass, entry, True, False, "3.6.7")
    issues = ir.async_get(hass)
    assert len(issues.issues) == 2
    await hass.config_entries.async_remove(entry.entry_id)
    assert not issues.issues


@pytest.mark.parametrize(
    ("raised", "error"),
    [
        (OSError("down"), CannotConnect),
        (HabitronAuthError("refused"), CannotConnect),
        (socket.gaierror("dns"), HostNotFound),
    ],
)
async def test_validate_paired_errors(raised: Exception, error: type) -> None:
    """Probe errors of a paired entry map like the unsigned ones."""
    with (
        patch(
            "custom_components.habitron.config_flow._async_hub_info",
            new=AsyncMock(side_effect=raised),
        ),
        pytest.raises(error),
    ):
        await _async_validate_paired(MOCK_HOST, bytes(range(32)))


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        (MOCK_SMHUB_INFO, {"title": "smarthub", "mac": MOCK_UID}),
        ({}, {"title": MOCK_HOST, "mac": None}),
    ],
)
async def test_validate_paired_reads_name_and_mac(info: dict, expected: dict) -> None:
    """Title and MAC come from the signed hub info."""
    hub_info = AsyncMock(return_value=info)
    with patch("custom_components.habitron.config_flow._async_hub_info", new=hub_info):
        assert await _async_validate_paired(MOCK_HOST, bytes(range(32))) == expected
    assert hub_info.await_args.args == (MOCK_HOST, bytes(range(32)))


async def test_validate_input_signs_for_a_paired_entry(hass: HomeAssistant) -> None:
    """With a secret the unsigned connection test is skipped."""
    probe = AsyncMock(return_value={"title": "t", "mac": None})
    unsigned = AsyncMock()
    with (
        patch(
            "custom_components.habitron.config_flow._async_validate_paired", new=probe
        ),
        patch("custom_components.habitron.config_flow.test_connection", new=unsigned),
        patch(
            "custom_components.habitron.config_flow.network.async_get_enabled_source_ips",
            new=AsyncMock(return_value=["192.168.1.10"]),
        ),
    ):
        data = {CONF_HOST: "192.168.1.10"}
        assert await validate_input(hass, data, bytes(range(32))) == probe.return_value
    assert data[CONF_HOST] == CONF_DEFAULT_HOST
    unsigned.assert_not_awaited()


async def test_reconfigure_and_options_keep_the_pairing(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh: AsyncMock,
) -> None:
    """Both flows probe with the stored secret and keep it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_UID,
        data={**MOCK_CONFIG_DATA, KEY_PAIRING: SECRET},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    validate = AsyncMock(return_value={"title": "t", "mac": None})
    new_input = {CONF_HOST: MOCK_HOST, KEY_TOKEN: "x"}
    with (
        patch("custom_components.habitron.config_flow.validate_input", new=validate),
        patch.object(hass.config_entries, "async_reload", return_value=True),
    ):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        await hass.config_entries.options.async_configure(
            result["flow_id"], user_input=new_input
        )
        await hass.async_block_till_done()
        assert entry.data[KEY_PAIRING] == SECRET
        result = await entry.start_reconfigure_flow(hass)
        await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=new_input
        )
        await hass.async_block_till_done()
    assert entry.data[KEY_PAIRING] == SECRET
    assert [c.args[2] for c in validate.await_args_list] == [bytes(range(32))] * 2
