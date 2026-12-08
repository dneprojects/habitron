"""Config flow for Habitron integration."""

import contextlib
import logging
import socket
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlparse

from habitron_client import (
    HabitronClient,
    HabitronConnectionError,
    HabitronError,
    async_build_hub,
    discover_smarthubs,
    get_host_ip,
    normalise_mac,
    test_connection,
)
from habitron_client.sea import SeaClient, SeaError
import probatio

from homeassistant import config_entries, exceptions
from homeassistant.components import network
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo

from .const import (
    CONF_DEFAULT_HOST,
    CONF_ENTRY_TYPE,
    CONF_PANEL_USER,
    CONF_UNBIND_PANELS,
    DOMAIN,
    ENTRY_TYPE_SEA,
    KEY_PAIRING,
    KEY_TOKEN,
    SEA_ID,
)
from .coordinator import HabitronConfigEntry, async_hub_macs
from .pairing import entry_secret, valid_secret
from .sea import SEA_NAME

if TYPE_CHECKING:
    from .ws_provider.binding import PanelBindings

_LOGGER = logging.getLogger(__name__)


async def _own_ips(hass: HomeAssistant) -> set[str]:
    """Return every local address of this (possibly multi-homed) host."""
    return {str(ip) for ip in await network.async_get_enabled_source_ips(hass)}


async def _async_hub_info(host: str, secret: bytes | None = None) -> dict[str, Any]:
    """Return what the hub reports about itself; raises on failure."""
    async with HabitronClient(host, secret=secret) as client:
        return cast("dict[str, Any]", await client.get_smhub_info())


def _hub_name(info: dict[str, Any]) -> str:
    """Host name the hub reports, empty if missing."""
    try:
        return str(info["hardware"]["network"]["host"])
    except KeyError, TypeError:
        return ""


async def _async_hub_mac(host: str, secret: bytes | None = None) -> str | None:
    """Return the hub's LAN MAC, or ``None`` when it reports none.

    A paired hub needs the ``secret``: it refuses and reports unsigned commands.
    """
    try:
        async with HabitronClient(host, secret=secret) as client:
            hub = await async_build_hub(client)
    except (HabitronError, OSError) as err:
        raise CannotConnect from err
    if not hub.uid:
        _LOGGER.debug(
            "Hub at %s reported %r, which is no usable MAC", host, hub.lan_mac
        )
        return None
    return hub.uid


async def _async_dial_host(hass: HomeAssistant, host: str) -> str:
    """Return an IP address the hub client can dial."""
    if host == CONF_DEFAULT_HOST:
        return await network.async_get_source_ip(hass)
    with contextlib.suppress(OSError):
        return await hass.async_add_executor_job(socket.gethostbyname, host)
    return host


async def validate_input(
    hass: HomeAssistant, data: dict[str, Any], secret: bytes | None = None
) -> dict[str, Any]:
    """Validate the user input allows us to connect.

    A paired hub refuses unsigned commands, hence the optional secret.
    """

    host_input = data[CONF_HOST]

    host_to_test = host_input
    # Any of our own addresses means a hub on this machine; probe the one entered.
    if host_input in await _own_ips(hass):
        data[CONF_HOST] = CONF_DEFAULT_HOST
    elif host_input == CONF_DEFAULT_HOST:
        host_to_test = await network.async_get_source_ip(hass)

    # Resolve first: the probes report a DNS failure like any other error.
    try:
        await get_host_ip(host_to_test)
    except HabitronConnectionError as exc:
        raise HostNotFound from exc

    if secret is not None:
        return await _async_validate_paired(host_to_test, secret)

    try:
        result, host_name = await test_connection(host_to_test)
    except (OSError, TimeoutError, HabitronError) as exc:
        # Anything else is a bug and surfaces through the caller's ``unknown``.
        raise CannotConnect from exc

    if not result:
        raise CannotConnect

    # The name is empty when the metadata query got no answer.
    return {"title": host_name or host_to_test}


async def _async_validate_paired(host: str, secret: bytes) -> dict[str, Any]:
    """Connection test of a paired entry: read the hub info signed."""
    try:
        info = await _async_hub_info(host, secret)
    except (OSError, TimeoutError, HabitronError) as exc:
        raise CannotConnect from exc
    return {"title": _hub_name(info) or host}


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for habitron."""

    VERSION = 2
    MINOR_VERSION = 3

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._discovered_device: dict[str, Any] = {}
        self._sea: dict[str, Any] = {}
        self._hub_pairing: dict[str, Any] = {}
        self._udp_devices: list[dict[str, str]] | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: HabitronConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Create the options flow."""
        return MyOptionsFlowHandler()

    @classmethod
    @callback
    def async_supports_options_flow(
        cls, config_entry: config_entries.ConfigEntry
    ) -> bool:
        """Offer options for SmartHub entries only."""
        return config_entry.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_SEA

    async def async_step_hassio(
        self, discovery_info: HassioServiceInfo
    ) -> config_entries.ConfigFlowResult:
        """Handle the discovery of the Smart Energy Agent or SmartHub app."""
        if "smarthub" in discovery_info.config:
            return await self._async_hub_pairing(discovery_info.config["smarthub"])
        config = discovery_info.config.get("sea", discovery_info.config)
        self._sea = {
            CONF_ENTRY_TYPE: ENTRY_TYPE_SEA,
            CONF_HOST: config[CONF_HOST],
            CONF_PORT: int(config[CONF_PORT]),
            CONF_TOKEN: config[CONF_TOKEN],
        }
        await self.async_set_unique_id(SEA_ID)
        self._abort_if_unique_id_configured(updates=self._sea)
        return await self.async_step_hassio_confirm()

    async def _async_hub_pairing(
        self, config: dict[str, Any]
    ) -> config_entries.ConfigFlowResult:
        """Take the pairing secret of the SmartHub app on this machine."""
        mac = normalise_mac(str(config.get("mac", "")))
        secret = config.get("secret")
        if not mac or not valid_secret(secret):
            return self.async_abort(reason="invalid_discovery")
        # The newest secret wins: a flow still waiting with an older one
        # (confirm form, reset meanwhile) is dropped, not this one.
        await self.async_set_unique_id(mac, raise_on_progress=False)
        self._async_abort_older_flows(mac)
        if (entry := self._async_entry_by_hub_identity(mac)) is not None:
            # Discovery repeats on every start; the update listener reloads
            # only for a new secret.
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, KEY_PAIRING: secret}
            )
            self._async_schedule_reload_if_retrying(entry)
            return self.async_abort(reason="already_configured")
        self._hub_pairing = {
            CONF_HOST: CONF_DEFAULT_HOST,
            KEY_TOKEN: "",
            KEY_PAIRING: secret,
        }
        return await self.async_step_hub_pairing_confirm()

    @callback
    def _async_abort_older_flows(self, unique_id: str) -> None:
        """Abort the other flows of the same hub."""
        for flow in self._async_in_progress(include_uninitialized=True):
            if (
                flow["flow_id"] != self.flow_id
                and flow["context"].get("unique_id") == unique_id
            ):
                self.hass.config_entries.flow.async_abort(flow["flow_id"])

    async def async_step_hub_pairing_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Confirm adding the SmartHub app found on this machine."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                info = await _async_hub_info(
                    await network.async_get_source_ip(self.hass),
                    bytes.fromhex(self._hub_pairing[KEY_PAIRING]),
                )
            except HabitronError, OSError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=_hub_name(info) or "SmartHub", data=self._hub_pairing
                )
        return self.async_show_form(step_id="hub_pairing_confirm", errors=errors)

    async def async_step_hassio_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Confirm the Smart Energy Agent add-on."""
        errors: dict[str, str] = {}
        if user_input is not None:
            client = SeaClient(
                async_get_clientsession(self.hass),
                self._sea[CONF_HOST],
                self._sea[CONF_PORT],
                self._sea[CONF_TOKEN],
            )
            try:
                await client.get_info()
            except SeaError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(title=SEA_NAME, data=self._sea)
        return self.async_show_form(step_id="hassio_confirm", errors=errors)

    async def _cached_discover(self) -> list[dict[str, str]]:
        """Run the network discovery once per flow."""
        if self._udp_devices is None:
            try:
                self._udp_devices = await discover_smarthubs()
            except (HabitronError, OSError) as err:
                _LOGGER.debug("SmartHub discovery failed: %s", err)
                self._udp_devices = []
        return self._udp_devices

    async def _async_canonical_host(self, host: str) -> str:
        """Return a comparable form of ``host``.

        Every local address collapses onto the ``local`` sentinel, and a host
        name onto the address it resolves to.
        """
        own_ips = await _own_ips(self.hass)
        if host == CONF_DEFAULT_HOST or host in own_ips:
            return CONF_DEFAULT_HOST
        with contextlib.suppress(OSError):
            resolved = await self.hass.async_add_executor_job(
                socket.gethostbyname, host
            )
            if resolved in own_ips:
                return CONF_DEFAULT_HOST
            return resolved
        return host.casefold()

    async def _async_stored_host(self, host: str) -> str:
        """Return ``host`` in the form an entry stores it."""
        return CONF_DEFAULT_HOST if host in await _own_ips(self.hass) else host

    async def _async_probe_host(self, host: str) -> str:
        """Return an IP address the hub client can dial."""
        return await _async_dial_host(self.hass, host)

    async def _async_hub_identity(
        self, host: str, secret: bytes | None = None
    ) -> str | None:
        """Return the hub's MAC as its unique id, or ``None``."""
        probe = await self._async_probe_host(host)
        if secret is None:
            secret = await self._async_local_secret(probe)
        return await _async_hub_mac(probe, secret)

    def _hub_entries(
        self, include_ignore: bool | None = None
    ) -> list[config_entries.ConfigEntry]:
        """Return the SmartHub entries, without the SEA entry."""
        return [
            entry
            for entry in self._async_current_entries(include_ignore)
            if entry.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_SEA
        ]

    async def _async_matching_entry(
        self,
        entries: list[config_entries.ConfigEntry],
        *hosts: str | None,
    ) -> config_entries.ConfigEntry | None:
        """Return the entry already configured for one of ``hosts``, if any."""
        candidates = {host for host in hosts if host}
        if not entries or not candidates:
            return None
        canonical = {await self._async_canonical_host(host) for host in candidates}
        for entry in entries:
            entry_host = entry.data.get(CONF_HOST)
            if not entry_host:
                continue
            if entry_host in candidates:
                return entry
            if await self._async_canonical_host(entry_host) in canonical:
                return entry
        return None

    async def _is_device_already_configured(
        self, host: str, ip: str | None = None
    ) -> bool:
        """Check if a device with this host or IP is already configured."""
        return (
            await self._async_matching_entry(self._hub_entries(), host, ip) is not None
        )

    def _async_schedule_reload_if_retrying(
        self, entry: config_entries.ConfigEntry
    ) -> None:
        """Reload an entry in setup retry, which has no update listener yet."""
        if entry.state is config_entries.ConfigEntryState.SETUP_RETRY:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)

    def _async_entry_by_hub_identity(
        self, unique_id: str
    ) -> config_entries.ConfigEntry | None:
        """Return the entry bound to the hub with this MAC, preferring a live one."""
        bound = [
            entry
            for entry in self._hub_entries()
            if unique_id in async_hub_macs(self.hass, entry)
        ]
        return next(
            (entry for entry in bound if entry.source != config_entries.SOURCE_IGNORE),
            next(iter(bound), None),
        )

    async def _async_abort_if_host_configured(
        self, host: str, *, unique_id: str
    ) -> config_entries.ConfigFlowResult | None:
        """Abort when the hub is configured under an entry not keyed by its MAC."""
        # Await first, so the bindings checked below cannot change before the abort.
        stored_host = await self._async_stored_host(host)
        by_address = await self._async_matching_entry(
            [
                candidate
                for candidate in self._hub_entries()
                if not async_hub_macs(self.hass, candidate)
            ],
            host,
        )

        # An entry bound to another MAC is another hub, even at the same address.
        entry = self._async_entry_by_hub_identity(unique_id)
        if (
            entry is None
            and by_address is not None
            and by_address in self._async_current_entries()
            and not async_hub_macs(self.hass, by_address)
        ):
            entry = by_address
        if entry is None:
            return None
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_HOST: stored_host}
        )
        self._async_schedule_reload_if_retrying(entry)
        return self.async_abort(reason="already_configured")

    async def _async_local_secret(self, host: str) -> bytes | None:
        """Pairing secret for a probe of the hub app on this machine."""
        if host != CONF_DEFAULT_HOST and host not in await _own_ips(self.hass):
            return None
        for entry in self._hub_entries(include_ignore=False):
            if entry.data.get(CONF_HOST) == CONF_DEFAULT_HOST:
                return entry_secret(entry)
        return None

    async def async_step_ssdp(
        self, discovery_info: SsdpServiceInfo
    ) -> config_entries.ConfigFlowResult:
        """Handle SSDP discovery."""
        host = (
            urlparse(discovery_info.ssdp_location).hostname
            if discovery_info.ssdp_location
            else None
        )
        if not host:
            return self.async_abort(reason="no_host_in_ssdp")
        host_str = str(host)

        self._discovered_device = {"ip": host_str}

        try:
            unique_id = await self._async_hub_identity(host_str)
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")
        if unique_id is None:
            return self.async_abort(reason="no_mac_address")

        await self.async_set_unique_id(unique_id)
        # Before the unique id check, so a live entry wins over an ignored one.
        if (
            result := await self._async_abort_if_host_configured(
                host_str, unique_id=unique_id
            )
        ) is not None:
            return result
        # The update listener reloads; a discovery reloads an entry in retry.
        self._abort_if_unique_id_configured(
            updates={CONF_HOST: await self._async_stored_host(host_str)},
            reload_on_update=False,
        )

        self.context["title_placeholders"] = {"name": host_str}
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Confirm discovery."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = self._discovered_device["ip"]
            data = {CONF_HOST: host, KEY_TOKEN: ""}
            try:
                info = await validate_input(self.hass, data)
                # Probe again: the address may now belong to another hub.
                unique_id = await self._async_hub_identity(host)
            except CannotConnect, HostNotFound:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                return self.async_abort(reason="unknown")
            else:
                if unique_id is None:
                    return self.async_abort(reason="no_mac_address")
                await self.async_set_unique_id(unique_id)
                stored_host = await self._async_stored_host(host)
                if (
                    result := await self._async_abort_if_host_configured(
                        host, unique_id=unique_id
                    )
                ) is not None:
                    return result
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: stored_host}, reload_on_update=False
                )
                return self.async_create_entry(title=info["title"], data=data)

        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={
                "name": self._discovered_device.get("ip", "Habitron Hub")
            },
            errors=errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        default_host = CONF_DEFAULT_HOST

        if user_input is None:
            discovered = await self._cached_discover()

            valid_devices = [
                d
                for d in discovered
                if not await self._is_device_already_configured(d.get("ip", ""))
            ]
            if valid_devices:
                default_host = valid_devices[0].get("ip", CONF_DEFAULT_HOST)

        if user_input is not None:
            host_input = user_input[CONF_HOST]

            try:
                info = await validate_input(self.hass, user_input)
                unique_id = await self._async_hub_identity(host_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except HostNotFound:
                errors["base"] = "host_not_found"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                if unique_id is None:
                    errors["base"] = "no_mac_address"
                else:
                    await self.async_set_unique_id(unique_id)
                    stored_host = await self._async_stored_host(host_input)
                    # Core skips the retry backoff for discovery sources only.
                    if (
                        known
                        := self.hass.config_entries.async_entry_for_domain_unique_id(
                            DOMAIN, unique_id
                        )
                    ) is not None and (
                        known.state is config_entries.ConfigEntryState.SETUP_RETRY
                    ):
                        self.hass.config_entries.async_update_entry(
                            known, data={**known.data, CONF_HOST: stored_host}
                        )
                        self._async_schedule_reload_if_retrying(known)
                    self._abort_if_unique_id_configured(
                        updates={CONF_HOST: stored_host},
                        reload_on_update=False,
                    )
                    if (
                        result := await self._async_abort_if_host_configured(
                            host_input, unique_id=unique_id
                        )
                    ) is not None:
                        return result
                    return self.async_create_entry(title=info["title"], data=user_input)

            default_host = user_input[CONF_HOST]

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_HOST, default=default_host): str,
                    probatio.Optional(KEY_TOKEN, default=""): str,
                }
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Change the host of an existing entry, keeping its hub."""
        errors: dict[str, str] = {}
        existing = self._get_reconfigure_entry()
        if existing.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
            return self.async_abort(reason="sea_not_supported")

        if user_input is not None:
            secret = entry_secret(existing)
            try:
                await validate_input(self.hass, user_input, secret)
                unique_id = await self._async_hub_identity(
                    user_input[CONF_HOST], secret
                )
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except HostNotFound:
                errors["base"] = "host_not_found"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected reconfigure error")
                errors["base"] = "unknown"
            else:
                if unique_id is None:
                    errors["base"] = "no_mac_address"
                elif not _is_same_hub(self.hass, existing, unique_id):
                    return self.async_abort(reason="unique_id_mismatch")
                else:
                    result = self.async_update_and_abort(
                        existing, data_updates=user_input
                    )
                    # A loaded entry reloads by its update listener; one in retry has none.
                    if not existing.update_listeners:
                        self.hass.config_entries.async_schedule_reload(
                            existing.entry_id
                        )
                    return result

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_HOST, default=existing.data.get(CONF_HOST)
                    ): str,
                    probatio.Optional(
                        KEY_TOKEN, default=existing.data.get(KEY_TOKEN, "")
                    ): str,
                }
            ),
            errors=errors,
        )


def _is_same_hub(
    hass: HomeAssistant, entry: config_entries.ConfigEntry, unique_id: str
) -> bool:
    """Return if ``unique_id`` is the hub of ``entry``; an unbound entry takes any."""
    bound = async_hub_macs(hass, entry)
    return not bound or unique_id in bound


class MyOptionsFlowHandler(config_entries.OptionsFlow):
    """Allow to change options of integration while running."""

    def _bindings(self) -> PanelBindings | None:
        """Return the panel bindings of the loaded hub, if any."""
        entry = cast(HabitronConfigEntry, self.config_entry)
        if entry.state is not config_entries.ConfigEntryState.LOADED:
            return None
        provider = entry.runtime_data.ws_provider
        return provider.bindings if provider else None

    async def _bound_panel_options(self) -> list[SelectOptionDict]:
        """Return the bound panels as 'panel: user' choices."""
        entry = cast(HabitronConfigEntry, self.config_entry)
        if not (bindings := self._bindings()) or not (
            provider := entry.runtime_data.ws_provider
        ):
            return []
        choices = []
        for stream_name, user_id in bindings.users.items():
            module = provider.module_by_stream(stream_name)
            user = await self.hass.auth.async_get_user(user_id)
            name = (user.name or user.id) if user else user_id
            label = f"{module.name if module else stream_name}: '{name}'"
            choices.append(SelectOptionDict(value=stream_name, label=label))
        return choices

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}

        if user_input is not None:
            secret = entry_secret(self.config_entry)
            try:
                await validate_input(self.hass, user_input, secret)
                unique_id = await _async_hub_mac(
                    await _async_dial_host(self.hass, user_input[CONF_HOST]), secret
                )
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except HostNotFound:
                errors["base"] = "host_not_found"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Options flow error")
                errors["base"] = "unknown"
            else:
                if unique_id is None:
                    errors["base"] = "no_mac_address"
                elif not _is_same_hub(self.hass, self.config_entry, unique_id):
                    return self.async_abort(reason="unique_id_mismatch")
                else:
                    # Host and token live in the entry data; the pairing stays.
                    # One update, so the update listener reloads only once.
                    options = {
                        k: v
                        for k, v in self.config_entry.options.items()
                        if k != CONF_PANEL_USER
                    }
                    if panel_user := user_input.pop(CONF_PANEL_USER, None):
                        options[CONF_PANEL_USER] = panel_user
                    unbind = user_input.pop(CONF_UNBIND_PANELS, [])
                    if unbind and (bindings := self._bindings()):
                        await bindings.async_unbind(unbind)
                    self.hass.config_entries.async_update_entry(
                        self.config_entry,
                        data={**self.config_entry.data, **user_input},
                        options=options,
                    )
                    return self.async_create_entry(data=options)

        current_config = self.config_entry.data
        unbind_field: dict[Any, Any] = {}
        if bound_panels := await self._bound_panel_options():
            unbind_field[probatio.Optional(CONF_UNBIND_PANELS)] = SelectSelector(
                SelectSelectorConfig(
                    options=bound_panels,
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                )
            )

        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_HOST, default=current_config.get(CONF_HOST)
                    ): str,
                    probatio.Optional(
                        KEY_TOKEN, default=current_config.get(KEY_TOKEN, "")
                    ): str,
                    probatio.Optional(
                        CONF_PANEL_USER,
                        description={
                            "suggested_value": self.config_entry.options.get(
                                CONF_PANEL_USER
                            )
                        },
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=user.id, label=user.name or "")
                                for user in await self.hass.auth.async_get_users()
                                if not user.system_generated and user.is_active
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    **unbind_field,
                }
            ),
            errors=errors,
        )


class CannotConnect(exceptions.HomeAssistantError):
    """Error to indicate we cannot connect."""


class HostNotFound(exceptions.HomeAssistantError):
    """Error to indicate DNS name is not found."""
