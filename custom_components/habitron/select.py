"""Platform for select integration."""

from dataclasses import replace
import logging
from typing import cast

from habitron_client import (
    GROUP_MODES,
    Module,
    Router,
    Sensor,
    SmartController,
    decode_alarm,
    decode_daytime,
    decode_group_mode,
)

from homeassistant.components.assist_pipeline import (
    AssistPipelineSelect,
    VadSensitivitySelect,
)
from homeassistant.components.assist_satellite import AssistSatelliteConfiguration
from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._helpers import async_subscribe_member, habitron_command, hbtn_device_info
from .const import ATTR_MESSAGE_ID, CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_SEA
from .coordinator import HabitronConfigEntry, HbtnCoordinator, LoggingLevels
from .sea import SEA_SELECTS, SeaConfigEntry, SeaSelect
from .ws_provider import HabitronWebRTCProvider
from .ws_provider.entity import HbtnPanelEntity
from .ws_provider.provider import SIGNAL_WAKE_WORDS

PARALLEL_UPDATES = 1
_LOGGER = logging.getLogger(__name__)

# Options by the library's mode keys; the group's user modes get the names
# the router gives them.
DAYTIME_OPTIONS = {"day": "day", "night": "night"}
ALARM_OPTIONS = {"off": "off", "on": "on"}
FIXED_GROUP_OPTIONS = {key: key for key in GROUP_MODES if key not in ("user1", "user2")}
# "update" is a hub-internal state, never chosen by a user.
RESERVED_GROUP_NAMES = {*FIXED_GROUP_OPTIONS, "update"}


def _alarm_key(mode: int) -> str | None:
    """Return the alarm option key of a mode byte."""
    alarm = decode_alarm(mode)
    return None if alarm is None else ("on" if alarm else "off")


def user_mode_names(user1: str, user2: str) -> tuple[str, str]:
    """Return option names for the router's two user modes, made unique."""
    taken = set(RESERVED_GROUP_NAMES)
    names: list[str] = []
    for idx, raw in enumerate((user1, user2), start=1):
        base = raw.strip()
        if not base or not base.isprintable():
            base = f"user{idx}"
        name, suffix = base, 2
        while name.lower() in taken:
            name = f"{base} {suffix}"
            suffix += 1
        taken.add(name.lower())
        names.append(name)
    return names[0], names[1]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add input_select for passed config_entry in HA."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
        sea_entry = cast(SeaConfigEntry, entry)
        async_add_entities(
            SeaSelect(sea_entry.runtime_data, description)
            for description in SEA_SELECTS
        )
        return
    coordinator = entry.runtime_data
    router = coordinator.router

    new_devices: list[SelectEntity] = []
    for hbt_module in router.modules:
        if isinstance(hbt_module, SmartController) and hbt_module.is_touch:
            new_devices.append(HbtnAssistPipelineSelect(hass, hbt_module))
            new_devices.append(HbtnVadSensitivitySelect(hass, hbt_module))
            if coordinator.ws_provider is not None:
                new_devices.append(
                    HbtnWakeWordSelect(hbt_module, coordinator.ws_provider)
                )
        if hbt_module.messages:
            new_devices.append(HbtnStoredMessageSelect(hbt_module, coordinator))
        if hbt_module.is_controller and hbt_module.group != 0:
            # Per group, on the controllers; group 0 already sits on the router.
            for mode_cls in (HbtnSelectDaytimeMode, HbtnSelectAlarmMode):
                new_devices.append(
                    mode_cls(hbt_module, router, coordinator, len(new_devices))
                )
            new_devices.append(
                HbtnSelectGroupMode(hbt_module, router, coordinator, len(new_devices))
            )
    for mode_cls in (HbtnSelectDaytimeMode, HbtnSelectAlarmMode):
        new_devices.append(mode_cls(0, router, coordinator, len(new_devices)))
    new_devices.append(HbtnSelectGroupMode(0, router, coordinator, len(new_devices)))
    for log_level in coordinator.loglvl:
        new_devices.append(
            HbtnSelectLoggingLevel(coordinator, log_level, len(new_devices))
        )

    if new_devices:
        async_add_entities(new_devices)


class HbtnMode(CoordinatorEntity[HbtnCoordinator], SelectEntity):
    """A mode field of a group, decoded from the group's mode byte."""

    _attr_has_entity_name = True
    _default: str = ""
    _key: str = ""
    _router_key: str = ""

    def __init__(
        self,
        module: int | Module,
        hbtnr: Router,
        coord: HbtnCoordinator,
        idx: int,
        options: dict[str, str],
    ) -> None:
        """Initialize a Habitron mode; ``module`` 0 means the router's group 0."""
        super().__init__(coord, context=idx)
        self.idx = idx
        self._module: Module | Router = hbtnr if isinstance(module, int) else module
        self._group = 0 if isinstance(self._module, Router) else self._module.group
        self._mode_options = options
        self._attr_options = list(options)
        self._attr_translation_key = self._key
        self._attr_translation_placeholders = {"group": str(self._group)}
        self._attr_device_info = hbtn_device_info(self._module.uid)
        if isinstance(self._module, Router):
            self._attr_unique_id = (
                f"{hbtnr.uid}_group_0_{self._router_key or self._key}"
            )
        else:
            self._attr_unique_id = f"{self._module.uid}_{self._key}"
        # Until the first valid report the sub-field may still read 0.
        self._attr_current_option = (
            self._option_of(self._decode(int(self._module.mode.value))) or self._default
        )

    @staticmethod
    def _decode(mode: int) -> str | None:
        """Return the key of this field in the mode byte ``mode``."""
        raise NotImplementedError

    def _option_of(self, key: str | None) -> str | None:
        """Return the option carrying ``key``, if any."""
        for option, option_key in self._mode_options.items():
            if option_key == key:
                return option
        return None

    async def async_added_to_hass(self) -> None:
        """Follow the pushed mode byte of the group."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self._module.mode, self._handle_coordinator_update)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator, get current module mode."""
        mode = int(self._module.mode.value)
        if mode == 0:
            # The hub reports 0 only while it is not initialised.
            return
        if (option := self._option_of(self._decode(mode))) is None:
            # Not reported yet, or a value no option stands for.
            _LOGGER.debug("Mode byte %s has no %s option", mode, self._key)
            return
        self._attr_current_option = option
        self.async_write_ha_state()


class HbtnSelectDaytimeMode(HbtnMode):
    """Daytime mode object."""

    _default = "day"
    _key = "daytime_mode"
    _decode = staticmethod(decode_daytime)

    def __init__(
        self, module: int | Module, hbtnr: Router, coord: HbtnCoordinator, idx: int
    ) -> None:
        """Initialize daytime mode selector."""
        super().__init__(module, hbtnr, coord, idx, DAYTIME_OPTIONS)

    @habitron_command
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        await self.coordinator.client.set_daytime_mode(self._group, option == "day")


class HbtnSelectAlarmMode(HbtnMode):
    """Alarm mode object."""

    _default = "off"
    _key = "alarm_mode"
    _decode = staticmethod(_alarm_key)

    def __init__(
        self, module: int | Module, hbtnr: Router, coord: HbtnCoordinator, idx: int
    ) -> None:
        """Initialize alarm mode selector."""
        super().__init__(module, hbtnr, coord, idx, ALARM_OPTIONS)

    @habitron_command
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        await self.coordinator.client.set_alarm_mode(self._group, option == "on")


class HbtnSelectGroupMode(HbtnMode):
    """Group mode object."""

    _default = "present"
    _key = "group_mode"
    _router_key = "mode"
    _decode = staticmethod(decode_group_mode)

    def __init__(
        self, module: int | Module, hbtnr: Router, coord: HbtnCoordinator, idx: int
    ) -> None:
        """Initialize group mode selector."""
        user1, user2 = user_mode_names(hbtnr.user1_name, hbtnr.user2_name)
        options = {
            **FIXED_GROUP_OPTIONS,
            user1: "user1",
            user2: "user2",
        }
        super().__init__(module, hbtnr, coord, idx, options)

    @habitron_command
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        await self.coordinator.client.set_group_mode(
            self._group, GROUP_MODES[self._mode_options[option]]
        )


class HbtnSelectLoggingLevel(CoordinatorEntity[HbtnCoordinator], SelectEntity):
    """Logging level object."""

    _attr_has_entity_name = True
    _attr_translation_key = "habitron_loglevel"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = [level.name for level in LoggingLevels]

    def __init__(self, coordinator: HbtnCoordinator, level: Sensor, idx: int) -> None:
        """Initialize a hub logging-level selector."""
        super().__init__(coordinator, context=idx)
        self.idx = idx
        self._level = level
        self._nmbr = level.nmbr
        self._attr_name = level.name
        self._attr_unique_id = (
            f"{coordinator.uid}_log_level_{level.name.rsplit(' ', 1)[-1].lower()}"
        )
        self._attr_device_info = hbtn_device_info(coordinator.uid)

    async def async_added_to_hass(self) -> None:
        """Follow the host readings, which arrive outside the bus poll."""
        await super().async_added_to_hass()
        async_subscribe_member(self, self._level, self.async_write_ha_state)

    @property
    def current_option(self) -> str | None:
        """Return the current level name."""
        value = int(float(self._level.value or 0) / 10)
        for level in LoggingLevels:
            if level.value == value:
                return level.name
        return None

    @habitron_command
    async def async_select_option(self, option: str) -> None:
        """Change the selected option."""
        await self.coordinator.client.set_log_level(
            self._nmbr, LoggingLevels[option].value * 10
        )


class HbtnStoredMessageSelect(
    CoordinatorEntity[HbtnCoordinator], SelectEntity, RestoreEntity
):
    """The messages stored in a module; picking one does not send it."""

    _attr_has_entity_name = True
    _attr_translation_key = "stored_message"

    def __init__(self, module: Module, coordinator: HbtnCoordinator) -> None:
        """Initialize the stored-message list."""
        super().__init__(coordinator)
        self._module = module
        self._attr_unique_id = f"{module.uid}_stored_message"
        self._attr_device_info = hbtn_device_info(module.uid)
        self._attr_options = [f"{msg.nmbr}: {msg.name}" for msg in module.messages]
        self._attr_current_option = (
            self._attr_options[0] if self._attr_options else None
        )

    async def async_added_to_hass(self) -> None:
        """Restore the previous choice, falling back to the first message."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in self._attr_options:
            self._attr_current_option = last_state.state

    @property
    def extra_state_attributes(self) -> dict[str, int] | None:
        """Expose the bus id of the current option."""
        if self._attr_current_option is None:
            return None
        return {ATTR_MESSAGE_ID: int(self._attr_current_option.split(":", 1)[0])}

    async def async_select_option(self, option: str) -> None:
        """Record the choice. Nothing is sent -- see the class docstring."""
        self._attr_current_option = option
        self.async_write_ha_state()


class HbtnAssistPipelineSelect(AssistPipelineSelect):
    """The Assist pipeline a panel's satellite uses."""

    _attr_has_entity_name = True

    def __init__(self, hass: HomeAssistant, module: SmartController) -> None:
        """Initialize the pipeline select on the panel's device."""
        super().__init__(hass, DOMAIN, module.uid)
        self._attr_device_info = hbtn_device_info(module.uid)


class HbtnVadSensitivitySelect(VadSensitivitySelect):
    """How quickly a panel's satellite decides the speaker has finished."""

    _attr_has_entity_name = True

    def __init__(self, hass: HomeAssistant, module: SmartController) -> None:
        """Initialize the VAD sensitivity select on the panel's device."""
        super().__init__(hass, module.uid)
        self._attr_device_info = hbtn_device_info(module.uid)


class HbtnWakeWordSelect(HbtnPanelEntity, SelectEntity):
    """The wake word a panel listens for, once its app reports them."""

    _attr_has_entity_name = True
    _attr_translation_key = "wake_word"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(
        self, module: SmartController, provider: HabitronWebRTCProvider
    ) -> None:
        """Initialize the wake word select on the panel's device."""
        self._provider = provider
        self._stream_name = module.stream_name
        self._attr_unique_id = f"{module.uid}-wake_word"
        self._attr_device_info = hbtn_device_info(module.uid)

    @property
    def _config(self) -> AssistSatelliteConfiguration | None:
        return self._provider.wake_words.get(self._stream_name)

    @property
    def available(self) -> bool:
        """Return True once the connected panel reported its wake words."""
        return super().available and bool(
            self._config and self._config.available_wake_words
        )

    @property
    def options(self) -> list[str]:
        """Return the ids of the panel's wake words."""
        config = self._config
        return [word.id for word in config.available_wake_words] if config else []

    @property
    def current_option(self) -> str | None:
        """Return the active wake word."""
        config = self._config
        active = config.active_wake_words if config else []
        return next((word for word in active if word in self.options), None)

    async def async_added_to_hass(self) -> None:
        """Follow the wake words the panel reports."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_WAKE_WORDS.format(self._stream_name),
                self.async_write_ha_state,
            )
        )

    async def async_select_option(self, option: str) -> None:
        """Activate the wake word on the panel."""
        if (
            satellite := self._provider.assist_satellites.get(self._stream_name)
        ) is None or (config := self._config) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="webrtc_no_active_client",
                translation_placeholders={"stream_name": self._stream_name},
            )
        await satellite.async_set_configuration(
            replace(config, active_wake_words=[option])
        )
