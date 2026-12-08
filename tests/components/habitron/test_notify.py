"""Tests for the Habitron notify platform (GSM/SMS, v2 model)."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import HabitronTimeoutError, HbtnCommand, Module, Router
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.habitron.const import DOMAIN
from custom_components.habitron.notify import HbtnGSMMessage, async_setup_entry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er


def _gsm_module() -> Module:
    module = Module(uid="MOD-GSM", addr=5, typ=b"\x1e\x03", name="GSM")
    module.messages = [HbtnCommand(name="Alarm", nmbr=3)]
    module.gsm_numbers = [HbtnCommand(name="0170 1234", nmbr=1)]
    return module


def _coordinator() -> MagicMock:
    coordinator = MagicMock()
    coordinator.client = AsyncMock()
    return coordinator


def test_gsm_message_unique_id() -> None:
    """The SMS entity's unique id is keyed by the stable number index."""
    module = _gsm_module()
    entity = HbtnGSMMessage(module, module.gsm_numbers[0], _coordinator())
    assert entity.unique_id == "MOD-GSM_sms_1"
    assert entity.translation_key == "sms"
    assert entity.translation_placeholders == {"name": "0170 1234"}


async def test_gsm_message_sends_known_message() -> None:
    """A stored message name is resolved and sent as an SMS."""
    coordinator = _coordinator()
    module = _gsm_module()
    entity = HbtnGSMMessage(module, module.gsm_numbers[0], coordinator)
    await entity.async_send_message("Alarm")
    coordinator.client.send_sms.assert_awaited_with(5, 3, 1)


async def test_async_setup_entry_builds_sms_entities(hass: HomeAssistant) -> None:
    """async_setup_entry creates one SMS entity per GSM number."""
    module = _gsm_module()
    router = Router(uid="ROUTER-1")
    router.modules = [module]
    entry = MagicMock()
    entry.runtime_data.router = router

    added: list = []
    # The platform registers its two entity services on setup; called directly
    # like this there is none, so stand one in.
    with patch(
        "custom_components.habitron.notify.entity_platform.async_get_current_platform",
        return_value=MagicMock(),
    ):
        await async_setup_entry(hass, entry, added.extend)  # pylint: disable=home-assistant-tests-direct-platform-async-setup-entry
    assert len(added) == 1
    assert isinstance(added[0], HbtnGSMMessage)


async def test_send_message_service_reaches_bus(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """``notify.send_message`` resolves a stored message and sends the SMS.

    Public path: full setup creates the SMS notify entity for a GSM module,
    then a real service call routes the (resolved) message id to the bus client.
    """
    module = _gsm_module()
    router = Router(uid="rt_1")
    router.modules = [module]
    _entry, client = await real_setup(router)

    entity_id = er.async_get(hass).async_get_entity_id(
        "notify", DOMAIN, "MOD-GSM_sms_1"
    )
    assert entity_id is not None

    await hass.services.async_call(
        "notify",
        "send_message",
        {"entity_id": entity_id, "message": "Alarm"},
        blocking=True,
    )
    # "Alarm" -> stored message id 3; SMS contact id 1.
    client.send_sms.assert_awaited_once_with(5, 3, 1)


async def test_unknown_text_is_rejected(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """Free text that is no stored message fails the action instead of vanishing."""
    router = Router(uid="rt_1")
    router.modules = [_gsm_module()]
    _entry, client = await real_setup(router)
    entity_id = er.async_get(hass).async_get_entity_id(
        "notify", DOMAIN, "MOD-GSM_sms_1"
    )

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            "notify",
            "send_message",
            {"entity_id": entity_id, "message": "free text"},
            blocking=True,
        )

    assert err.value.translation_key == "unknown_stored_message"
    client.send_sms.assert_not_awaited()


async def test_bus_error_is_translated(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """A failing SMS command surfaces as a translated error."""
    router = Router(uid="rt_1")
    router.modules = [_gsm_module()]
    _entry, client = await real_setup(router)
    client.send_sms.side_effect = HabitronTimeoutError("no answer")
    entity_id = er.async_get(hass).async_get_entity_id(
        "notify", DOMAIN, "MOD-GSM_sms_1"
    )

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "notify",
            "send_message",
            {"entity_id": entity_id, "message": "Alarm"},
            blocking=True,
        )

    assert err.value.translation_key == "command_failed"


async def test_sms_unique_id_migrated_keeping_entity_id(
    hass: HomeAssistant,
    real_setup: Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]],
) -> None:
    """An SMS target keyed by its number text moves to the index, same entity_id."""
    registry = er.async_get(hass)
    router = Router(uid="rt_1")
    router.modules = [_gsm_module()]

    def _former_version(entry: MockConfigEntry) -> None:
        registry.async_get_or_create(
            "notify",
            DOMAIN,
            "MOD-GSM_sms_01701234",
            config_entry=entry,
            suggested_object_id="gsm_sms_0170_1234",
        )

    await real_setup(router, prepare=_former_version)
    old_entity_id = "notify.gsm_sms_0170_1234"

    assert (
        registry.async_get_entity_id("notify", DOMAIN, "MOD-GSM_sms_01701234") is None
    )
    assert registry.async_get_entity_id("notify", DOMAIN, "MOD-GSM_sms_1") == (
        old_entity_id
    )
    assert hass.states.get(old_entity_id) is not None
