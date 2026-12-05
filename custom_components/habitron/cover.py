"""Platform for cover integration."""

import asyncio
import logging
from typing import Any

from habitron_client import Cover, HabitronError, Module

from homeassistant.components.cover import (
    ATTR_POSITION,
    ATTR_TILT_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ._helpers import (
    HbtnAreaMixin,
    async_deviating_area,
    async_known_unique_ids,
    async_subscribe_member,
    habitron_command,
    hbtn_device_info,
)
from .coordinator import HabitronConfigEntry, HbtnCoordinator

PARALLEL_UPDATES = 1

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add covers for passed config_entry in HA."""
    coordinator = entry.runtime_data
    router = coordinator.router
    # Snapshot before adding so a cover's deviating area is stamped only at
    # first creation and a reload never overwrites a later user area choice.
    known_unique_ids = async_known_unique_ids(hass, entry.entry_id)

    new_devices: list[CoverEntity] = []
    for hbt_module in router.modules:
        for mod_cover in hbt_module.covers:
            if mod_cover.nmbr < 0:  # disabled
                continue
            cover: HbtnShutter | None = None
            if abs(mod_cover.type) == 1:  # shutter
                cover = HbtnShutter(
                    mod_cover, hbt_module, coordinator, len(new_devices)
                )
            elif abs(mod_cover.type) == 2:  # shutter with tilt
                cover = HbtnBlind(mod_cover, hbt_module, coordinator, len(new_devices))
            if cover is None:
                continue
            if cover.unique_id not in known_unique_ids:
                cover.set_initial_area(
                    async_deviating_area(hass, router, mod_cover.area, hbt_module.area)
                )
            new_devices.append(cover)

    if new_devices:
        async_add_entities(new_devices)


class HbtnShutter(HbtnAreaMixin, CoordinatorEntity[HbtnCoordinator], CoverEntity):
    """Representation of a shutter cover."""

    _attr_has_entity_name = True
    _attr_device_class = CoverDeviceClass.SHUTTER

    _attr_supported_features = (
        CoverEntityFeature.SET_POSITION
        | CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
    )

    def __init__(
        self,
        cover: Cover,
        module: Module,
        coord: HbtnCoordinator,
        idx: int,
    ) -> None:
        """Initialize an HbtnShutter, pass coordinator to CoordinatorEntity."""
        super().__init__(coord, context=idx)
        self.idx: int = idx
        self._cover: Cover = cover
        self._module: Module = module
        if cover.name.strip() == "":
            self._attr_name = f"Out {cover.nmbr + 1}"
            self._attr_entity_registry_enabled_default = False
        else:
            self._attr_name = cover.name
        self._nmbr: int = cover.nmbr
        if cover.type > 0:
            self._out_up = self._nmbr * 2
            self._out_down = self._nmbr * 2 + 1
        else:
            self._out_up = self._nmbr * 2 + 1
            self._out_down = self._nmbr * 2
        self.stop_delay: int | None = coord.router.cover_autostop_del
        self._stop_task: asyncio.Task[None] | None = None
        self._attr_unique_id: str | None = f"{self._module.uid}_cover_{cover.nmbr}"
        self._attr_device_info = hbtn_device_info(self._module.uid)

    async def async_added_to_hass(self) -> None:
        """Follow the cover and its two motor outputs."""
        await super().async_added_to_hass()
        for member in (
            self._cover,
            self._module.outputs[self._out_up],
            self._module.outputs[self._out_down],
        ):
            async_subscribe_member(self, member, self._handle_coordinator_update)

    async def async_will_remove_from_hass(self) -> None:
        """Entity being removed from hass."""
        if self._stop_task is not None and not self._stop_task.done():
            self._stop_task.cancel()
        await super().async_will_remove_from_hass()

    @property
    def _moving(self) -> int:
        """Return 1 while opening, -1 while closing, 0 at rest."""
        if self._module.outputs[self._out_up].is_on:
            return 1
        if self._module.outputs[self._out_down].is_on:
            return -1
        return 0

    @property
    def _shutter_nmbr(self) -> int:
        """Return the shutter number the bus position commands address."""
        sh_nmbr = self._nmbr + 1
        if self._module.mod_type[:16] == "Smart Controller":
            sh_nmbr -= 2  # map #3..5 to 1..3
            if sh_nmbr < 1:
                sh_nmbr += 5  # ...and 1..2 to 4..5
        return sh_nmbr

    @callback
    def _schedule_stop(self, delay: int) -> None:
        """Schedule a single delayed cover-stop, deduplicated across updates."""
        if self._stop_task is not None and not self._stop_task.done():
            return
        self._stop_task = self.hass.async_create_task(
            self._stop_cover_after_delay(delay),
            name=f"habitron_cover_stop_{self._attr_unique_id}",
        )

    @property
    def current_cover_position(self) -> int | None:
        """Return the current position of the cover."""
        return 100 - int(self._cover.position)

    @property
    def is_closed(self) -> bool | None:
        """Return if the cover is closed, same as position 0."""
        return self.current_cover_position == 0 and self._moving == 0

    @property
    def is_closing(self) -> bool | None:
        """Return if the cover is closing or not."""
        return self._moving < 0

    @property
    def is_opening(self) -> bool | None:
        """Return if the cover is opening or not."""
        return self._moving > 0

    @callback
    def _handle_coordinator_update(self) -> None:
        """Stop a motor still running at its end position, then write the state."""
        self.stop_delay = self.coordinator.router.cover_autostop_del
        position = self.current_cover_position
        moving = self._moving
        # ``None`` means the router has the automatic switch-off disabled.
        if self.stop_delay is not None and (
            (moving == 1 and position == 100) or (moving == -1 and position == 0)
        ):
            self._schedule_stop(self.stop_delay)
        self.async_write_ha_state()

    async def _stop_cover_after_delay(self, delay_time: int) -> None:
        await asyncio.sleep(delay_time)
        if (moving := self._moving) == 0:
            return
        output = self._out_up if moving == 1 else self._out_down
        try:
            await self.coordinator.client.set_output(
                self._module.addr, output + 1, False
            )
        except HabitronError as err:
            _LOGGER.error("Could not stop cover %s: %s", self.entity_id, err)

    @habitron_command
    async def async_stop_cover(self, /, **kwargs: Any) -> None:
        """Stop the cover."""
        await self.coordinator.client.set_output(
            self._module.addr, self._out_up + 1, False
        )
        await self.coordinator.client.set_output(
            self._module.addr, self._out_down + 1, False
        )

    @habitron_command
    async def async_open_cover(self, /, **kwargs: Any) -> None:
        """Open the cover."""
        await self.coordinator.client.set_output(
            self._module.addr, self._out_up + 1, True
        )

    @habitron_command
    async def async_close_cover(self, /, **kwargs: Any) -> None:
        """Close the cover."""
        await self.coordinator.client.set_output(
            self._module.addr, self._out_down + 1, True
        )

    @habitron_command
    async def async_set_cover_position(self, /, **kwargs: Any) -> None:
        """Move the cover to position."""
        position = int(kwargs[ATTR_POSITION])
        if self.current_cover_position == position:
            return
        await self.coordinator.client.set_shutterpos(
            self._module.addr, self._shutter_nmbr, 100 - position
        )


class HbtnBlind(HbtnShutter):
    """Representation of a shutter cover with tilt control."""

    _attr_supported_features = (
        CoverEntityFeature.SET_POSITION
        | CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_TILT_POSITION
        | CoverEntityFeature.OPEN_TILT
        | CoverEntityFeature.CLOSE_TILT
    )
    _attr_device_class = CoverDeviceClass.BLIND

    @property
    def current_cover_tilt_position(self) -> int | None:
        """Return the current tilt position of the cover."""
        return 100 - self._cover.tilt

    async def _set_tilt(self, tilt_position: int) -> None:
        """Send an HA tilt position (100 = open) to the bus."""
        await self.coordinator.client.set_blindtilt(
            self._module.addr, self._shutter_nmbr, 100 - tilt_position
        )

    @habitron_command
    async def async_set_cover_tilt_position(self, /, **kwargs: Any) -> None:
        """Set the tilt angle."""
        await self._set_tilt(int(kwargs[ATTR_TILT_POSITION]))

    @habitron_command
    async def async_open_cover_tilt(self, /, **kwargs: Any) -> None:
        """Open the slats."""
        await self._set_tilt(100)

    @habitron_command
    async def async_close_cover_tilt(self, /, **kwargs: Any) -> None:
        """Close the slats."""
        await self._set_tilt(0)
