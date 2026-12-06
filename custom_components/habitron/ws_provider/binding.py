"""Bind each SC Touch panel to the Home Assistant user it logs in as."""

from typing import Any

from homeassistant.auth.models import User
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store

from ..const import CONF_PANEL_USER, DOMAIN

STORAGE_VERSION = 1
PANEL_ISSUE_PREFIX = "panel_user_changed_"


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, str]]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.panel_users.{entry_id}")


def _entry_issue_ids(hass: HomeAssistant, entry_id: str) -> list[str]:
    """Return the panel user issues raised for an entry."""
    return [
        issue.issue_id
        for (domain, _), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN
        and issue.issue_id.startswith(PANEL_ISSUE_PREFIX)
        and (issue.data or {}).get("entry_id") == entry_id
    ]


class PanelBindings:
    """Panel stream name to the id of the user allowed to serve it."""

    def __init__(self, hass: HomeAssistant, entry_id: str | None) -> None:
        """Initialize; without an entry the bindings live in memory only."""
        self.hass = hass
        self.entry_id = entry_id
        self._store = _store(hass, entry_id) if entry_id else None
        self.users: dict[str, str] = {}
        # (stream, user id) an admin declined; not reported again until restart.
        self.declined: set[tuple[str, str]] = set()

    async def async_load(self, streams: set[str]) -> None:
        """Load the bindings, dropping panels no longer on the bus."""
        if self._store is None or self.entry_id is None:
            return
        stored = await self._store.async_load() or {}
        self.users = {s: u for s, u in stored.items() if s in streams}
        if self.users != stored:
            await self._store.async_save(self.users)
        for issue_id in _entry_issue_ids(self.hass, self.entry_id):
            if issue_id.removeprefix(PANEL_ISSUE_PREFIX) not in streams:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    def panel_user(self) -> str | None:
        """Return the user configured for all panels of the hub, if any."""
        if self.entry_id is None or not (
            entry := self.hass.config_entries.async_get_entry(self.entry_id)
        ):
            return None
        return entry.options.get(CONF_PANEL_USER) or None

    def allows(self, stream_name: str, user: User) -> bool:
        """Return whether the user may serve the panel."""
        if user.is_admin:
            return True
        panel_user = self.panel_user()
        if user.id == panel_user:
            return True
        if (bound := self.users.get(stream_name)) is not None:
            return user.id == bound
        # An unbound panel binds its first user only without a panel user.
        return panel_user is None

    async def async_bind(self, stream_name: str, user_id: str) -> None:
        """Bind the panel to the user; the configured panel user needs none."""
        # An allowed user serves the panel again: a refusal notice is stale.
        ir.async_delete_issue(self.hass, DOMAIN, f"{PANEL_ISSUE_PREFIX}{stream_name}")
        if user_id == self.panel_user() or self.users.get(stream_name) == user_id:
            return
        self.users[stream_name] = user_id
        if self._store is not None:
            await self._store.async_save(self.users)

    async def async_unbind(self, streams: list[str]) -> None:
        """Drop the panels' bindings; their next user is bound or asked."""
        for stream_name in streams:
            self.users.pop(stream_name, None)
        if self._store is not None:
            await self._store.async_save(self.users)

    async def async_report_refused(
        self, stream_name: str, panel: str, user: User
    ) -> dict[str, str]:
        """Raise the repair issue for a refused user; return its placeholders."""
        if (stream_name, user.id) in self.declined:
            return {}
        # A refusal means the panel has a bound user or a panel user.
        bound_id = self.users.get(stream_name) or self.panel_user() or ""
        bound = await self.hass.auth.async_get_user(bound_id)
        bound_name = (bound.name or bound.id) if bound else bound_id
        # Quoted here: an apostrophe before a placeholder escapes it in the frontend.
        placeholders = {
            "panel": f"'{panel}'",
            "user": f"'{user.name or user.id}'",
            "bound": f"'{bound_name}'",
        }
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{PANEL_ISSUE_PREFIX}{stream_name}",
            data={
                "entry_id": self.entry_id or "",
                "stream_name": stream_name,
                "user_id": user.id,
            },
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="panel_user_changed",
            translation_placeholders=placeholders,
        )
        return placeholders


async def async_remove_bindings(hass: HomeAssistant, entry_id: str) -> None:
    """Forget the bindings and issues of a removed entry."""
    for issue_id in _entry_issue_ids(hass, entry_id):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    await _store(hass, entry_id).async_remove()


class PanelUserRepairFlow(RepairsFlow):
    """Let an admin allow the user a panel newly logs in as."""

    def __init__(self, issue_id: str, data: dict[str, Any] | None) -> None:
        """Initialize the flow."""
        self._issue_id = issue_id
        self._data = data or {}

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Start with the confirmation."""
        return await self.async_step_confirm()

    def _bindings(self) -> PanelBindings | None:
        """Return the bindings of the panel's hub, if it is loaded."""
        # Deferred: provider imports this module.
        from .provider import loaded_providers  # noqa: PLC0415

        return next(
            (
                p.bindings
                for p in loaded_providers(self.hass)
                if p.bindings.entry_id == self._data.get("entry_id")
            ),
            None,
        )

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Offer to allow or decline the refused user."""
        if self._bindings() is None:
            return self.async_abort(reason="hub_not_loaded")
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self._issue_id)
        return self.async_show_menu(
            step_id="confirm",
            menu_options=["allow", "decline"],
            description_placeholders=issue.translation_placeholders if issue else None,
        )

    async def async_step_allow(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Rebind the panel to the refused user."""
        if (bindings := self._bindings()) is None:
            return self.async_abort(reason="hub_not_loaded")
        await bindings.async_bind(self._data["stream_name"], self._data["user_id"])
        return self.async_create_entry(data={})

    async def async_step_decline(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Keep the panel refused for this user and stop reporting it."""
        if (bindings := self._bindings()) is None:
            return self.async_abort(reason="hub_not_loaded")
        bindings.declined.add((self._data["stream_name"], self._data["user_id"]))
        ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
        return self.async_create_entry(data={})
