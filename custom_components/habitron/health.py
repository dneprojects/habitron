"""Repair issues mirroring the operate-mode faults of Habitron modules.

Kept apart from the health entity, which may be disabled.
"""

from collections.abc import Callable

from habitron_client import Module, decode_module_faults

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN
from .coordinator import HabitronConfigEntry, HbtnCoordinator

_ISSUE_PREFIX = "module_fault_"


def _issue_id(module: Module) -> str:
    """Return the stable repairs issue id for a module's fault state."""
    return f"{_ISSUE_PREFIX}{module.uid}"


@callback
def async_remove_module_issues(
    hass: HomeAssistant, entry_id: str, keep: set[str] | None = None
) -> None:
    """Delete the fault issues of an entry, except those of the uids in ``keep``."""
    registry = ir.async_get(hass)
    stale = [
        issue.issue_id
        for issue in registry.issues.values()
        if issue.domain == DOMAIN
        and issue.issue_id.startswith(_ISSUE_PREFIX)
        and (issue.data or {}).get("entry_id") == entry_id
        and (issue.data or {}).get("module_uid") not in (keep or set())
    ]
    for issue_id in stale:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


def async_setup_module_health_issues(
    hass: HomeAssistant,
    entry: HabitronConfigEntry,
    coordinator: HbtnCoordinator,
) -> None:
    """Mirror each module's health member into a repairs issue."""
    async_remove_module_issues(
        hass, entry.entry_id, {module.uid for module in coordinator.router.modules}
    )
    for module in coordinator.router.modules:
        remove = _async_track_module_health(hass, entry.entry_id, module)
        entry.async_on_unload(remove)


def _async_track_module_health(
    hass: HomeAssistant, entry_id: str, module: Module
) -> Callable[[], None]:
    """Mirror one module's health into a repairs issue; return an unsubscriber."""

    @callback
    def _sync_issue() -> None:
        faults = decode_module_faults(module.health.value)
        if not faults:
            ir.async_delete_issue(hass, DOMAIN, _issue_id(module))
            return
        ir.async_create_issue(
            hass,
            DOMAIN,
            _issue_id(module),
            config_entry_id=entry_id,
            is_fixable=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key="module_fault",
            translation_placeholders={
                "module": module.name,
                "faults": "\n".join(
                    f"- {fault.code}: {fault.label}" for fault in faults
                ),
            },
            data={"entry_id": entry_id, "module_uid": module.uid},
        )

    module.health.add_listener(_sync_issue)
    # Reconcile once now, in case a fault arrived before setup completed.
    _sync_issue()
    return lambda: module.health.remove_listener(_sync_issue)
