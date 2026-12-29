"""The Habitron integration."""

from collections.abc import Callable, Iterable
from datetime import timedelta
import logging
import re
from typing import Any, Final, cast

from homeassistant.components import recorder
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntryState, UpdateListenerType
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HassJob, HassJobType, HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.typing import ConfigType

from .const import CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_SEA, SEA_ID
from .coordinator import HabitronConfigEntry, HbtnCoordinator
from .health import async_remove_module_issues, async_setup_module_health_issues
from .pairing import async_clear_refused, async_remove_issues
from .sea import SeaConfigEntry, async_setup_sea_entry, async_unload_sea_entry
from .services import async_setup_services
from .smart_training import async_setup_smart_training
from .ws_provider import HabitronWebRTCProvider
from .ws_provider.binding import async_remove_bindings

_LOGGER = logging.getLogger(__name__)

# Per-module sensor keys that 3.1.0b1 wrongly appended to the unique_id.
_LEGACY_SUFFIXED_KEYS = ("humidity", "illuminance", "wind", "airquality")
_LEGACY_UID_RE = re.compile(
    r"^(Mod_.+_snsr\d+)_(?:" + "|".join(_LEGACY_SUFFIXED_KEYS) + r")$"
)

# Returns the unique_id an existing entity should carry, or None.
type UniqueIdRule = Callable[[er.RegistryEntry], str | None]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.ASSIST_SATELLITE,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.EVENT,
    Platform.LIGHT,
    Platform.MEDIA_PLAYER,
    Platform.NOTIFY,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.UPDATE,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the Habitron actions."""
    async_setup_services(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: HabitronConfigEntry) -> None:
    """Migrate an old config entry."""
    if entry.version == 1:
        data = {**entry.data}
        if "habitron_host" in data:
            data[CONF_HOST] = data.pop("habitron_host")
        data.pop("update_interval", None)
        hass.config_entries.async_update_entry(
            entry, data=data, version=2, minor_version=1
        )
    if entry.version == 2 and entry.minor_version < 2:
        hass.config_entries.async_update_entry(entry, minor_version=2)
    # A hub entry fixes its statistics after setup (v2.3), the SEA has none.
    if (
        entry.version == 2
        and entry.minor_version < 3
        and entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA
    ):
        hass.config_entries.async_update_entry(entry, minor_version=3)


# Past the 5-minute statistics compile of states still in the old shape.
_STATISTICS_FIX_DELAY: Final = timedelta(minutes=15)

# Sensors that lost their state class; their statistics are cleared.
_STATE_CLASS_REMOVED_RE: Final = re.compile(
    r"_(?:ekey_identifier|ekey_finger|module_status)$"
)
# Sensors whose "" unit became none; their statistics keep their history.
_UNIT_REMOVED_RE: Final = re.compile(r"_(?:timeout|logic)_\d+$")


@callback
def _async_fix_statistics(hass: HomeAssistant, entry: HabitronConfigEntry) -> None:
    """Align the statistics of reshaped sensors and drop the repairs they raised."""
    if "recorder" in hass.config.components:
        to_clear: list[str] = []
        fixed: list[str] = []
        instance = recorder.get_instance(hass)
        for ent in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        ):
            if ent.domain != Platform.SENSOR:
                continue
            if _STATE_CLASS_REMOVED_RE.search(ent.unique_id):
                to_clear.append(ent.entity_id)
            elif _UNIT_REMOVED_RE.search(ent.unique_id):
                # Both are needed: the recorder skips a unit without a unit class.
                instance.async_update_statistics_metadata(
                    ent.entity_id, new_unit_class=None, new_unit_of_measurement=None
                )
            else:
                continue
            fixed.append(ent.entity_id)
        if to_clear:
            instance.async_clear_statistics(to_clear)
        for entity_id in fixed:
            for issue in ("units_changed", "state_class_removed"):
                ir.async_delete_issue(hass, SENSOR_DOMAIN, f"{issue}_{entity_id}")
    hass.config_entries.async_update_entry(entry, minor_version=3)


async def async_setup_entry(hass: HomeAssistant, entry: HabitronConfigEntry) -> None:
    """Set up Habitron from a config entry."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
        await async_setup_sea_entry(hass, cast(SeaConfigEntry, entry))
        return
    coordinator = HbtnCoordinator(hass, entry)

    # Before the first refresh, so a failed setup still cleans up.
    entry.async_on_unload(coordinator.async_clear_router_issue)
    entry.async_on_unload(coordinator.async_close)

    await coordinator.async_config_entry_first_refresh()
    async_clear_refused(hass, entry)

    provider = HabitronWebRTCProvider(
        hass, coordinator.router, entry.entry_id, is_addon=coordinator.is_addon
    )
    entry.async_on_unload(provider.async_close)
    await provider.async_load_bindings()
    coordinator.ws_provider = provider
    provider.async_register_websocket_handlers()

    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_reload_on_change(entry)))

    if entry.version == 2 and entry.minor_version < 3:
        entry.async_on_unload(
            async_call_later(
                hass,
                _STATISTICS_FIX_DELAY,
                HassJob(
                    lambda _now: _async_fix_statistics(hass, entry),
                    job_type=HassJobType.Callback,
                    cancel_on_shutdown=True,
                ),
            )
        )

    # Keep polling with all entities disabled, so the router repair issue can clear.
    entry.async_on_unload(coordinator.async_add_listener(_async_keep_polling))

    _async_cleanup_stale_devices(hass, entry, coordinator)
    _async_cleanup_group0_mode_entities(hass, entry, coordinator)

    # Before the platforms register, so no duplicate entity is ever created.
    _async_migrate_unique_ids(
        hass, entry, (*_UNIQUE_ID_RULES, _uid_scheme_rule(coordinator))
    )

    async_setup_module_health_issues(hass, entry, coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    await async_setup_smart_training(hass, entry, coordinator)


@callback
def _async_keep_polling() -> None:
    """Listen to the coordinator only so it keeps polling."""


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: HabitronConfigEntry,
    device_entry: DeviceEntry,
) -> bool:
    """Allow removing only devices that are no longer on the bus."""
    if config_entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
        return False
    if config_entry.state is not ConfigEntryState.LOADED:
        return False
    coordinator = config_entry.runtime_data
    present_uids = {coordinator.uid, coordinator.router.uid}
    present_uids.update(module.uid for module in coordinator.router.modules)
    return not any(
        identifier[0] == DOMAIN and identifier[1] in present_uids
        for identifier in device_entry.identifiers
    )


async def async_unload_entry(hass: HomeAssistant, entry: HabitronConfigEntry) -> None:
    """Unload a config entry."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
        await async_unload_sea_entry(hass, cast(SeaConfigEntry, entry))
        return
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: HabitronConfigEntry) -> None:
    """Clean up after a deleted entry."""
    async_remove_issues(hass, entry)
    async_remove_module_issues(hass, entry.entry_id)
    await async_remove_bindings(hass, entry.entry_id)


def _entry_config(entry: HabitronConfigEntry) -> tuple[Any, ...]:
    """Return what a setup reads from the entry."""
    return (dict(entry.data), dict(entry.options), entry.title)


def _reload_on_change(
    entry: HabitronConfigEntry,
) -> UpdateListenerType:
    """Return an update listener that reloads when the entry's config changed."""
    loaded = _entry_config(entry)

    async def update_listener(hass: HomeAssistant, entry: HabitronConfigEntry) -> None:
        """Reload, but not for a version or unique id change alone."""
        if _entry_config(entry) != loaded:
            await hass.config_entries.async_reload(entry.entry_id)

    return update_listener


def _async_cleanup_stale_devices(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    coordinator: HbtnCoordinator,
) -> None:
    """Remove devices whose Habitron module is gone."""
    keep_uids: set[str] = {coordinator.uid, coordinator.router.uid, SEA_ID}
    keep_uids.update(module.uid for module in coordinator.router.modules)

    dev_reg = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        # Stale only when none of its Habitron uids is on the bus.
        habitron_uids = {uid for domain, uid in device.identifiers if domain == DOMAIN}
        if habitron_uids and habitron_uids.isdisjoint(keep_uids):
            dev_reg.async_remove_device(device.id)


# The three mode selects a Smart Controller used to carry, by unique_id suffix.
_GROUP_MODE_SUFFIXES: Final = ("daytime_mode", "alarm_mode", "group_mode")


def _async_cleanup_group0_mode_entities(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    coordinator: HbtnCoordinator,
) -> None:
    """Remove the no longer created mode selects of a module in group 0."""
    ent_reg = er.async_get(hass)
    for module in coordinator.router.modules:
        if getattr(module, "group", 0) != 0:
            continue
        for suffix in _GROUP_MODE_SUFFIXES:
            entity_id = ent_reg.async_get_entity_id(
                Platform.SELECT, DOMAIN, f"{module.uid}_{suffix}"
            )
            if entity_id is None:
                continue
            _LOGGER.info(
                "Habitron: removing %s; module %s is in group 0",
                entity_id,
                module.uid,
            )
            ent_reg.async_remove(entity_id)


def _legacy_suffixed_sensor_uid(ent: er.RegistryEntry) -> str | None:
    """Strip the key suffix 3.1.0b1 appended to per-module sensor ids."""
    if ent.domain != "sensor":
        return None
    match = _LEGACY_UID_RE.match(ent.unique_id or "")
    return match.group(1) if match else None


_UNIQUE_ID_RULES: tuple[UniqueIdRule, ...] = (_legacy_suffixed_sensor_uid,)


# Every unique id ever written, mapped onto the ``{device uid}_{key}`` scheme.
_UID_REWRITES: Final = [
    (re.compile(r"^Mod_(?P<u>.+)_ekey_ident_name$"), "{u}_ekey_user_name"),
    (re.compile(r"^Mod_(?P<u>.+)_ekey_fngr_ident$"), "{u}_ekey_finger_name"),
    (re.compile(r"^Mod_(?P<u>.+)_ekey_ident$"), "{u}_ekey_identifier"),
    (re.compile(r"^Mod_(?P<u>.+)_ekey_fngr$"), "{u}_ekey_finger"),
    (re.compile(r"^Mod_(?P<u>.+)_adin(?P<n>\d+)$"), "{u}_analog_in_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_logic(?P<n>\d+)$"), "{u}_logic_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_module_status$"), "{u}_module_status"),
    (re.compile(r"^Mod_(?P<u>.+)_dperc\d+$"), "{u}_cpu_load"),
    (re.compile(r"^Mod_(?P<u>.+)_CPU Temperature$"), "{u}_cpu_temperature"),
    (re.compile(r"^Mod_(?P<u>.+)_PowerTemp$"), "{u}_power_temperature"),
    (
        re.compile(r"^Mod_(?P<u>.+)_snsr\d+_(?P<k>current|voltage|timeout)$"),
        "{u}_{k}_0",
    ),
    (re.compile(r"^Mod_(?P<u>.+)_client_(?P<k>.+)$"), "{u}_client_{k}"),
    (re.compile(r"^Mod_(?P<u>.+)_ccmd(?P<n>\d+)$"), "{u}_collective_command_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_dcmd(?P<n>\d+)$"), "{u}_direct_command_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_vcmd(?P<n>\d+)$"), "{u}_vis_command_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_cntup(?P<n>\d+)$"), "{u}_counter_up_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_cntdown(?P<n>\d+)$"), "{u}_counter_down_{n}"),
    (re.compile(r"^Rt_(?P<u>.+)_powcyc(?P<n>\d+)$"), "{u}_power_cycle_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_restartfwdtable$"), "{u}_restart_forward_table"),
    (re.compile(r"^Rt_(?P<u>.+)_restart_all$"), "{u}_restart_all_modules"),
    (re.compile(r"^Mod_(?P<u>.+)_Activate voice input$"), "{u}_activate_voice_input"),
    # The misspelt "Contoller" shipped in ids too.
    (
        re.compile(r"^Mod_(?P<u>.+)_Climate Cont(?:r)?oller 2$"),
        "{u}_climate_controller_2",
    ),
    (re.compile(r"^Mod_(?P<u>.+)_Microphone Mode$"), "{u}_microphone_mode"),
    (re.compile(r"^Mod_(?P<u>.+)_out(?P<n>\d+)$"), "{u}_output_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_rgbled(?P<n>\d+)$"), "{u}_rgb_led_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_led(?P<n>\d+)$"), "{u}_led_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_flag(?P<n>\d+)$"), "{u}_flag_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_cover(?P<n>\d+)$"), "{u}_cover_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_state(?P<n>\d+)$"), "{u}_state_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_in(?P<n>\d+)$"), "{u}_input_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_evnt(?P<n>\d+)$"), "{u}_event_{n}"),
    (re.compile(r"^Mod_(?P<u>.+)_u(?P<n>\d+)$"), "{u}_ekey_user_{n}"),
    # The suffix is the GSM number's name, so it may hold "+" or letters.
    (re.compile(r"^Mod_(?P<u>.+)_sms(?P<n>.+)$"), "{u}_sms_{n}"),
    (re.compile(r"^Rt_(?P<u>.+)_group_0_(?P<k>.+)$"), "{u}_group_0_{k}"),
    (
        re.compile(r"^Hub_(?P<u>.+)_Logginglevel(?P<k>console|file)$"),
        "{u}_log_level_{k}",
    ),
    (re.compile(r"^Hub_(?P<u>.+)_(?P<k>restart|reboot)$"), "{u}_{k}"),
    (re.compile(r"^mod_(?P<u>.+)_app_update$"), "{u}_app_update"),
    (re.compile(r"^Mod_(?P<u>.+)_update$"), "{u}_firmware_update"),
    (re.compile(r"^Mod_(?P<u>.+)_mediaplayer$"), "{u}_media_player"),
    (re.compile(r"^Mod_(?P<u>.+)_assist_sat$"), "{u}_assist_satellite"),
    # anything else that only carried the prefix
    (re.compile(r"^Mod_(?P<u>.+)_(?P<k>[a-z0-9_]+)$"), "{u}_{k}"),
]

# The set-value number used ``48 + nmbr``; the bus counts from 1.
_SET_VALUE_RE: Final = re.compile(r"^Mod_(?P<u>.+)_number(?P<n>\d+)$")

# ``snsr<n>`` and ``perc<n>`` only resolve via the (already built) bus model.
_MEMBER_KEYS: Final = {
    "Temperature": "temperature",
    "Temperature ext.": "temperature_external",
    "Humidity": "humidity",
    "Illuminance": "illuminance",
    "Wind": "wind",
    "Windpeak": "wind_peak",
    "Airquality": "airquality",
    # Old and current library labels.
    "Memory free": "memory_usage",
    "Memory usage": "memory_usage",
    "Disk free": "disk_usage",
    "Disk usage": "disk_usage",
    "CPU Frequency": "cpu_frequency",
    "CPU load": "cpu_load",
    "CPU Temperature": "cpu_temperature",
}


def _uid_scheme_rule(coordinator: HbtnCoordinator) -> UniqueIdRule:
    """Return a rule mapping the grown ids onto the current scheme."""
    by_uid: dict[str, Any] = {
        coordinator.uid: coordinator,
        coordinator.router.uid: coordinator.router,
    }
    for module in coordinator.router.modules:
        by_uid[module.uid] = module
    # SMS targets were keyed by the number's text before its index.
    sms_by_index = {
        f"{module.uid}_sms_{number.name.replace(' ', '').replace('-', '')}": (
            f"{module.uid}_sms_{number.nmbr}"
        )
        for module in coordinator.router.modules
        for number in module.gsm_numbers
    }

    def _member_key(uid: str, nmbr: int, *, diag: bool) -> str | None:
        device = by_uid.get(uid)
        members = getattr(device, "diags" if diag else "sensors", None)
        if not members or nmbr >= len(members):
            return None
        return _MEMBER_KEYS.get(members[nmbr].name)

    def rule(ent: er.RegistryEntry) -> str | None:
        new_uid = _rewrite(ent)
        if ent.domain == "notify":
            return sms_by_index.get(new_uid or ent.unique_id, new_uid)
        return new_uid

    def _rewrite(ent: er.RegistryEntry) -> str | None:
        uid = ent.unique_id or ""
        if ent.domain == "notify" and uid.endswith("_msg"):
            # The display notify of v2.10.0, with or without ``Mod_`` prefix.
            base = uid.removeprefix("Mod_").removesuffix("_msg")
            return f"{base}_message"
        if (m := _SET_VALUE_RE.match(uid)) is not None:
            return f"{m['u']}_set_temperature_{int(m['n']) - 47}"
        if (m := re.match(r"^Mod_(?P<u>.+)_snsr(?P<n>\d+)$", uid)) is not None:
            # On the hub this form was only ever the CPU frequency, a diag.
            key = _member_key(m["u"], int(m["n"]), diag=m["u"] == coordinator.uid)
            return f"{m['u']}_{key}" if key else None
        if (m := re.match(r"^Mod_(?P<u>.+)_perc(?P<n>\d+)$", uid)) is not None:
            key = _member_key(m["u"], int(m["n"]), diag=False)
            return f"{m['u']}_{key}" if key else None
        for pattern, template in _UID_REWRITES:
            if (m := pattern.match(uid)) is not None:
                return template.format(**m.groupdict())
        if uid.startswith(("Mod_", "Rt_", "Hub_", "mod_")):
            # Would be left behind beside a newly registered entity.
            _LOGGER.warning(
                "Habitron: no id migration for %s (%s); it will be left as it is",
                uid,
                ent.entity_id,
            )
        return None

    return rule


def _async_migrate_unique_ids(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    rules: Iterable[UniqueIdRule],
) -> None:
    """Rewrite this entry's entity unique_ids; the first answering rule wins.

    If the target id already exists, the stale entry is removed instead.
    """
    ent_reg = er.async_get(hass)
    migrated = 0
    for ent in list(er.async_entries_for_config_entry(ent_reg, entry.entry_id)):
        for rule in rules:
            new_uid = rule(ent)
            if new_uid is None or new_uid == ent.unique_id:
                continue
            if ent_reg.async_get_entity_id(ent.domain, DOMAIN, new_uid):
                _LOGGER.info(
                    "Habitron: removing %s (unique_id %s); %s already exists",
                    ent.entity_id,
                    ent.unique_id,
                    new_uid,
                )
                ent_reg.async_remove(ent.entity_id)
            else:
                _LOGGER.info(
                    "Habitron: migrating unique_id %s -> %s",
                    ent.unique_id,
                    new_uid,
                )
                ent_reg.async_update_entity(ent.entity_id, new_unique_id=new_uid)
            migrated += 1
            break
    _LOGGER.debug("Habitron: migrated %d entity unique_ids", migrated)
