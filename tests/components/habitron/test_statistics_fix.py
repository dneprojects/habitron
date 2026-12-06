"""Tests for the delayed fix of the statistics of reshaped sensors."""

from datetime import timedelta
from functools import partial
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
)

from custom_components.habitron import _async_fix_statistics, async_migrate_entry
from custom_components.habitron.const import CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_SEA
from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.statistics import (
    get_metadata,
    update_statistics_issues,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .const import MOCK_CONFIG_DATA, MOCK_UID

_DELAY = timedelta(minutes=15)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    recorder_db_url: str, enable_custom_integrations: None
) -> None:
    """Order the recorder before ``hass``, as ``recorder_mock`` requires."""


_CLEARED = ("MOD-1_ekey_identifier", "MOD-1_ekey_finger", "MOD-1_module_status")
_RELABELLED = ("rt_1_timeout_0", "MOD-1_logic_2")
_UNTOUCHED = ("MOD-1_ekey_finger_name", "MOD-1_temperature")


def _register_sensors(
    entity_registry: er.EntityRegistry, entry: MockConfigEntry
) -> dict[str, str]:
    return {
        unique_id: entity_registry.async_get_or_create(
            "sensor", DOMAIN, unique_id, config_entry=entry
        ).entity_id
        for unique_id in (*_CLEARED, *_RELABELLED, *_UNTOUCHED)
    }


def _raise_recorder_issues(hass: HomeAssistant, entity_ids: dict[str, str]) -> None:
    """Leave the repairs the racy b3/b4 migration let the recorder raise."""
    for entity_id in entity_ids.values():
        for issue in ("units_changed", "state_class_removed"):
            ir.async_create_issue(
                hass,
                "sensor",
                f"{issue}_{entity_id}",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=issue,
            )


@pytest.mark.parametrize("minor_version", [1, 2])
async def test_statistics_are_fixed_once_after_the_delay(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh: AsyncMock,
    minor_version: int,
) -> None:
    """Unit-only sensors keep their history, the others start new statistics.

    Entries of the racy b3/b4 migration (minor 2) get the fix as well.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_UID,
        version=2,
        minor_version=minor_version,
        data=MOCK_CONFIG_DATA,
    )
    entry.add_to_hass(hass)
    entity_ids = _register_sensors(entity_registry, entry)
    _raise_recorder_issues(hass, entity_ids)
    hass.config.components.add("recorder")
    instance = MagicMock()
    with patch(
        "custom_components.habitron.recorder.get_instance", return_value=instance
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data

        # The compile window still holds states of the old shape.
        freezer.tick(_DELAY - timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert instance.mock_calls == []
        assert entry.minor_version == 2

        freezer.tick(timedelta(seconds=2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    instance.async_clear_statistics.assert_called_once_with(
        [entity_ids[uid] for uid in _CLEARED]
    )
    assert [
        call.args for call in instance.async_update_statistics_metadata.call_args_list
    ] == [(entity_ids[uid],) for uid in _RELABELLED]
    assert {
        tuple(call.kwargs.items())
        for call in instance.async_update_statistics_metadata.call_args_list
    } == {(("new_unit_class", None), ("new_unit_of_measurement", None))}
    assert entry.minor_version == 3
    assert {
        issue_id for domain, issue_id in issue_registry.issues if domain == "sensor"
    } == {
        f"{issue}_{entity_ids[uid]}"
        for uid in _UNTOUCHED
        for issue in ("units_changed", "state_class_removed")
    }
    # Marking it done changes no setting, so the entry is not reloaded.
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is coordinator


async def test_an_unload_before_the_delay_reschedules_the_fix(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    setup_homeassistant: None,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh: AsyncMock,
) -> None:
    """The fix runs only in a loaded entry and is marked done only once it ran."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_UID,
        version=2,
        minor_version=2,
        data=MOCK_CONFIG_DATA,
    )
    entry.add_to_hass(hass)
    _register_sensors(entity_registry, entry)
    hass.config.components.add("recorder")
    instance = MagicMock()
    with patch(
        "custom_components.habitron.recorder.get_instance", return_value=instance
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_unload(entry.entry_id)
        freezer.tick(_DELAY * 2)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert instance.mock_calls == []
        assert entry.minor_version == 2

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        freezer.tick(_DELAY)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    instance.async_clear_statistics.assert_called_once()
    assert entry.minor_version == 3


async def test_without_recorder_the_fix_is_only_marked_done(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """There are no statistics to fix, so the entry just moves on."""
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, minor_version=2, data=MOCK_CONFIG_DATA
    )
    entry.add_to_hass(hass)
    _register_sensors(entity_registry, entry)
    with patch("custom_components.habitron.recorder.get_instance") as get_instance:
        _async_fix_statistics(hass, entry)

    get_instance.assert_not_called()
    assert entry.minor_version == 3


async def test_a_unit_change_leaves_no_repair_after_the_fix(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The real recorder: a counter whose "" unit became none keeps no repair.

    The first compile after the update still sees states with the old "" unit
    and records it in the metadata; without the fix the states without a unit
    then raise ``units_changed`` on every compile.
    """
    assert await async_setup_component(hass, "sensor", {})
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, minor_version=2, data=MOCK_CONFIG_DATA
    )
    entry.add_to_hass(hass)
    entity_id = entity_registry.async_get_or_create(
        "sensor", DOMAIN, "MOD-1_logic_1", config_entry=entry
    ).entity_id
    issue_id = f"units_changed_{entity_id}"
    # Next full hour: every move goes forward, whatever the wall clock says.
    start = (dt_util.utcnow() + timedelta(hours=1)).replace(
        minute=0, second=0, microsecond=0
    )

    freezer.move_to(start + timedelta(minutes=1))
    hass.states.async_set(
        entity_id,
        "3",
        {"state_class": "measurement", "unit_of_measurement": ""},
    )
    await async_wait_recording_done(hass)
    do_adhoc_statistics(hass, start=start)
    await async_wait_recording_done(hass)

    freezer.move_to(start + timedelta(minutes=6))
    hass.states.async_set(entity_id, "4", {"state_class": "measurement"})
    await async_wait_recording_done(hass)
    do_adhoc_statistics(hass, start=start + timedelta(minutes=5))
    await async_wait_recording_done(hass)
    # What the frontend asks the recorder for when the repairs page opens.
    await recorder_mock.async_add_executor_job(update_statistics_issues, hass)
    assert issue_registry.async_get_issue("sensor", issue_id) is not None

    _async_fix_statistics(hass, entry)
    await async_wait_recording_done(hass)
    assert issue_registry.async_get_issue("sensor", issue_id) is None

    freezer.move_to(start + timedelta(minutes=11))
    do_adhoc_statistics(hass, start=start + timedelta(minutes=10))
    await async_wait_recording_done(hass)
    await recorder_mock.async_add_executor_job(update_statistics_issues, hass)

    metadata = await recorder_mock.async_add_executor_job(
        partial(get_metadata, hass, statistic_ids={entity_id})
    )
    assert metadata[entity_id][1]["unit_of_measurement"] is None
    assert issue_registry.async_get_issue("sensor", issue_id) is None


async def test_the_sea_entry_skips_the_statistics_fix(hass: HomeAssistant) -> None:
    """The Smart Energy Agent has none of the reshaped sensors."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        minor_version=2,
        data={CONF_ENTRY_TYPE: ENTRY_TYPE_SEA},
    )
    entry.add_to_hass(hass)

    await async_migrate_entry(hass, entry)

    assert entry.minor_version == 3
