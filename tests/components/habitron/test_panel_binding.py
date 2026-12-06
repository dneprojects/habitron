"""Tests for binding SC Touch panels to Home Assistant users."""

from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from habitron_client import Router, Sensor, SetValue, SmartController
import pytest
from pytest_homeassistant.common import CLIENT_ID, MockConfigEntry, MockUser
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from custom_components.habitron.const import (
    CONF_PANEL_USER,
    CONF_UNBIND_PANELS,
    DOMAIN,
    KEY_TOKEN,
)
from custom_components.habitron.ws_provider.binding import PanelBindings
from custom_components.habitron.ws_provider.handlers import register_handlers
from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN
from homeassistant.const import CONF_HOST
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from .const import MOCK_HOST

TOUCH = "Smart Controller Touch"
STREAM = "touch_4"
STREAM_2 = "hall_5"
ISSUE_ID = f"panel_user_changed_{STREAM}"

RealSetup = Callable[..., Awaitable[tuple[MockConfigEntry, AsyncMock]]]


def _touch(uid: str, addr: int, name: str) -> SmartController:
    module = SmartController(
        uid=uid, addr=addr, typ=b"\x01\x04", name=name, mod_type=TOUCH
    )
    module.sensors = [Sensor(name=f"S{i}", nmbr=i, type=2, value=0) for i in range(4)]
    module.setvalues = [SetValue(name=f"T{i}", nmbr=i, value=20.0) for i in range(2)]
    return module


def _router() -> Router:
    router = Router(uid="rt_1")
    router.modules = [_touch("MOD-T", 4, "Touch"), _touch("MOD-H", 5, "Hall")]
    return router


async def _setup(hass: HomeAssistant, real_setup: RealSetup) -> MockConfigEntry:
    entry, _client = await real_setup(_router())
    register_handlers(hass)
    return entry


async def _token(hass: HomeAssistant, user: MockUser) -> str:
    refresh_token = await hass.auth.async_create_refresh_token(user, CLIENT_ID)
    return hass.auth.async_create_access_token(refresh_token)


async def _non_admin(hass: HomeAssistant, name: str) -> tuple[MockUser, str]:
    user = MockUser(name=name).add_to_hass(hass)
    return user, await _token(hass, user)


async def _register(
    hass_ws_client: WebSocketGenerator,
    hass: HomeAssistant,
    token: str | None,
    stream: str = STREAM,
) -> tuple[Any, dict[str, Any]]:
    client = await hass_ws_client(hass, access_token=token)
    await client.send_json_auto_id(
        {"type": "habitron/register_stream", "stream_name": stream, "version": "1"}
    )
    return client, await client.receive_json()


def _update(hass: HomeAssistant, entry: MockConfigEntry, **changes: Any) -> None:
    """Change the entry without the reload its update listener would start."""
    with patch.object(hass.config_entries, "async_reload", return_value=True):
        hass.config_entries.async_update_entry(entry, **changes)


def _bindings(entry: MockConfigEntry) -> PanelBindings:
    return entry.runtime_data.ws_provider.bindings


async def test_first_register_binds_and_same_user_is_accepted(
    hass: HomeAssistant,
    real_setup: RealSetup,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """The first user binds the panel and keeps it on later connections."""
    entry = await _setup(hass, real_setup)
    user, token = await _non_admin(hass, "Panel")

    _client, result = await _register(hass_ws_client, hass, token)
    assert result["success"]
    assert _bindings(entry).users == {STREAM: user.id}
    assert hass_storage[f"{DOMAIN}.panel_users.{entry.entry_id}"]["data"] == {
        STREAM: user.id
    }

    client, result = await _register(hass_ws_client, hass, token)
    assert result["success"]
    await client.send_json_auto_id({"type": "habitron/voice_pipeline_end"})
    assert (await client.receive_json())["success"]


async def test_other_user_refused_until_allowed_in_repairs(
    hass: HomeAssistant,
    real_setup: RealSetup,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
) -> None:
    """Another non-admin is refused, raises an issue, and the fix flow allows it."""
    entry = await _setup(hass, real_setup)
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})
    first, first_token = await _non_admin(hass, "Panel")
    other, other_token = await _non_admin(hass, "Guest")
    await _register(hass_ws_client, hass, first_token)

    _client, result = await _register(hass_ws_client, hass, other_token)

    assert not result["success"]
    assert result["error"]["code"] == "panel_user_not_allowed"
    assert result["error"]["translation_key"] == "panel_user_not_allowed"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.translation_placeholders == {
        "panel": "'Touch'",
        "user": "'Guest'",
        "bound": "'Panel'",
    }
    assert _bindings(entry).users == {STREAM: first.id}

    http = await hass_client()
    flow = await start_repair_fix_flow(http, DOMAIN, ISSUE_ID)
    assert flow["type"] == FlowResultType.MENU
    assert flow["menu_options"] == ["allow", "decline"]
    flow = await process_repair_fix_flow(
        http, flow["flow_id"], {"next_step_id": "allow"}
    )
    assert flow["type"] == FlowResultType.CREATE_ENTRY

    assert _bindings(entry).users == {STREAM: other.id}
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None
    _client, result = await _register(hass_ws_client, hass, other_token)
    assert result["success"]


async def test_declined_user_stays_refused_without_a_new_notice(
    hass: HomeAssistant,
    real_setup: RealSetup,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
) -> None:
    """Declining keeps the binding and does not raise the issue again."""
    entry = await _setup(hass, real_setup)
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})
    first, first_token = await _non_admin(hass, "Panel")
    _other, other_token = await _non_admin(hass, "Guest")
    await _register(hass_ws_client, hass, first_token)
    await _register(hass_ws_client, hass, other_token)

    http = await hass_client()
    flow = await start_repair_fix_flow(http, DOMAIN, ISSUE_ID)
    flow = await process_repair_fix_flow(
        http, flow["flow_id"], {"next_step_id": "decline"}
    )
    _client, result = await _register(hass_ws_client, hass, other_token)

    assert flow["type"] == FlowResultType.CREATE_ENTRY
    assert result["error"]["code"] == "panel_user_not_allowed"
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None
    assert _bindings(entry).users == {STREAM: first.id}


async def test_refusal_notice_goes_when_the_bound_user_returns(
    hass: HomeAssistant, real_setup: RealSetup, hass_ws_client: WebSocketGenerator
) -> None:
    """The repair issue disappears once the panel's own user registers again."""
    await _setup(hass, real_setup)
    _first, first_token = await _non_admin(hass, "Panel")
    _other, other_token = await _non_admin(hass, "Guest")
    await _register(hass_ws_client, hass, first_token)
    await _register(hass_ws_client, hass, other_token)
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is not None

    _client, result = await _register(hass_ws_client, hass, first_token)

    assert result["success"]
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_admin_rebinds_the_panel(
    hass: HomeAssistant,
    real_setup: RealSetup,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    hass_access_token: str,
) -> None:
    """A register by an admin binds the panel to that admin."""
    entry = await _setup(hass, real_setup)
    _user, token = await _non_admin(hass, "Panel")
    await _register(hass_ws_client, hass, token)

    _client, result = await _register(hass_ws_client, hass, hass_access_token)

    assert result["success"]
    assert _bindings(entry).users == {STREAM: hass_admin_user.id}
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_binding_survives_a_reload(
    hass: HomeAssistant,
    real_setup: RealSetup,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """A stored binding is loaded again, and gone panels are dropped."""
    entry = await _setup(hass, real_setup)
    user, token = await _non_admin(hass, "Panel")
    await _register(hass_ws_client, hass, token)
    await _bindings(entry).async_bind("gone_9", user.id)

    reloaded = PanelBindings(hass, entry.entry_id)
    await reloaded.async_load({STREAM})

    assert reloaded.users == {STREAM: user.id}
    assert reloaded.allows(STREAM, user)
    stranger = MockUser(name="Guest").add_to_hass(hass)
    assert not reloaded.allows(STREAM, stranger)


async def test_commands_need_the_registering_connection(
    hass: HomeAssistant,
    real_setup: RealSetup,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """A connection that registered no stream cannot send panel commands."""
    await _setup(hass, real_setup)
    _user, token = await _non_admin(hass, "Panel")
    await _register(hass_ws_client, hass, token)

    client = await hass_ws_client(hass, access_token=token)
    await client.send_json_auto_id({"type": "habitron/voice_pipeline_end"})
    result = await client.receive_json()

    assert not result["success"]
    assert result["error"]["code"] == "unregistered"


async def test_configured_panel_user_serves_every_panel(
    hass: HomeAssistant,
    real_setup: RealSetup,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """The configured panel user serves all panels; the bound user keeps its own."""
    entry = await _setup(hass, real_setup)
    bound, bound_token = await _non_admin(hass, "Old")
    panel_user, panel_token = await _non_admin(hass, "Smart Touch")
    await _register(hass_ws_client, hass, bound_token)
    _update(hass, entry, options={**entry.options, CONF_PANEL_USER: panel_user.id})

    for stream in (STREAM, STREAM_2):
        _client, result = await _register(hass_ws_client, hass, panel_token, stream)
        assert result["success"]
    _client, result = await _register(hass_ws_client, hass, bound_token)

    assert result["success"]
    assert _bindings(entry).users == {STREAM: bound.id}


@pytest.mark.parametrize(
    ("stream", "bound_name"), [(STREAM, "'Old'"), (STREAM_2, "'Smart Touch'")]
)
async def test_other_user_raises_a_notice_despite_a_panel_user(
    hass: HomeAssistant,
    real_setup: RealSetup,
    hass_ws_client: WebSocketGenerator,
    stream: str,
    bound_name: str,
) -> None:
    """With a panel user set, another user is refused with a notice, bound or not."""
    entry = await _setup(hass, real_setup)
    _bound, bound_token = await _non_admin(hass, "Old")
    panel_user, _panel_token = await _non_admin(hass, "Smart Touch")
    _other, other_token = await _non_admin(hass, "Guest")
    await _register(hass_ws_client, hass, bound_token)
    _update(hass, entry, options={**entry.options, CONF_PANEL_USER: panel_user.id})

    _client, result = await _register(hass_ws_client, hass, other_token, stream)

    assert result["error"]["code"] == "panel_user_not_allowed"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"panel_user_changed_{stream}")
    assert issue is not None
    assert issue.translation_placeholders is not None
    assert issue.translation_placeholders["bound"] == bound_name


async def test_options_flow_stores_the_panel_user(
    hass: HomeAssistant,
    setup_homeassistant: None,
    mock_config_entry: MockConfigEntry,
    mock_habitron_client: MagicMock,
    mock_coordinator_setup: None,
    mock_ws_provider: MagicMock,
    mock_coordinator_refresh: AsyncMock,
) -> None:
    """The panel user is saved as an option with a single reload."""
    user = MockUser(name="Smart Touch").add_to_hass(hass)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    with patch.object(
        hass.config_entries, "async_reload", return_value=True
    ) as mock_reload:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: MOCK_HOST, KEY_TOKEN: "", CONF_PANEL_USER: user.id},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options[CONF_PANEL_USER] == user.id
    assert CONF_PANEL_USER not in mock_config_entry.data
    mock_reload.assert_called_once_with(mock_config_entry.entry_id)


async def test_options_flow_releases_a_panel_binding(
    hass: HomeAssistant,
    real_setup: RealSetup,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """An admin releases a panel's binding in the options; its next user is bound."""
    entry = await _setup(hass, real_setup)
    _guest, guest_token = await _non_admin(hass, "Guest")
    other, other_token = await _non_admin(hass, "Smart Touch")
    await _register(hass_ws_client, hass, guest_token)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    schema = result["data_schema"].schema
    field = next(key for key in schema if key == CONF_UNBIND_PANELS)
    assert schema[field].config["options"] == [
        {"value": STREAM, "label": "Touch: 'Guest'"}
    ]
    with (
        patch("custom_components.habitron.config_flow.validate_input"),
        patch("custom_components.habitron.config_flow._async_dial_host"),
        patch(
            "custom_components.habitron.config_flow._async_hub_mac",
            return_value=entry.unique_id,
        ),
        patch.object(hass.config_entries, "async_reload", return_value=True),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            user_input={CONF_HOST: MOCK_HOST, CONF_UNBIND_PANELS: [STREAM]},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _bindings(entry).users == {}
    assert CONF_UNBIND_PANELS not in entry.data

    _client, result = await _register(hass_ws_client, hass, other_token)

    assert result["success"]
    assert _bindings(entry).users == {STREAM: other.id}


UPDATE_DATA = {
    "hub_uid": "192.0.2.99",
    "mod_nmbr": 1,
    "evnt_type": 1,
    "evnt_arg1": 1,
    "evnt_arg2": 1,
}


async def _hub_token_owner(hass: HomeAssistant, real_setup: RealSetup) -> MockUser:
    """Set up a hub whose websocket token belongs to a non-admin."""
    entry, _client = await real_setup(_router())
    owner, owner_token = await _non_admin(hass, "Hub")
    _update(hass, entry, data={**entry.data, KEY_TOKEN: owner_token})
    return owner


@pytest.mark.parametrize("admin", [True, False], ids=["admin", "token-owner"])
async def test_update_entity_allowed(
    hass: HomeAssistant,
    real_setup: RealSetup,
    hass_admin_user: MockUser,
    admin: bool,
) -> None:
    """update_entity accepts admins and the owner of the hub's token."""
    owner = await _hub_token_owner(hass, real_setup)
    user_id = hass_admin_user.id if admin else owner.id

    await hass.services.async_call(
        DOMAIN,
        "update_entity",
        UPDATE_DATA,
        blocking=True,
        context=Context(user_id=user_id),
    )


async def test_update_entity_refuses_other_users(
    hass: HomeAssistant, real_setup: RealSetup
) -> None:
    """update_entity refuses any other non-admin."""
    await _hub_token_owner(hass, real_setup)
    other, _token = await _non_admin(hass, "Guest")

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "update_entity",
            UPDATE_DATA,
            blocking=True,
            context=Context(user_id=other.id),
        )
