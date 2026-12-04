"""Tests for the coordinator binding an entry to its hub's LAN MAC."""

from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import SmartHub
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.habitron.const import (
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_SEA,
    SEA_ID,
)
from custom_components.habitron.coordinator import HbtnCoordinator, async_hub_macs
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .const import MOCK_HOST, MOCK_MAC, MOCK_UID

_DATA = {CONF_HOST: MOCK_HOST}
_HUB_B = "112233445566"


def _hub(**overrides) -> SmartHub:
    """A built hub as ``async_build_hub`` would return it."""
    values = {
        "uid": MOCK_UID,
        "lan_mac": MOCK_MAC,
        "macs": [MOCK_MAC],
        "platform": "Raspberry Pi 4 Model B",
        "version": "5.1.0",
    }
    values.update(overrides)
    return SmartHub(**values)


def _bind_to_hub(
    hass: HomeAssistant, entry: MockConfigEntry, uid: str, *macs: str
) -> None:
    """Register the hub device an earlier setup would have left for ``entry``.

    Without MACs there is nothing an earlier setup recorded, so nothing is
    registered.
    """
    if not macs:
        return
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, uid)},
        connections={(dr.CONNECTION_NETWORK_MAC, mac) for mac in macs},
    )


_HUB_B_MODEL = {
    "uid": _HUB_B,
    "lan_mac": "11:22:33:44:55:66",
    "macs": ["11:22:33:44:55:66"],
}


@pytest.mark.parametrize(
    ("stored_id", "recorded_macs", "hub", "expected_id"),
    [
        pytest.param(MOCK_UID, (MOCK_MAC,), _hub(), MOCK_UID, id="mac-entry-same-hub"),
        pytest.param("HBT-123456", (MOCK_MAC,), _hub(), MOCK_UID, id="legacy-same-hub"),
        pytest.param(
            "habitron_192.168.1.50", (), _hub(), MOCK_UID, id="legacy-unbound"
        ),
        pytest.param(
            "habitron_192.168.1.50",
            (MOCK_MAC,),
            _hub(uid="", lan_mac="", macs=[]),
            "habitron_192.168.1.50",
            id="hub-without-mac",
        ),
    ],
)
async def test_resolve_uid_accepts_the_entrys_own_hub(
    hass: HomeAssistant,
    stored_id: str,
    recorded_macs: tuple[str, ...],
    hub: SmartHub,
    expected_id: str,
) -> None:
    """A hub inside the entry's binding is adopted.

    The entry is bound by its unique id once that is a MAC, and by the MACs its
    hub device recorded otherwise; an entry bound to nothing takes any hub.
    """
    entry = MockConfigEntry(domain=DOMAIN, data=_DATA, unique_id=stored_id)
    entry.add_to_hass(hass)
    _bind_to_hub(hass, entry, stored_id, *recorded_macs)
    coord = HbtnCoordinator(hass, entry)
    coord.host = MOCK_HOST
    coord.hub = hub

    await coord._async_resolve_uid()

    assert entry.unique_id == expected_id


@pytest.mark.parametrize(
    "stored_id",
    [
        pytest.param(MOCK_UID, id="mac-entry"),
        pytest.param("HBT-123456", id="legacy-entry-with-recorded-hub"),
    ],
)
async def test_resolve_uid_refuses_another_hub_at_the_stored_address(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    stored_id: str,
) -> None:
    """A hub outside the entry's binding is refused before anything is written.

    DHCP can hand the stored address to a different hub. Adopting its MAC would
    register that hub's devices and clean up the entry's own as stale.
    """
    entry = MockConfigEntry(domain=DOMAIN, data=_DATA, unique_id=stored_id)
    entry.add_to_hass(hass)
    _bind_to_hub(hass, entry, stored_id, MOCK_MAC)
    coord = HbtnCoordinator(hass, entry)
    coord.host = MOCK_HOST
    coord.hub = _hub(**_HUB_B_MODEL)

    with pytest.raises(ConfigEntryNotReady) as exc_info:
        await coord._async_resolve_uid()

    assert exc_info.value.translation_key == "wrong_hub"
    assert entry.unique_id == stored_id
    assert len(dr.async_entries_for_config_entry(device_registry, entry.entry_id)) == 1


@pytest.mark.parametrize(
    ("other_id", "other_recorded"),
    [
        pytest.param(MOCK_UID, (), id="other-entry-keyed-by-mac"),
        pytest.param("HBT-123456", (MOCK_MAC,), id="other-legacy-entry-bound"),
    ],
)
async def test_resolve_uid_refuses_a_hub_another_entry_owns(
    hass: HomeAssistant,
    other_id: str,
    other_recorded: tuple[str, ...],
) -> None:
    """A hub owned by another entry, by id or by recorded device, is refused.

    Going on would attach this entry to the other entry's devices.
    """
    other = MockConfigEntry(domain=DOMAIN, data=_DATA, unique_id=other_id)
    other.add_to_hass(hass)
    _bind_to_hub(hass, other, other_id, *other_recorded)
    entry = MockConfigEntry(
        domain=DOMAIN, data=_DATA, unique_id="habitron_192.168.1.50"
    )
    entry.add_to_hass(hass)
    coord = HbtnCoordinator(hass, entry)
    coord.host = MOCK_HOST
    coord.hub = _hub()

    with pytest.raises(ConfigEntryError) as exc_info:
        await coord._async_resolve_uid()

    assert exc_info.value.translation_key == "duplicate_hub"
    assert entry.unique_id == "habitron_192.168.1.50"


async def test_resolve_uid_replaces_an_ignored_entry_for_the_hub(
    hass: HomeAssistant,
) -> None:
    """An ignored entry for the hub is removed before its MAC is adopted.

    Otherwise two entries would share the unique id, and a rediscovery could
    update the ignored one instead of this.
    """
    ignored = MockConfigEntry(
        domain=DOMAIN, data=_DATA, unique_id=MOCK_UID, source="ignore"
    )
    ignored.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN, data=_DATA, unique_id="habitron_192.168.1.50"
    )
    entry.add_to_hass(hass)
    coord = HbtnCoordinator(hass, entry)
    coord.host = MOCK_HOST
    coord.hub = _hub()

    await coord._async_resolve_uid()

    assert entry.unique_id == MOCK_UID
    assert hass.config_entries.async_entries(DOMAIN) == [entry]


async def test_resolve_uid_ignores_another_hubs_entry(hass: HomeAssistant) -> None:
    """An entry of another hub is no conflict and stays as it is."""
    other = MockConfigEntry(domain=DOMAIN, data=_DATA, unique_id=_HUB_B)
    other.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN, data=_DATA, unique_id="habitron_192.168.1.50"
    )
    entry.add_to_hass(hass)
    coord = HbtnCoordinator(hass, entry)
    coord.host = MOCK_HOST
    coord.hub = _hub()

    await coord._async_resolve_uid()

    assert entry.unique_id == MOCK_UID
    assert other.unique_id == _HUB_B


async def test_wrong_hub_keeps_that_hubs_ignored_entry(hass: HomeAssistant) -> None:
    """A refused hub's ignored entry stays, so discovery keeps ignoring it.

    DHCP can hand the stored address to a hub the user chose to ignore. Setup
    refuses that hub, and must not delete the user's choice on the way.
    """
    ignored = MockConfigEntry(
        domain=DOMAIN, data=_DATA, unique_id=_HUB_B, source="ignore"
    )
    ignored.add_to_hass(hass)
    entry = MockConfigEntry(domain=DOMAIN, data=_DATA, unique_id=MOCK_UID)
    entry.add_to_hass(hass)
    coord = HbtnCoordinator(hass, entry)
    coord.host = MOCK_HOST
    coord.hub = _hub(**_HUB_B_MODEL)

    with pytest.raises(ConfigEntryNotReady):
        await coord._async_resolve_uid()

    assert hass.config_entries.async_get_entry(ignored.entry_id) is ignored


async def test_setup_does_not_retry_a_duplicate_hub(hass: HomeAssistant) -> None:
    """``ConfigEntryError`` passes ``_async_setup`` untouched instead of a retry."""
    coord = HbtnCoordinator(hass, MagicMock())
    with (
        patch.object(
            HbtnCoordinator,
            "async_setup",
            new=AsyncMock(side_effect=ConfigEntryError("duplicate")),
        ),
        pytest.raises(ConfigEntryError),
    ):
        await coord._async_setup()


async def test_the_sea_entry_is_bound_to_no_hub(hass: HomeAssistant) -> None:
    """The Smart Energy Agent entry never owns a hub MAC."""
    sea = MockConfigEntry(
        domain=DOMAIN, unique_id=SEA_ID, data={CONF_ENTRY_TYPE: ENTRY_TYPE_SEA}
    )
    sea.add_to_hass(hass)
    _bind_to_hub(hass, sea, SEA_ID, MOCK_MAC)

    assert async_hub_macs(hass, sea) == set()
