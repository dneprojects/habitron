"""Camera platform for Habitron integration in Home Assistant."""

import logging

from habitron_client import Module
from webrtc_models import RTCIceCandidateInit

from homeassistant.components.camera import (
    Camera,
    CameraEntityFeature,
    WebRTCSendMessage,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from ._helpers import hbtn_device_info
from .const import DOMAIN
from .coordinator import HabitronConfigEntry, HbtnCoordinator
from .ws_provider import HabitronWebRTCProvider
from .ws_provider.entity import HbtnPanelEntity

PARALLEL_UPDATES = 1

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Habitron cameras from a config entry."""
    coordinator: HbtnCoordinator = entry.runtime_data
    hbtn_rt = coordinator.router
    if coordinator.ws_provider is None:
        _LOGGER.error("WebRTC provider not available on the coordinator")
        return
    provider: HabitronWebRTCProvider = coordinator.ws_provider

    new_devices: list[Camera] = []
    for hbt_module in hbtn_rt.modules:
        if hbt_module.mod_type == "Smart Controller Touch":
            new_devices.append(HbtnCam(hbt_module, len(new_devices), provider))

    if new_devices:
        async_add_entities(new_devices)
        _LOGGER.debug("Added %d Habitron WebRTC camera(s)", len(new_devices))
    else:
        _LOGGER.debug("No Habitron Smart Controller Touch modules found")


class HbtnCam(HbtnPanelEntity, Camera):
    """Habitron Camera entity (the phone publishes media; HA just negotiates)."""

    _attr_has_entity_name = True
    _attr_translation_key = "camera"
    _attr_supported_features = CameraEntityFeature.STREAM | CameraEntityFeature.ON_OFF
    _attr_is_on = True

    def __init__(
        self,
        module: Module,
        idx: int,
        provider: HabitronWebRTCProvider,
    ) -> None:
        """Initialize the camera entity."""
        super().__init__()
        self._stream_name = getattr(module, "stream_name", "")
        self.idx: int = idx
        self._module: Module = module
        self._attr_unique_id = f"{self._module.uid}_camera"
        self._attr_device_info = hbtn_device_info(self._module.uid)
        self._provider = provider

    async def stream_source(self) -> str:
        """Return the source of the stream."""
        return f"habitron://{self._stream_name}"

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return bytes of camera image."""
        if not self._attr_is_on:
            _LOGGER.debug("Camera is off, cannot fetch image")
            return None

        _LOGGER.debug(
            "Requesting still image from provider for stream: %s", self._stream_name
        )
        return await self._provider.async_take_snapshot(stream_name=self._stream_name)

    async def async_turn_on(self) -> None:
        """Turn on the camera."""
        self._attr_is_on = True
        self.async_write_ha_state()
        _LOGGER.debug("Camera turned on: %s", self.entity_id)

    async def async_turn_off(self) -> None:
        """Turn off the camera."""
        self._attr_is_on = False
        self.async_write_ha_state()
        _LOGGER.debug("Camera turned off: %s", self.entity_id)

    async def async_handle_async_webrtc_offer(
        self, offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        """Handle the WebRTC offer coming from the HA frontend."""
        if not self._attr_is_on:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="camera_off"
            )
        await self._provider.async_handle_async_webrtc_offer(
            camera=self,
            offer_sdp=offer_sdp,
            session_id=session_id,
            send_message=send_message,
        )

    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        """Forward frontend ICE candidates to the provider."""
        await self._provider.async_on_webrtc_candidate(session_id, candidate)

    @callback
    def close_webrtc_session(self, session_id: str) -> None:
        """Release the provider's state of a closed session."""
        self._provider.async_close_session(session_id)
