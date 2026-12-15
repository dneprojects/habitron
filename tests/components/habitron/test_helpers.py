"""Tests for the shared Habitron entity helpers.

These cover the parts of ``_helpers`` that the platform tests only reach
indirectly: the areas of new entities and the two message helpers.
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import Area, Router
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.habitron._helpers import (
    NewEntityAreas,
    async_show_on_display,
    is_controller,
    selected_message_id,
)
from custom_components.habitron.const import ATTR_MESSAGE_ID, DOMAIN
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

_HELPERS = "custom_components.habitron._helpers"


_AREA_UID = "mod_1_out_1"


def _router() -> Router:
    router = Router(uid="rt_1")
    router.areas = [Area(nmbr=1, name="Living"), Area(nmbr=2, name="Garden")]
    return router


def _register(
    hass: HomeAssistant, entry: MockConfigEntry, unique_id: str, **kwargs: Any
) -> er.RegistryEntry:
    return er.async_get(hass).async_get_or_create(
        "switch", DOMAIN, unique_id, config_entry=entry, **kwargs
    )


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """A config entry the registered entities belong to."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    return entry


@pytest.mark.parametrize(
    "disabled_by",
    [None, er.RegistryEntryDisabler.INTEGRATION],
    ids=["enabled", "disabled"],
)
async def test_new_entity_gets_its_area_on_registration(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """The area comes with the registration, so a disabled entity gets it too."""
    areas = NewEntityAreas(hass, entry, Platform.SWITCH)
    areas.add(_AREA_UID, _router(), 2, 1)
    areas.async_listen()

    entity_id = _register(hass, entry, _AREA_UID, disabled_by=disabled_by).entity_id
    await hass.async_block_till_done()

    garden = ar.async_get(hass).async_get_area_by_name("Garden")
    assert er.async_get(hass).async_get(entity_id).area_id == garden.id


@pytest.mark.parametrize(
    ("area_index", "area_member"),
    [(0, 1), (1, 1)],
    ids=["no-area", "module-area"],
)
async def test_entity_in_its_modules_area_gets_none(
    hass: HomeAssistant, entry: MockConfigEntry, area_index: int, area_member: int
) -> None:
    """Only an area other than the module's is stamped, and only that is created."""
    areas = NewEntityAreas(hass, entry, Platform.SWITCH)
    areas.add(_AREA_UID, _router(), area_index, area_member)
    areas.async_listen()

    entity_id = _register(hass, entry, _AREA_UID).entity_id
    await hass.async_block_till_done()

    assert er.async_get(hass).async_get(entity_id).area_id is None
    assert list(ar.async_get(hass).async_list_areas()) == []


async def test_known_entity_keeps_the_users_area(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """A registered or deleted entity is not new: its area stays the user's."""
    registry = er.async_get(hass)
    kept = _register(hass, entry, "kept")
    registry.async_remove(_register(hass, entry, "deleted").entity_id)
    areas = NewEntityAreas(hass, entry, Platform.SWITCH)
    areas.add("kept", _router(), 2, 1)
    areas.add("deleted", _router(), 2, 1)
    areas.async_listen()

    restored = _register(hass, entry, "deleted")
    await hass.async_block_till_done()

    assert registry.async_get(kept.entity_id).area_id is None
    assert registry.async_get(restored.entity_id).area_id is None


async def test_other_platform_with_the_same_id_is_left_alone(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """The area belongs to the platform that noted it."""
    areas = NewEntityAreas(hass, entry, Platform.LIGHT)
    areas.add(_AREA_UID, _router(), 2, 1)
    areas.async_listen()

    entity_id = _register(hass, entry, _AREA_UID).entity_id
    await hass.async_block_till_done()

    assert er.async_get(hass).async_get(entity_id).area_id is None


@pytest.mark.parametrize(
    ("propagate", "hidden_by", "moved"),
    [
        pytest.param(True, er.RegistryEntryHider.INTEGRATION, True, id="hidden"),
        pytest.param(True, None, False, id="visible"),
        pytest.param(False, er.RegistryEntryHider.INTEGRATION, False, id="off"),
    ],
)
async def test_hidden_entity_takes_its_duplicates_along(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    propagate: bool,
    hidden_by: er.RegistryEntryHider | None,
    moved: bool,
) -> None:
    """A hidden entity's area reaches the same-named entities of its device."""
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "mod_1")}
    )
    duplicate = _register(
        hass, entry, "duplicate", device_id=device.id, original_name="Light"
    )
    other = _register(hass, entry, "other", device_id=device.id, original_name="Fan")
    areas = NewEntityAreas(hass, entry, Platform.SWITCH, propagate=propagate)
    areas.add(_AREA_UID, _router(), 2, 1)
    areas.async_listen()

    _register(
        hass,
        entry,
        _AREA_UID,
        device_id=device.id,
        original_name="Light",
        hidden_by=hidden_by,
    )
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    garden = ar.async_get(hass).async_get_area_by_name("Garden")
    assert (registry.async_get(duplicate.entity_id).area_id == garden.id) is moved
    assert registry.async_get(other.entity_id).area_id is None


def test_selected_message_id_reads_the_list_attribute() -> None:
    """The id comes off the select's attribute, not parsed back out of its label."""
    hass = MagicMock()
    hass.states.get.return_value = MagicMock(attributes={ATTR_MESSAGE_ID: 7})
    registry = MagicMock()
    registry.async_get_entity_id.return_value = "select.messages"

    with patch(f"{_HELPERS}.er.async_get", return_value=registry):
        assert selected_message_id(hass, "MOD-1") == 7

    registry.async_get_entity_id.assert_called_once_with(
        "select", "habitron", "MOD-1_stored_message"
    )


@pytest.mark.parametrize(
    ("entity_id", "state"),
    [
        pytest.param(None, None, id="no_list_entity"),
        pytest.param("select.messages", None, id="entity_without_state"),
        pytest.param(
            "select.messages", MagicMock(attributes={}), id="state_without_id"
        ),
    ],
)
def test_selected_message_id_without_a_choice_raises(
    entity_id: str | None, state: MagicMock | None
) -> None:
    """Every way of having no selection ends in the same translated error."""
    hass = MagicMock()
    hass.states.get.return_value = state
    registry = MagicMock()
    registry.async_get_entity_id.return_value = entity_id

    with (
        patch(f"{_HELPERS}.er.async_get", return_value=registry),
        pytest.raises(HomeAssistantError) as err,
    ):
        selected_message_id(hass, "MOD-1")

    assert err.value.translation_key == "no_message_selected"


async def test_show_on_display_goes_through_the_text_entity() -> None:
    """The display is written through ``text.set_value``, never past it.

    The text entity is the one place that knows what the display last showed,
    so writing to the bus directly would leave its value standing while the
    display already shows something else.
    """
    hass = MagicMock()
    hass.services.async_call = AsyncMock()
    registry = MagicMock()
    registry.async_get_entity_id.return_value = "text.display"

    with patch(f"{_HELPERS}.er.async_get", return_value=registry):
        await async_show_on_display(hass, "MOD-1", "Hello")

    hass.services.async_call.assert_awaited_once_with(
        "text",
        "set_value",
        {"entity_id": "text.display", "value": "Hello"},
        blocking=True,
    )


async def test_show_on_display_without_a_text_entity_raises() -> None:
    """A module with no display entity reports that, rather than failing later."""
    hass = MagicMock()
    hass.services.async_call = AsyncMock()
    registry = MagicMock()
    registry.async_get_entity_id.return_value = None

    with (
        patch(f"{_HELPERS}.er.async_get", return_value=registry),
        pytest.raises(HomeAssistantError) as err,
    ):
        await async_show_on_display(hass, "MOD-1", "Hello")

    assert err.value.translation_key == "no_display_entity"
    hass.services.async_call.assert_not_awaited()


@pytest.mark.parametrize(
    ("typ", "expected"),
    [
        (b"\x01\x01", True),  # XL-1
        (b"\x01\x03", True),  # XL-2 (IO II)
        (b"\x01\x04", True),  # Touch
        (b"\x32\x01", True),  # Compact
        (b"\x32\x28", False),  # Smart Sensor
        (b"\x0a\x01", False),  # Smart Out R
        (b"\x1e\x01", False),  # Smart Com E
    ],
)
def test_is_controller(typ: bytes, expected: bool) -> None:
    """Every Smart Controller is recognised by its type code alone."""
    assert is_controller(typ) is expected
