"""Pytest fixtures for the Habitron integration."""

from collections.abc import Awaitable, Callable, Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

from habitron_client import HabitronClient, Router, SmartHub
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.syrupy import HomeAssistantSnapshotExtension
from syrupy.assertion import SnapshotAssertion

from custom_components.habitron.const import DOMAIN
from custom_components.habitron.coordinator import HbtnData
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component


def class_attr(cls: type, name: str) -> Any:
    """Read a HA ``_attr_<name>`` declared as a class attribute.

    HA's ``Entity`` base class re-exposes each ``_attr_*`` slot as a
    name-mangled property, so ``Cls._attr_x`` returns the property
    descriptor instead of the value. This helper resolves it by
    constructing an uninitialised instance and reading the attribute,
    which goes through the descriptor and returns the stored value.
    """
    instance = cls.__new__(cls)
    return getattr(instance, name)


from .const import (  # noqa: E402
    MOCK_CONFIG_DATA,
    MOCK_CONFIG_OPTIONS,
    MOCK_HOST,
    MOCK_HOST_HOSTNAME,
    MOCK_HWTYPE,
    MOCK_MAC,
    MOCK_NAME,
    MOCK_SMHUB_INFO,
    MOCK_UID,
    MOCK_VERSION,
)


def fake_gethostbyname(host: str) -> str:
    """Stand in for LAN name resolution.

    An address literal must resolve to itself: a stub that maps *every* host to
    one address makes any two hosts look like the same machine, which would
    hide (or fake) the duplicate detection the config flow builds on.
    """
    if host == MOCK_HOST_HOSTNAME:
        return MOCK_HOST
    if host.count(".") == 3 and all(part.isdigit() for part in host.split(".")):
        return host
    return "192.168.1.10"


@pytest.fixture
def snapshot(snapshot: SnapshotAssertion) -> SnapshotAssertion:
    """Use the HA extension whatever order the plugins load in."""
    return snapshot.use_extension(HomeAssistantSnapshotExtension)


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Give each test a writable config dir; the repo has no testing_config."""
    return hass_tmp_config_dir


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    enable_custom_integrations: None,
) -> None:
    """Enable Habitron as a custom integration in every test."""
    return


@pytest.fixture
def entity_registry_enabled_by_default() -> Generator[None]:
    """Enable entities that are disabled by default."""
    with patch(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default",
        return_value=True,
        new_callable=PropertyMock,
    ):
        yield


@pytest.fixture(autouse=True)
def mock_hub_mac() -> Generator[AsyncMock]:
    """Report the hub's MAC unless a test says otherwise.

    The config flow probes the hub for its MAC, the only identity it keys on;
    a test for the "no MAC" path sets ``mock_hub_mac.return_value = None``.
    """
    with patch(
        "custom_components.habitron.config_flow._async_hub_mac",
        new=AsyncMock(return_value=MOCK_UID),
    ) as mock:
        yield mock


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Build a ready-to-add Habitron config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=MOCK_NAME,
        unique_id=MOCK_UID,
        data=MOCK_CONFIG_DATA,
        options=MOCK_CONFIG_OPTIONS,
    )


@pytest.fixture
def mock_habitron_client() -> Generator[MagicMock]:
    """Patch the ``habitron_client`` package surface used by the integration.

    ``test_connection`` is the connect-probe used by the config flow; the
    rest of the API surface (``HabitronClient``, IP helpers) is stubbed
    with no-op MagicMocks so the integration imports cleanly without a
    real hub.
    """
    with (
        patch(
            "custom_components.habitron.config_flow.test_connection",
            new=AsyncMock(return_value=(True, MOCK_NAME)),
        ) as mock_test,
        patch(
            "custom_components.habitron.config_flow.discover_smarthubs",
            new=AsyncMock(return_value=[]),
        ),
        patch(
            "custom_components.habitron.config_flow.get_host_ip",
            new=AsyncMock(return_value=MOCK_HOST),
        ),
        patch(
            "custom_components.habitron.config_flow.network.async_get_enabled_source_ips",
            new=AsyncMock(return_value=["192.168.1.10"]),
        ),
        patch(
            "custom_components.habitron.config_flow.socket.gethostbyname",
            new=fake_gethostbyname,
        ),
        patch(
            "custom_components.habitron.coordinator.network.async_get_source_ip",
            new=AsyncMock(return_value="192.168.1.10"),
        ),
        patch(
            "custom_components.habitron.coordinator.get_host_ip",
            new=AsyncMock(return_value=MOCK_HOST),
        ),
        patch(
            "custom_components.habitron.coordinator.HabitronClient",
            autospec=True,
        ) as mock_client_cls,
    ):
        mock_client = mock_client_cls.return_value
        mock_client.host = MOCK_HOST
        mock_client.send_network_info = MagicMock()
        mock_client.get_module_errors = AsyncMock(return_value={})
        yield mock_test


@pytest.fixture
def mock_coordinator_setup() -> Generator[MagicMock]:
    """Stub ``HbtnCoordinator.async_setup`` so config-entry tests don't touch the bus.

    Populates the HbtnCoordinator instance with the field set the rest of the
    integration expects after a real ``async_setup`` would have run.
    """

    async def _async_setup(self) -> None:
        self._client = AsyncMock()
        self._client.handle_firmware.return_value = (b"", 0)
        self._client.get_module_errors.return_value = {}
        self.hub = SmartHub(
            uid=MOCK_UID,
            lan_mac=MOCK_MAC,
            macs=[MOCK_MAC],
            platform=MOCK_HWTYPE,
            version=MOCK_VERSION,
        )
        self.host = MOCK_HOST
        self.base_url = f"http://{MOCK_HOST}:7780"
        self.router.modules = []
        self.router.states = []

    with (
        patch(
            "custom_components.habitron.coordinator.HbtnCoordinator.async_setup",
            new=_async_setup,
        ),
        patch(
            "homeassistant.components.frontend.add_extra_js_url",
        ),
    ):
        yield


@pytest.fixture
def mock_ws_provider() -> Generator[MagicMock]:
    """Stub the provider's websocket handler registration.

    The real handlers hold references that can block the test event loop
    during teardown.
    """
    with patch(
        "custom_components.habitron.ws_provider."
        "HabitronWebRTCProvider.async_register_websocket_handlers",
    ) as mock_register:
        yield mock_register


@pytest.fixture
def mock_coordinator_refresh() -> Generator[AsyncMock]:
    """Skip the bus poll; the first refresh still builds the model."""
    with patch(
        "custom_components.habitron.coordinator.HbtnCoordinator._async_update_data",
        new=AsyncMock(return_value=HbtnData(crc=0, host_readings_ok=True, sys_ok=True)),
    ) as mock:
        yield mock


@pytest.fixture
async def setup_homeassistant(hass: HomeAssistant) -> None:
    """Load the ``homeassistant`` core component before every test.

    ``conversation`` (a transitive dependency via ``assist_pipeline``)
    expects ``hass.data['homeassistant.exposed_entities']`` to be
    populated by the core component's setup. Without it any test that
    causes habitron to attempt setup — even indirectly through
    listeners — fails on the dependency chain.
    """
    assert await async_setup_component(hass, "homeassistant", {})


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_config_entry: MockConfigEntry,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh: AsyncMock,
) -> MockConfigEntry:
    """Add and set up a Habitron config entry, returning the entry."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry


@pytest.fixture
def real_setup(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh: AsyncMock,
) -> Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]]:
    """Return a factory that runs a *real* setup over a caller-supplied router.

    Unlike ``setup_integration`` (which stubs ``HbtnCoordinator.async_setup``), this
    drives the real config-entry setup pipeline — only the ``habitron_client``
    boundary, the bus-model build and the frontend iconset JS are mocked. The
    factory returns the loaded entry plus the client mock, so callers can drive
    the public surface (services, diagnostics) and assert on the bus calls.
    """

    async def _setup(
        router: Router,
        *,
        is_addon: bool = False,
        mac: str = MOCK_MAC,
        prepare: Callable[[MockConfigEntry], object] = lambda _entry: None,
    ) -> tuple[MockConfigEntry, AsyncMock]:
        # Whether the hub runs as an add-on is reported by the hub itself, in
        # ``software.type`` ("Smart Hub App" vs "Smart Hub") - not taken from
        # this machine's environment.
        info = {
            **MOCK_SMHUB_INFO,
            "software": {
                **MOCK_SMHUB_INFO["software"],
                "type": "Smart Hub App" if is_addon else "Smart Hub",
            },
            "hardware": {
                **MOCK_SMHUB_INFO["hardware"],
                "network": {
                    **MOCK_SMHUB_INFO["hardware"]["network"],
                    "lan mac": mac,
                },
            },
        }

        entry = MockConfigEntry(
            domain=DOMAIN,
            title=MOCK_NAME,
            unique_id=mac.replace(":", "").lower(),
            data=MOCK_CONFIG_DATA,
            options=MOCK_CONFIG_OPTIONS,
        )
        entry.add_to_hass(hass)
        # E.g. registry entries a former version left behind.
        prepare(entry)

        client = AsyncMock(spec=HabitronClient)
        client.host = MOCK_HOST
        client.get_smhub_info = AsyncMock(return_value=info)
        client.get_smhub_update = AsyncMock(return_value=None)

        with (
            patch(
                "custom_components.habitron.coordinator.HabitronClient",
                return_value=client,
            ),
            patch(
                "custom_components.habitron.coordinator.network.async_get_source_ip",
                new=AsyncMock(return_value="192.168.1.10"),
            ),
            patch(
                "custom_components.habitron.coordinator.get_host_ip",
                new=AsyncMock(return_value=MOCK_HOST),
            ),
            patch(
                "custom_components.habitron.coordinator.async_build_system",
                new=AsyncMock(return_value=router),
            ),
            patch("custom_components.habitron.coordinator.add_extra_js_url"),
        ):
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

        return entry, client

    return _setup
