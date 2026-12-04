"""Tests for the Habitron config flow."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import HabitronConnectionError, HabitronError, HabitronTimeoutError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.habitron.config_flow import (
    DISCOVERY_MESSAGE,
    DISCOVERY_PORT,
    CannotConnect,
    ConfigFlow,
    HostNotFound,
    UDPDiscoveryProtocol,
    _async_hub_mac,
    _own_ips,
    validate_input,
)
from custom_components.habitron.const import CONF_DEFAULT_HOST, DOMAIN
from homeassistant import config_entries
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.ssdp import (
    ATTR_UPNP_SERIAL,
    ATTR_UPNP_UDN,
    SsdpServiceInfo,
)

from .conftest import fake_gethostbyname
from .const import (
    MOCK_CONFIG_DATA,
    MOCK_HOST,
    MOCK_HOST_HOSTNAME,
    MOCK_NAME,
    MOCK_SERIAL,
    MOCK_UDN,
    MOCK_UID,
)

_SSDP = SsdpServiceInfo(
    ssdp_usn=f"{MOCK_UDN}::urn:habitron-com:device:SmartHub:1",
    ssdp_st="urn:habitron-com:device:SmartHub:1",
    ssdp_location=f"http://{MOCK_HOST}:80/desc.xml",
    upnp={ATTR_UPNP_UDN: MOCK_UDN},
)


async def test_user_flow_success(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh,
) -> None:
    """The manual user flow creates an entry when the hub responds."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=MOCK_CONFIG_DATA,
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == MOCK_NAME
    assert result["data"] == MOCK_CONFIG_DATA


async def test_user_flow_cannot_connect(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """A failing connect probe surfaces ``cannot_connect``."""
    mock_habitron_client.return_value = (False, "")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=MOCK_CONFIG_DATA,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """An identical config aborts with ``already_configured``.

    The user step falls back to ``habitron_{host}`` for the unique id
    when no UDP probe response arrives, so we register an existing
    entry with that same id to trigger the abort path.
    """
    MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=f"habitron_{MOCK_HOST}",
        data=MOCK_CONFIG_DATA,
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=MOCK_CONFIG_DATA,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_ssdp_discovery_with_udn(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh,
) -> None:
    """SSDP discovery prefers the UDN as unique id."""
    discovery = SsdpServiceInfo(
        ssdp_usn=f"{MOCK_UDN}::urn:habitron-com:device:SmartHub:1",
        ssdp_st="urn:habitron-com:device:SmartHub:1",
        ssdp_location=f"http://{MOCK_HOST}:80/desc.xml",
        upnp={ATTR_UPNP_UDN: MOCK_UDN},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=discovery,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"

    # Confirm step
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id == MOCK_UDN


async def test_ssdp_discovery_serial_fallback(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh,
) -> None:
    """When no UDN, the UPnP serialNumber is used."""
    discovery = SsdpServiceInfo(
        ssdp_usn="dummy::urn:habitron-com:device:SmartHub:1",
        ssdp_st="urn:habitron-com:device:SmartHub:1",
        ssdp_location=f"http://{MOCK_HOST}:80/desc.xml",
        upnp={ATTR_UPNP_SERIAL: MOCK_SERIAL},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=discovery,
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.unique_id == MOCK_SERIAL


async def test_ssdp_legacy_unique_id_migrated(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """A pre-existing host-based entry gets migrated on rediscovery."""
    legacy_entry = MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=f"habitron_{MOCK_HOST}",
        data=MOCK_CONFIG_DATA,
    )
    legacy_entry.add_to_hass(hass)

    discovery = SsdpServiceInfo(
        ssdp_usn=f"{MOCK_UDN}::urn:habitron-com:device:SmartHub:1",
        ssdp_st="urn:habitron-com:device:SmartHub:1",
        ssdp_location=f"http://{MOCK_HOST}:80/desc.xml",
        upnp={ATTR_UPNP_UDN: MOCK_UDN},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=discovery,
    )
    # Old host-based entry should already have been rewritten and the
    # flow aborted as "already configured" against the new id.
    await hass.async_block_till_done()
    assert legacy_entry.unique_id == MOCK_UDN
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_ssdp_update_keeps_the_local_sentinel(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """A hub stored as ``local`` is not rewritten to the discovered own IP."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=MOCK_UID,
        data={CONF_HOST: CONF_DEFAULT_HOST, "websock_token": ""},
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.habitron.config_flow._async_hub_mac",
            new=AsyncMock(return_value=MOCK_UID),
        ),
        patch(
            "custom_components.habitron.config_flow.network."
            "async_get_enabled_source_ips",
            new=AsyncMock(return_value=[MOCK_HOST]),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_SSDP}, data=_SSDP
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == CONF_DEFAULT_HOST


@pytest.mark.parametrize(
    ("state", "reloads"),
    [
        pytest.param(config_entries.ConfigEntryState.LOADED, 0, id="loaded"),
        pytest.param(config_entries.ConfigEntryState.SETUP_RETRY, 1, id="retry"),
    ],
)
async def test_ssdp_host_update_leaves_the_reload_to_the_listener(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    state: config_entries.ConfigEntryState,
    reloads: int,
) -> None:
    """A loaded entry reloads by its update listener; one in retry has none yet."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=MOCK_UID,
        data={CONF_HOST: "192.168.1.99", "websock_token": ""},
        state=state,
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.habitron.config_flow._async_hub_mac",
            new=AsyncMock(return_value=MOCK_UID),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_SSDP}, data=_SSDP
        )

    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == MOCK_HOST
    assert reload.call_count == reloads


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(config_entries.SOURCE_IGNORE, "udp-host", id="ignored"),
        pytest.param(config_entries.SOURCE_USER, CONF_DEFAULT_HOST, id="configured"),
    ],
)
async def test_user_step_offers_an_ignored_hub_again(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    source: str,
    expected: str,
) -> None:
    """Only a live entry hides a discovered hub from the prefill."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_UID,
        source=source,
        data={CONF_HOST: "10.0.0.99", "websock_token": ""},
    ).add_to_hass(hass)

    with patch(
        "custom_components.habitron.config_flow.ConfigFlow._discover_habitron",
        return_value=[{"host": "udp-host", "ip": "10.0.0.99"}],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    assert result["data_schema"]({})[CONF_HOST] == expected


async def test_ssdp_matches_entry_stored_under_host_name(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """A hub added manually by name is recognised when SSDP reports its IP.

    The manual step falls back to ``habitron_<host>`` when no serial can be
    read, so the UDN from the discovery does not match. Without canonicalising
    the *configured* host too, ``smarthub.local`` never matches the reported
    ``192.168.1.50`` and the user is offered a duplicate of a hub that is
    already set up.
    """
    named_entry = MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=f"habitron_{MOCK_HOST_HOSTNAME}",
        data={**MOCK_CONFIG_DATA, CONF_HOST: MOCK_HOST_HOSTNAME},
    )
    named_entry.add_to_hass(hass)

    discovery = SsdpServiceInfo(
        ssdp_usn=f"{MOCK_UDN}::urn:habitron-com:device:SmartHub:1",
        ssdp_st="urn:habitron-com:device:SmartHub:1",
        ssdp_location=f"http://{MOCK_HOST}:80/desc.xml",
        upnp={ATTR_UPNP_UDN: MOCK_UDN},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=discovery,
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    # The entry is adopted under the stable discovery id.
    assert named_entry.unique_id == MOCK_UDN


async def test_ssdp_no_host(
    hass: HomeAssistant,
    setup_homeassistant: None,
) -> None:
    """SSDP without a hostname is aborted."""
    discovery = SsdpServiceInfo(
        ssdp_usn="dummy",
        ssdp_st="urn:habitron-com:device:SmartHub:1",
        ssdp_location=None,
        upnp={},
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=discovery,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_host_in_ssdp"


@pytest.mark.parametrize(
    ("exception", "expected"),
    [
        (HabitronTimeoutError("timeout"), "cannot_connect"),
        (ConnectionRefusedError("refused"), "cannot_connect"),
    ],
)
async def test_user_flow_exception_mapping(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    exception: Exception,
    expected: str,
) -> None:
    """Connection errors map to expected form errors."""
    mock_habitron_client.side_effect = exception

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=MOCK_CONFIG_DATA,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}


async def test_options_flow(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_config_entry: MockConfigEntry,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh,
) -> None:
    """The options flow updates the entry's options."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    options = dict(mock_config_entry.options)
    new_input = {
        CONF_HOST: "192.168.1.77",
        "websock_token": "test-token-not-real",
    }
    with patch.object(
        hass.config_entries, "async_reload", return_value=True
    ) as mock_reload:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input=new_input
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.data[CONF_HOST] == "192.168.1.77"
    assert mock_config_entry.options == options
    # Only the update listener reloads.
    mock_reload.assert_called_once_with(mock_config_entry.entry_id)


# ---------- unit tests for the helper layer ----------


async def test_own_ips_returns_every_local_address(hass: HomeAssistant) -> None:
    """``_own_ips`` collects all of HA's addresses, not just one source IP.

    A single source IP is the one that routes towards the internet; a
    multi-homed host reaches a local hub over any of its addresses.
    """

    with patch(
        "custom_components.habitron.config_flow.network.async_get_enabled_source_ips",
        new=AsyncMock(return_value=["192.168.1.10", "10.0.0.5"]),
    ):
        assert await _own_ips(hass) == {"192.168.1.10", "10.0.0.5"}


async def test_validate_input_local_loopback_rewrites_host(
    hass: HomeAssistant,
    mock_habitron_client: MagicMock,
) -> None:
    """A host equal to the local IP is rewritten to the literal ``local``."""

    data = {CONF_HOST: "192.168.1.10", "websock_token": ""}
    info = await validate_input(hass, data)
    assert data[CONF_HOST] == "local"
    # validate_input also returns the probed MAC (stubbed to None here).
    assert info == {"title": MOCK_NAME, "mac": None}


async def test_validate_input_falls_back_to_host_when_hub_unnamed(
    hass: HomeAssistant,
    mock_habitron_client: MagicMock,
) -> None:
    """A hub that answers the probe but reports no name gets a host title.

    ``test_connection`` returns ``(True, "")`` when the TCP probe succeeds but
    the metadata query is unanswered; the entry must not end up blank.
    """
    mock_habitron_client.return_value = (True, "")

    with patch(
        "custom_components.habitron.config_flow._own_ips",
        return_value={"10.0.0.5"},
    ):
        info = await validate_input(
            hass, {CONF_HOST: "192.168.1.77", "websock_token": ""}
        )

    assert info["title"] == "192.168.1.77"


async def test_validate_input_accepts_short_hostname(
    hass: HomeAssistant,
    mock_habitron_client: MagicMock,
) -> None:
    """A short host name is passed to the probe, not rejected up front.

    ``pi`` or ``hub`` are perfectly ordinary LAN names, so whether a host is
    usable is for the connection test to decide.
    """

    with patch(
        "custom_components.habitron.config_flow._own_ips",
        return_value={"10.0.0.5"},
    ):
        info = await validate_input(hass, {CONF_HOST: "pi", "websock_token": ""})

    assert info["title"] == MOCK_NAME


@pytest.mark.parametrize(
    "secret",
    [pytest.param(None, id="unpaired"), pytest.param(bytes(range(32)), id="paired")],
)
async def test_validate_input_host_not_found_for_dns_failure(
    hass: HomeAssistant,
    mock_habitron_client: MagicMock,
    secret: bytes | None,
) -> None:
    """An unresolvable host is ``HostNotFound``; the probes wrap DNS errors."""
    hub_info = AsyncMock()
    with (
        patch(
            "custom_components.habitron.config_flow.get_host_ip",
            new=AsyncMock(side_effect=HabitronConnectionError("cannot resolve")),
        ),
        patch("custom_components.habitron.config_flow._async_hub_info", new=hub_info),
        pytest.raises(HostNotFound),
    ):
        await validate_input(hass, {CONF_HOST: "nohub.lan"}, secret)

    mock_habitron_client.assert_not_awaited()
    hub_info.assert_not_awaited()


@pytest.mark.parametrize(
    ("secret", "probe"),
    [
        pytest.param(None, "test_connection", id="unpaired"),
        pytest.param(bytes(range(32)), "_async_hub_info", id="paired"),
    ],
)
async def test_validate_input_connection_failure_is_cannot_connect(
    hass: HomeAssistant,
    mock_habitron_client: MagicMock,
    secret: bytes | None,
    probe: str,
) -> None:
    """A resolvable host that fails the probe is ``CannotConnect``."""
    with (
        patch(
            f"custom_components.habitron.config_flow.{probe}",
            new=AsyncMock(side_effect=HabitronError("hub unreachable")),
        ),
        pytest.raises(CannotConnect),
    ):
        await validate_input(hass, {CONF_HOST: MOCK_HOST}, secret)


# ---------- UDPDiscoveryProtocol unit tests ----------


def test_udp_discovery_protocol_connection_made_sends_broadcast() -> None:
    """``connection_made`` enables broadcast and sends the discovery packet."""

    proto = UDPDiscoveryProtocol()
    transport = MagicMock(spec=asyncio.DatagramTransport)
    sock = MagicMock()
    transport.get_extra_info.return_value = sock

    proto.connection_made(transport)
    sock.setsockopt.assert_called()
    transport.sendto.assert_called_with(
        DISCOVERY_MESSAGE, ("255.255.255.255", DISCOVERY_PORT)
    )


def test_udp_discovery_protocol_connection_made_no_socket() -> None:
    """``connection_made`` is robust against a missing socket info."""

    proto = UDPDiscoveryProtocol()
    transport = MagicMock(spec=asyncio.DatagramTransport)
    transport.get_extra_info.return_value = None
    proto.connection_made(transport)
    transport.sendto.assert_called()


def test_udp_discovery_protocol_datagram_collects_unique_devices() -> None:
    """``datagram_received`` collects host/ip pairs and dedupes by ip."""

    proto = UDPDiscoveryProtocol()
    payload = json.dumps({"host": "hub1", "ip": "10.0.0.1"}).encode()
    proto.datagram_received(payload, ("10.0.0.1", 7777))
    proto.datagram_received(payload, ("10.0.0.1", 7777))  # duplicate
    assert len(proto.found_devices) == 1


def test_udp_discovery_protocol_datagram_swallows_bad_payload() -> None:
    """Non-JSON datagrams are ignored without raising."""

    proto = UDPDiscoveryProtocol()
    proto.datagram_received(b"\xff\xfe garbage", ("10.0.0.1", 7777))
    assert proto.found_devices == []


def test_udp_discovery_protocol_error_received_logs() -> None:
    """``error_received`` accepts a generic error without raising."""

    proto = UDPDiscoveryProtocol()
    proto.error_received(RuntimeError("oops"))
    proto.connection_lost(None)


# ---------- ConfigFlow._is_device_already_configured ----------


async def test_is_device_already_configured_host_match(hass: HomeAssistant) -> None:
    """A pre-existing entry whose host matches reports as configured."""

    MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id="existing-id",
        data={CONF_HOST: MOCK_HOST},
    ).add_to_hass(hass)

    flow = ConfigFlow()
    flow.hass = hass
    with patch(
        "custom_components.habitron.config_flow.socket.gethostbyname",
        fake_gethostbyname,
    ):
        assert await flow._is_device_already_configured(MOCK_HOST) is True
        assert await flow._is_device_already_configured("other-host") is False


async def test_is_device_already_configured_ip_match(hass: HomeAssistant) -> None:
    """A pre-existing entry whose host equals the IP reports as configured."""

    MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id="existing-id",
        data={CONF_HOST: "10.0.0.1"},
    ).add_to_hass(hass)

    flow = ConfigFlow()
    flow.hass = hass
    with patch(
        "custom_components.habitron.config_flow.socket.gethostbyname",
        fake_gethostbyname,
    ):
        assert await flow._is_device_already_configured("hub-x", ip="10.0.0.1") is True


# ---------- _discover_habitron OS-error fallback ----------


async def test_discover_habitron_handles_oserror(hass: HomeAssistant) -> None:
    """A datagram-endpoint failure makes ``_discover_habitron`` return []."""

    flow = ConfigFlow()
    flow.hass = hass

    async def _raise(*args, **kwargs):
        raise OSError("address in use")

    with patch("asyncio.get_running_loop") as mock_loop:
        loop = MagicMock()
        loop.create_datagram_endpoint = _raise
        mock_loop.return_value = loop
        result = await flow._discover_habitron()
    assert result == []


async def test_discover_habitron_returns_found_devices(hass: HomeAssistant) -> None:
    """A successful discovery returns whatever the protocol collected."""

    flow = ConfigFlow()
    flow.hass = hass

    transport = MagicMock()
    protocol = MagicMock()
    protocol.found_devices = [{"host": "h1", "ip": "10.0.0.1"}]

    async def _ok(*args, **kwargs):
        return transport, protocol

    async def _no_sleep(_):
        return None

    with (
        patch("asyncio.get_running_loop") as mock_loop,
        patch("asyncio.sleep", new=_no_sleep),
    ):
        loop = MagicMock()
        loop.create_datagram_endpoint = _ok
        mock_loop.return_value = loop
        result = await flow._discover_habitron()
    assert result == [{"host": "h1", "ip": "10.0.0.1"}]
    transport.close.assert_called()


# ---------- SSDP with no UDN + UDP fallback ----------


async def test_ssdp_discovery_falls_back_to_udp_serial(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh,
) -> None:
    """A discovery without UDN/serial picks the serial from the UDP probe."""
    discovery = SsdpServiceInfo(
        ssdp_usn="dummy",
        ssdp_st="urn:habitron-com:device:SmartHub:1",
        ssdp_location=f"http://{MOCK_HOST}:80/desc.xml",
        upnp={},
    )

    with patch(
        "custom_components.habitron.config_flow.ConfigFlow._discover_habitron",
        return_value=[{"host": MOCK_HOST, "ip": MOCK_HOST, "serial": "UDP-SER-1"}],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_SSDP},
            data=discovery,
        )
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
        await hass.async_block_till_done()
    entry = result["result"]
    assert entry.unique_id == "UDP-SER-1"


async def test_ssdp_discovery_no_udn_no_udp_falls_back_to_host_id(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh,
) -> None:
    """Without UDN, serial or matching UDP device, the host string is used."""
    discovery = SsdpServiceInfo(
        ssdp_usn="dummy",
        ssdp_st="urn:habitron-com:device:SmartHub:1",
        ssdp_location=f"http://{MOCK_HOST}:80/desc.xml",
        upnp={},
    )

    with patch(
        "custom_components.habitron.config_flow.ConfigFlow._discover_habitron",
        return_value=[],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_SSDP},
            data=discovery,
        )
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
        await hass.async_block_till_done()
    entry = result["result"]
    assert entry.unique_id == f"habitron_{MOCK_HOST}"


async def test_ssdp_discovery_confirm_handles_validate_error(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """A confirm step that fails validation aborts with ``unknown``."""
    discovery = SsdpServiceInfo(
        ssdp_usn=f"{MOCK_UDN}::urn:habitron-com:device:SmartHub:1",
        ssdp_st="urn:habitron-com:device:SmartHub:1",
        ssdp_location=f"http://{MOCK_HOST}:80/desc.xml",
        upnp={ATTR_UPNP_UDN: MOCK_UDN},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=discovery,
    )
    assert result["type"] is FlowResultType.FORM

    mock_habitron_client.side_effect = RuntimeError("validate fail")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


async def test_ssdp_discovery_confirm_connection_error_retries(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """A hub that is briefly offline stays retryable on the confirm form.

    Aborting would force the user to wait for the next discovery; showing the
    error on the form lets them simply confirm again once the hub answers.
    """
    discovery = SsdpServiceInfo(
        ssdp_usn=f"{MOCK_UDN}::urn:habitron-com:device:SmartHub:1",
        ssdp_st="urn:habitron-com:device:SmartHub:1",
        ssdp_location=f"http://{MOCK_HOST}:80/desc.xml",
        upnp={ATTR_UPNP_UDN: MOCK_UDN},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=discovery,
    )
    assert result["type"] is FlowResultType.FORM

    mock_habitron_client.side_effect = TimeoutError("hub rebooting")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert result["errors"] == {"base": "cannot_connect"}


# ---------- user flow exception mapping ----------


async def test_user_flow_host_not_found_via_validate_input(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """A HostNotFound raised from validate_input maps to ``host_not_found``."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(
        "custom_components.habitron.config_flow.validate_input",
        side_effect=HostNotFound("dns"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=MOCK_CONFIG_DATA
        )
    assert result["errors"] == {"base": "host_not_found"}


async def test_user_flow_truly_unknown_exception_maps_to_unknown(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """An exception type the user step does not know surfaces as ``unknown``."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(
        "custom_components.habitron.config_flow.validate_input",
        side_effect=ValueError("totally unexpected"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=MOCK_CONFIG_DATA
        )
    assert result["errors"] == {"base": "unknown"}


async def test_reconfigure_flow_host_not_found_via_validate_input(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """The reconfigure flow maps HostNotFound to ``host_not_found``."""

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=MOCK_UID,
        data=MOCK_CONFIG_DATA,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    with patch(
        "custom_components.habitron.config_flow.validate_input",
        side_effect=HostNotFound("dns"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=MOCK_CONFIG_DATA
        )
    assert result["errors"] == {"base": "host_not_found"}


async def test_reconfigure_flow_truly_unknown_exception(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """An exception in the reconfigure flow surfaces as ``unknown``."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=MOCK_UID,
        data=MOCK_CONFIG_DATA,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    with patch(
        "custom_components.habitron.config_flow.validate_input",
        side_effect=ValueError("totally unexpected"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=MOCK_CONFIG_DATA
        )
    assert result["errors"] == {"base": "unknown"}


async def test_user_flow_unexpected_exception_maps_to_unknown(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """An unexpected error surfaces as ``unknown``.

    Only genuinely-expected connection failures are folded into
    ``cannot_connect``; a bug in the response handling must stay visible
    instead of being reported to the user as a network problem.
    """
    mock_habitron_client.side_effect = RuntimeError("boom")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=MOCK_CONFIG_DATA
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}


# ---------- reconfigure flow ----------


async def test_reconfigure_flow_shows_form_with_existing_data(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """The reconfigure flow shows a form pre-populated with the entry data."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=MOCK_UID,
        data=MOCK_CONFIG_DATA,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"


async def test_reconfigure_flow_updates_entry_on_success(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh,
) -> None:
    """A successful reconfigure updates the entry and reloads."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=MOCK_UID,
        data=MOCK_CONFIG_DATA,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    new_input = {
        CONF_HOST: "10.0.0.99",
        "websock_token": "",
    }
    with patch.object(hass.config_entries, "async_reload", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=new_input
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


async def test_reconfigure_flow_surfaces_cannot_connect(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """When the hub probe fails the reconfigure form surfaces cannot_connect."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=MOCK_UID,
        data=MOCK_CONFIG_DATA,
    )
    entry.add_to_hass(hass)
    mock_habitron_client.return_value = (False, "")

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=MOCK_CONFIG_DATA
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reconfigure_flow_surfaces_unknown(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """An unexpected error in reconfigure surfaces as ``unknown``."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=MOCK_UID,
        data=MOCK_CONFIG_DATA,
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)

    mock_habitron_client.side_effect = RuntimeError("boom")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input=MOCK_CONFIG_DATA,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}


# ---------- options flow error branches ----------


async def test_options_flow_surfaces_cannot_connect(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_config_entry: MockConfigEntry,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh,
) -> None:
    """A failing connect probe in the options flow surfaces ``cannot_connect``."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_habitron_client.return_value = (False, "")
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    new_input = {
        CONF_HOST: MOCK_HOST,
        "websock_token": "",
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input=new_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(HostNotFound(), "host_not_found", id="host-not-found"),
        pytest.param(ValueError("boom"), "unknown", id="unexpected"),
    ],
)
async def test_options_flow_maps_validation_errors(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_config_entry: MockConfigEntry,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh: AsyncMock,
    side_effect: Exception,
    error: str,
) -> None:
    """Validation errors in the options flow surface as form errors."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    with patch(
        "custom_components.habitron.config_flow.validate_input",
        side_effect=side_effect,
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: MOCK_HOST, "websock_token": ""},
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}


async def test_user_step_prefills_host_from_udp_discovery(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
) -> None:
    """The user step pre-fills the host field from a UDP-discovered device."""
    with patch(
        "custom_components.habitron.config_flow.ConfigFlow._discover_habitron",
        return_value=[{"host": "udp-host", "ip": "10.0.0.99"}],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    # The form's data-schema default should now reflect the discovered host.
    schema = result["data_schema"].schema
    # Find the CONF_HOST default by walking the schema vol.Required keys.
    default = None
    for key in schema:
        if getattr(key, "schema", None) == CONF_HOST:
            default = key.default()
            break
    assert default == "udp-host"


async def test_user_flow_picks_up_serial_from_udp_probe(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh,
) -> None:
    """A matching UDP serial becomes the unique id."""
    with patch(
        "custom_components.habitron.config_flow.ConfigFlow._discover_habitron",
        return_value=[{"host": MOCK_HOST, "ip": MOCK_HOST, "serial": "SERIAL-X"}],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=MOCK_CONFIG_DATA
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "SERIAL-X"


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        pytest.param("AA:BB:CC:DD:EE:FF", "aabbccddeeff", id="colons"),
        pytest.param("aa-bb-cc-dd-ee-ff", "aabbccddeeff", id="dashes"),
        pytest.param("", None, id="empty"),
        pytest.param(None, None, id="null"),
        pytest.param("00:00:00:00:00:00", None, id="zero-placeholder"),
        pytest.param("FF:FF:FF:FF:FF:FF", None, id="broadcast-placeholder"),
        pytest.param("192.168.1.50", None, id="an-ip"),
    ],
)
async def test_hub_mac_is_normalised(
    reported: str | None, expected: str | None
) -> None:
    """Only a real address becomes the identity, in the unique id's spelling."""
    client = AsyncMock()
    client.get_smhub_info = AsyncMock(
        return_value={"hardware": {"network": {"lan mac": reported}}}
    )
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=client)
    ctx.__aexit__ = AsyncMock(return_value=False)
    with patch(
        "custom_components.habitron.config_flow.HabitronClient", return_value=ctx
    ):
        assert await _async_hub_mac("1.2.3.4") == expected


async def test_async_hub_mac_returns_none_on_error() -> None:
    """An unreachable hub yields ``None`` so the caller can fall back."""
    with patch(
        "custom_components.habitron.config_flow.HabitronClient",
        side_effect=OSError("no route"),
    ):
        assert await _async_hub_mac("1.2.3.4") is None


async def test_ssdp_skips_non_matching_entry_then_confirms(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh,
) -> None:
    """An unrelated existing entry is skipped; discovery still offers the hub."""
    MockConfigEntry(
        domain=DOMAIN,
        title="Other hub",
        unique_id="habitron_9.9.9.9",
        data={CONF_HOST: "9.9.9.9", "websock_token": ""},
    ).add_to_hass(hass)

    discovery = SsdpServiceInfo(
        ssdp_usn=f"{MOCK_UDN}::urn:habitron-com:device:SmartHub:1",
        ssdp_st="urn:habitron-com:device:SmartHub:1",
        ssdp_location=f"http://{MOCK_HOST}:80/desc.xml",
        upnp={ATTR_UPNP_UDN: MOCK_UDN},
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_SSDP}, data=discovery
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"


async def test_validate_input_accepts_a_second_local_address(
    hass: HomeAssistant,
    mock_habitron_client: MagicMock,
) -> None:
    """Any of HA's own addresses is stored as the ``local`` sentinel.

    Regression test for the single-source-IP lookup: on a multi-homed host it
    only knew the address routing towards the internet, so entering another of
    the machine's own addresses was stored verbatim -- an entry that breaks as
    soon as that address changes, and that does not match one already stored
    under the sentinel.
    """
    with patch(
        "custom_components.habitron.config_flow.network.async_get_enabled_source_ips",
        new=AsyncMock(return_value=["192.168.1.10", "10.0.0.5"]),
    ):
        data = {CONF_HOST: "10.0.0.5", "websock_token": ""}
        await validate_input(hass, data)

    assert data[CONF_HOST] == CONF_DEFAULT_HOST
    # The address entered is probed, not HA's primary one.
    mock_habitron_client.assert_awaited_once_with("10.0.0.5")


async def test_canonical_host_collapses_local_addresses(
    hass: HomeAssistant,
    mock_habitron_client: MagicMock,
) -> None:
    """Every local address canonicalises to the sentinel, and vice versa."""
    flow = ConfigFlow()
    flow.hass = hass

    with patch(
        "custom_components.habitron.config_flow.network.async_get_enabled_source_ips",
        new=AsyncMock(return_value=["192.168.1.10", "10.0.0.5"]),
    ):
        assert await flow._async_canonical_host("10.0.0.5") == CONF_DEFAULT_HOST
        assert await flow._async_canonical_host("192.168.1.10") == CONF_DEFAULT_HOST
        assert await flow._async_canonical_host(CONF_DEFAULT_HOST) == CONF_DEFAULT_HOST
        # A remote address is unaffected.
        assert await flow._async_canonical_host("172.16.0.9") == "172.16.0.9"
