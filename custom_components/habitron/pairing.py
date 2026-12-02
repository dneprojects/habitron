"""Pairing with the SmartHub app on this machine.

The hub hands its secret over by Supervisor discovery; the client signs
every command with it. A hub refuses unsigned commands once one client
paired, and signed ones with a wrong secret always.
"""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN, KEY_PAIRING

_LOGGER = logging.getLogger(__name__)

SECRET_LEN = 32
ISSUE_REFUSED = "pairing_refused"
ISSUE_HUB_UPDATE = "hub_update_for_pairing"


def clean_mac(mac: str) -> str:
    """MAC in the spelling of the entry's unique id."""
    return mac.replace(":", "").replace("-", "").lower()


def valid_secret(secret: object) -> bool:
    """Whether a discovered secret is usable."""
    if not isinstance(secret, str):
        return False
    try:
        return len(bytes.fromhex(secret)) == SECRET_LEN
    except ValueError:
        return False


def entry_secret(entry: ConfigEntry) -> bytes | None:
    """The pairing secret of an entry, None before pairing."""
    secret = entry.data.get(KEY_PAIRING)
    if not secret:
        return None
    if not valid_secret(secret):
        _LOGGER.warning("Stored pairing secret is invalid, ignored")
        return None
    return bytes.fromhex(secret)


@callback
def async_report_refused(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Tell the user the hub refused this entry's commands."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"{ISSUE_REFUSED}_{entry.entry_id}",
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_REFUSED,
        translation_placeholders={"name": entry.title},
    )


@callback
def async_clear_refused(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The hub accepts the commands again."""
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_REFUSED}_{entry.entry_id}")


@callback
def async_remove_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the pairing issues of a deleted entry."""
    for issue in (ISSUE_REFUSED, ISSUE_HUB_UPDATE):
        ir.async_delete_issue(hass, DOMAIN, f"{issue}_{entry.entry_id}")


@callback
def async_check_hub_pairing(
    hass: HomeAssistant,
    entry: ConfigEntry,
    is_addon: bool,
    hub_pairs: bool,
    version: str,
) -> None:
    """Ask for a hub update when the app on this machine cannot pair.

    A hub that pairs says so in its info (``software: pairing``).
    """
    issue_id = f"{ISSUE_HUB_UPDATE}_{entry.entry_id}"
    if is_addon and not hub_pairs and entry_secret(entry) is None:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_HUB_UPDATE,
            translation_placeholders={"name": entry.title, "version": version},
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
