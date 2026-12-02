"""Config flow for Habitron integration."""

import asyncio
import contextlib
import json
import logging
import socket
from typing import Any, cast
from urllib.parse import urlparse

# pylint:disable=unused-import
from habitron_client import HabitronClient, HabitronError, test_connection
from habitron_client.sea import SeaClient, SeaError
import voluptuous as vol

from homeassistant import config_entries, exceptions
from homeassistant.components import network
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.helpers.service_info.ssdp import (
    ATTR_UPNP_SERIAL,
    ATTR_UPNP_UDN,
    SsdpServiceInfo,
)

from .const import (
    CONF_DEFAULT_HOST,
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_SEA,
    KEY_PAIRING,
    KEY_TOKEN,
    SEA_ID,
)
from .coordinator import HabitronConfigEntry
from .pairing import clean_mac, entry_secret, valid_secret
from .sea import SEA_NAME

_LOGGER = logging.getLogger(__name__)

DISCOVERY_PORT = 7777
DISCOVERY_TIMEOUT = 3.0
DISCOVERY_MESSAGE = b"habitron_discovery"


async def _own_ips(hass: HomeAssistant) -> set[str]:
    """Return every local address of this Home Assistant host.

    A multi-homed host -- LAN plus WLAN, a VPN, a container bridge -- has more
    than one, and a HbtnCoordinator running on this machine is reachable over any of
    them. Asking for a single source IP (the address that happens to route
    towards the internet) missed the others, so entering one of them was not
    recognised as "this machine" and the entry was stored under a bare address
    that breaks as soon as it changes.
    """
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
    """Return the HbtnCoordinator's colon-stripped MAC — its stable identity.

    The MAC identifies the hub independently of the address it is reached at, so
    the same hub seen at a local IP and at a VPN-routed address cannot be added
    twice. Returns ``None`` if the hub can't be reached or reports no MAC, in
    which case the caller falls back to a serial/host-based id. A paired hub
    needs the ``secret``: it refuses and reports unsigned commands.
    """
    try:
        info = await _async_hub_info(host, secret)
        mac = str(info["hardware"]["network"]["lan mac"])
    except (HabitronError, OSError, KeyError, TypeError) as err:
        _LOGGER.debug("could not read MAC from hub at %s: %s", host, err)
        return None
    # Same spelling as ``HbtnCoordinator.uid`` and the core integration, so the
    # entry id and the device identifiers cannot drift apart.
    cleaned = mac.replace(":", "").replace("-", "").lower()
    _LOGGER.debug("hub at %s reports MAC %s", host, cleaned)
    return cleaned or None


async def validate_input(
    hass: HomeAssistant, data: dict[str, Any], secret: bytes | None = None
) -> dict[str, Any]:
    """Validate the user input allows us to connect.

    With the pairing secret of an entry the probe signs its commands: a
    paired hub refuses unsigned ones.
    """

    # 1. Local IP Check
    own_ips = await _own_ips(hass)
    _LOGGER.debug("Smart Center own IPs: %s", own_ips)

    host_input = data[CONF_HOST]

    # Any of our own addresses means the hub runs on this machine: store the
    # sentinel rather than the address, which may change.
    if host_input in own_ips:
        host_input = CONF_DEFAULT_HOST
        data[CONF_HOST] = CONF_DEFAULT_HOST

    host_to_test = host_input
    if host_to_test == CONF_DEFAULT_HOST:
        # Resolve the sentinel to a concrete address for the probe.
        host_to_test = await network.async_get_source_ip(hass)

    if secret is not None:
        return await _async_validate_paired(host_to_test, secret)

    # 2. Connection Test
    try:
        # test_connection has been async since habitron_client 1.0.0.
        result, host_name = await test_connection(host_to_test)
    except socket.gaierror as exc:
        raise HostNotFound from exc
    except ConnectionRefusedError as exc:
        raise CannotConnect from exc
    except (OSError, TimeoutError, HabitronError) as exc:
        # Genuinely-expected connection failures. ``test_connection`` wraps DNS
        # and socket problems into ``HabitronError``; anything else (e.g. a
        # response-processing bug) propagates so the caller's ``unknown`` path
        # surfaces the real fault instead of hiding it as a network error.
        _LOGGER.error("Connection error: %s", exc)
        raise CannotConnect from exc

    if not result:
        raise CannotConnect

    # ``test_connection`` returns an empty name when the TCP probe succeeds but
    # the hub's metadata query gets no answer. Fall back to the probed address
    # (the resolved own IP for the ``local`` sentinel) so the entry never ends
    # up with a blank title.
    return {
        "title": host_name or host_to_test,
        "mac": await _async_hub_mac(host_to_test),
    }


async def _async_validate_paired(host: str, secret: bytes) -> dict[str, Any]:
    """Connection test of a paired entry: read the hub info signed."""
    try:
        info = await _async_hub_info(host, secret)
    except socket.gaierror as exc:
        raise HostNotFound from exc
    except (OSError, TimeoutError, HabitronError) as exc:
        _LOGGER.error("Connection error: %s", exc)
        raise CannotConnect from exc
    try:
        mac: str | None = clean_mac(str(info["hardware"]["network"]["lan mac"]))
    except KeyError, TypeError:
        mac = None
    return {"title": _hub_name(info) or host, "mac": mac or None}


class UDPDiscoveryProtocol(asyncio.DatagramProtocol):
    """Protocol to discover Habitron devices via UDP."""

    def __init__(self) -> None:
        """Initialize the protocol."""
        self.found_devices: list[dict[str, Any]] = []
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Set up transport for broadcast."""
        assert isinstance(transport, asyncio.DatagramTransport)
        self.transport = transport
        sock = transport.get_extra_info("socket")
        if sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

        # Send discovery packet
        if self.transport:
            self.transport.sendto(
                DISCOVERY_MESSAGE, ("255.255.255.255", DISCOVERY_PORT)
            )

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Handle incoming discovery response."""
        try:
            resp = json.loads(data.decode())
            if "host" in resp and "ip" in resp:
                if not any(d.get("ip") == resp["ip"] for d in self.found_devices):
                    self.found_devices.append(resp)
        except Exception:  # noqa: BLE001
            # Malformed discovery responses are routine — best to ignore the
            # individual packet and keep listening for the rest.
            pass

    def error_received(self, exc: Exception) -> None:
        """Handle errors."""
        _LOGGER.debug("UDP Discovery error: %s", exc)

    def connection_lost(self, exc: Exception | None) -> None:
        """Handle connection lost."""


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for habitron."""

    VERSION = 2

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._discovered_device: dict[str, Any] = {}
        self._sea: dict[str, Any] = {}
        self._hub_pairing: dict[str, Any] = {}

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
        """Take the pairing secret of the SmartHub app on this machine.

        A known hub just gets the secret and reloads, without any question;
        the app's hub is reached as before (``local``), discovery carries no
        address.
        """
        mac = clean_mac(str(config.get("mac", "")))
        secret = config.get("secret")
        if not valid_secret(secret):
            return self.async_abort(reason="invalid_discovery")
        update = {KEY_PAIRING: secret}
        if mac:  # a hub without LAN port reports none
            # The newest secret wins: a flow still waiting with an older one
            # (confirm form, reset meanwhile) is dropped, not this one.
            await self.async_set_unique_id(mac, raise_on_progress=False)
            self._async_abort_older_flows(mac)
            self._abort_if_unique_id_configured(updates=update)
        # An older entry may carry another unique id (serial, host). There is
        # one hub app per Home Assistant, so the local entry is this hub.
        local = [
            entry
            for entry in self._async_current_entries(include_ignore=False)
            if entry.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_SEA
            and entry.data.get(CONF_HOST) == CONF_DEFAULT_HOST
        ]
        if len(local) == 1:
            if mac:
                self.hass.config_entries.async_update_entry(local[0], unique_id=mac)
            # Discovery repeats on every start: reload only for a new secret.
            return self.async_update_reload_and_abort(
                local[0],
                data_updates=update,
                reason="already_configured",
                reload_even_if_entry_is_unchanged=False,
            )
        if not mac:
            return self.async_abort(reason="invalid_discovery")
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

    async def _async_canonical_host(self, host: str) -> str:
        """Return a comparable form of ``host``.

        The same hub can be entered in more than one way, and comparing the raw
        strings would miss that, adding a second entry -- and a second
        connection -- to a hub that is already configured. Canonicalised here:
        the ``local`` sentinel (a hub on Home Assistant's own machine, stored as
        the sentinel rather than as that IP) and host names, which resolve to
        the address a discovery reports.
        """
        # Collapse every local address onto the sentinel, rather than resolving
        # the sentinel to one address: an entry stored under one local address
        # still matches another, and the comparison survives an address change.
        own_ips = await _own_ips(self.hass)
        if host == CONF_DEFAULT_HOST or host in own_ips:
            return CONF_DEFAULT_HOST
        with contextlib.suppress(OSError):
            resolved = await self.hass.async_add_executor_job(
                socket.gethostbyname, host
            )
            # A name resolving to one of our own addresses is this machine too;
            # returning the bare IP would make it differ from a stored sentinel.
            if resolved in own_ips:
                return CONF_DEFAULT_HOST
            return resolved
        return host.casefold()

    async def _is_device_already_configured(
        self, host: str, ip: str | None = None
    ) -> bool:
        """Check if a device with this host or IP is already configured."""
        entries = self.hass.config_entries.async_entries(DOMAIN)
        # Nothing configured yet: skip the canonicalisation (and its name
        # lookups) entirely, there is nothing this could collide with.
        if not entries:
            return False
        candidates = {value for value in (host, ip) if value}
        canonical = {await self._async_canonical_host(value) for value in candidates}
        for entry in entries:
            entry_host = entry.data.get(CONF_HOST)
            if not entry_host or entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
                continue
            if entry_host in candidates:
                return True
            if await self._async_canonical_host(entry_host) in canonical:
                return True
        return False

    async def _discover_habitron(self) -> list[dict[str, Any]]:
        """Run a quick UDP scan to find devices."""
        loop = asyncio.get_running_loop()
        try:
            transport, protocol = await loop.create_datagram_endpoint(
                UDPDiscoveryProtocol,
                local_addr=("0.0.0.0", 0),
                family=socket.AF_INET,
            )
        except OSError as err:
            _LOGGER.error("Could not start UDP discovery: %s", err)
            return []

        try:
            await asyncio.sleep(DISCOVERY_TIMEOUT)
        finally:
            transport.close()

        # ``create_datagram_endpoint`` infers the concrete protocol type from the
        # factory, so ``protocol`` is a UDPDiscoveryProtocol here.
        return protocol.found_devices

    async def _async_local_secret(self, host: str) -> bytes | None:
        """Pairing secret for a probe of the hub app on this machine.

        An unsigned probe of a paired hub is refused and makes the hub ask
        for an integration update.
        """
        if host not in await _own_ips(self.hass):
            return None
        for entry in self._async_current_entries(include_ignore=False):
            if (
                entry.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_SEA
                and entry.data.get(CONF_HOST) == CONF_DEFAULT_HOST
            ):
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

        # Prefer stable identifiers from the UPnP description; fall back
        # to a UDP probe (which may return a serial), and only use the
        # host as last resort. A host-based id changes on DHCP-lease
        # renewals and would otherwise look like a new device.
        # The MAC is the hub's stable identity — the same across every address
        # it is reachable at (a local IP, a VPN-routed one, ...), so prefer it
        # to avoid adding the same hub twice. Fall back to the UPnP UDN/serial,
        # a UDP-probe serial, and finally the host.
        unique_id: str | None = await _async_hub_mac(
            host_str, await self._async_local_secret(host_str)
        )
        upnp = discovery_info.upnp or {}
        if unique_id is None:
            unique_id = upnp.get(ATTR_UPNP_UDN) or upnp.get(ATTR_UPNP_SERIAL)
        target_device: dict[str, Any] | None = None

        if unique_id is None:
            devices = await self._discover_habitron()
            target_device = next((d for d in devices if d.get("ip") == host_str), None)
            if target_device:
                unique_id = target_device.get("serial")

        self._discovered_device = target_device or {"host": host_str, "ip": host_str}

        if not unique_id:
            _LOGGER.warning(
                "Habitron at %s exposed no MAC/UDN/serial; using host as fallback id",
                host_str,
            )
            unique_id = f"habitron_{host_str}"

        _LOGGER.debug("SSDP discovery at %s -> unique_id %s", host_str, unique_id)
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host_str})

        # The unique_id did not match an existing entry. The same HbtnCoordinator
        # may already be configured under a host-based fallback id — the
        # manual step falls back to ``habitron_<host>`` when no serial is
        # available, while SSDP yields a stable UDN/serial. Match on the
        # host/IP so we adopt the stable id and abort instead of offering a
        # duplicate of the hub the user already added.
        candidate_hosts: set[str | None] = {
            host_str,
            self._discovered_device.get("ip"),
        }
        with contextlib.suppress(OSError):
            candidate_hosts.add(
                await self.hass.async_add_executor_job(socket.gethostbyname, host_str)
            )

        # A hub configured as the ``local`` sentinel runs on the same machine as
        # Home Assistant, so its LAN address is one of HA's own source IPs. Ask
        # HA directly — this needs neither the hub to be reachable nor the entry
        # to be loaded, so it deduplicates even when the hub is rebooting during
        # startup (when the MAC probe times out and SSDP falls back to the UDN).
        local_is_candidate = any(
            str(ip) in candidate_hosts
            for ip in await network.async_get_enabled_source_ips(self.hass)
        )
        # The configured host has to be canonicalised too: an entry added
        # manually as ``smarthub.local`` is the same hub as a discovery
        # reporting ``192.168.1.50``, and comparing the raw strings misses it.
        canonical_candidates = {
            await self._async_canonical_host(host) for host in candidate_hosts if host
        }
        for entry in self._async_current_entries(include_ignore=False):
            if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
                continue
            # Match the hub by any stable signal we have:
            #  * the hub MAC — a loaded entry exposes its HbtnCoordinator as
            #    ``runtime_data`` whose ``uid`` is the MAC without separators,
            #    exactly the SSDP unique_id when the MAC probe succeeded;
            #  * the configured host, its runtime IP, or — for a ``local`` entry
            #    — one of HA's own source IPs. This matches even while the entry
            #    is unloaded and the hub is unreachable for a MAC probe (a reboot
            #    during startup), which is exactly when ``unique_id`` falls back
            #    to the SSDP UDN and a plain id comparison would miss.
            coordinator = getattr(entry, "runtime_data", None)
            same_mac = (
                bool(unique_id) and getattr(coordinator, "uid", None) == unique_id
            )
            host_conf = entry.data.get(CONF_HOST)
            same_host = (
                host_conf in candidate_hosts
                or (host_conf == CONF_DEFAULT_HOST and local_is_candidate)
                or getattr(coordinator, "host", None) in candidate_hosts
                or (
                    host_conf is not None
                    and await self._async_canonical_host(host_conf)
                    in canonical_candidates
                )
            )
            if not (same_mac or same_host):
                continue
            # Adopt a more stable id only when we actually have one: a MAC
            # match, or an entry still on the host-based fallback id. Never
            # downgrade an existing MAC/UDN id to a transient fallback (the UDN
            # we get when only the host matched because the MAC probe timed out).
            existing = entry.unique_id
            if (
                same_mac or existing is None or str(existing).startswith("habitron_")
            ) and existing != unique_id:
                _LOGGER.debug(
                    "adopting stable id %s for existing entry at %s (%s match)",
                    unique_id,
                    entry.data.get(CONF_HOST),
                    "MAC" if same_mac else "host",
                )
                self.hass.config_entries.async_update_entry(entry, unique_id=unique_id)
            return self.async_abort(reason="already_configured")

        self.context["title_placeholders"] = {"name": host_str}
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Confirm discovery."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # Create entry with discovered data
            data = {
                CONF_HOST: self._discovered_device.get(
                    "host", self._discovered_device.get("ip")
                ),
                KEY_TOKEN: "",
            }
            try:
                info = await validate_input(self.hass, data)
                return self.async_create_entry(title=info["title"], data=data)
            except CannotConnect, HostNotFound:
                # A briefly-offline hub or an unresolved discovery host should be
                # retryable via the confirmation form, not aborted.
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                return self.async_abort(reason="unknown")

        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={
                "name": self._discovered_device.get("host", "Habitron Hub")
            },
            errors=errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        default_host = CONF_DEFAULT_HOST

        # Pre-fill with discovery if just opened
        if user_input is None:
            discovered = await self._discover_habitron()

            # Filter: Keep only devices that are NOT yet configured
            valid_devices = [
                d
                for d in discovered
                if not await self._is_device_already_configured(
                    d.get("host", ""), d.get("ip")
                )
            ]
            if valid_devices:
                device = valid_devices[0]
                default_host = device.get("host", device.get("ip", CONF_DEFAULT_HOST))

        if user_input is not None:
            host_input = user_input[CONF_HOST]
            try:
                info = await validate_input(self.hass, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except HostNotFound:
                errors["base"] = "host_not_found"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                # Prefer the hub's MAC (stable across addresses); fall back to a
                # UDP-probe serial, then the host string.
                unique_id: str | None = info.get("mac")
                if not unique_id:
                    devices = await self._discover_habitron()
                    target = next(
                        (
                            d
                            for d in devices
                            if d.get("ip") == host_input or d.get("host") == host_input
                        ),
                        None,
                    )
                    unique_id = (
                        target.get("serial") if target else None
                    ) or f"habitron_{host_input}"
                _LOGGER.debug(
                    "manual setup of %s -> unique_id %s", host_input, unique_id
                )
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=info["title"], data=user_input)

            default_host = user_input[CONF_HOST]

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=default_host): str,
                    vol.Optional(KEY_TOKEN, default=""): str,
                }
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Re-configure an existing Habitron entry.

        Lets the user change the HbtnCoordinator host (e.g. after a hardware
        swap or static-IP migration) without removing the entry — the
        ``unique_id`` and device-registry mappings stay intact, the
        platforms reload after the update.
        """
        errors: dict[str, str] = {}
        existing = self._get_reconfigure_entry()
        if existing.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
            return self.async_abort(reason="sea_not_supported")

        if user_input is not None:
            try:
                await validate_input(self.hass, user_input, entry_secret(existing))
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except HostNotFound:
                errors["base"] = "host_not_found"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected reconfigure error")
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(
                    existing, data_updates=user_input
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=existing.data.get(CONF_HOST)): str,
                    vol.Optional(
                        KEY_TOKEN, default=existing.data.get(KEY_TOKEN, "")
                    ): str,
                }
            ),
            errors=errors,
        )


class MyOptionsFlowHandler(config_entries.OptionsFlow):
    """Allow to change options of integration while running."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                await validate_input(
                    self.hass, user_input, entry_secret(self.config_entry)
                )

                # Update Config Entry Data (Host/IP); the pairing stays.
                # Note: Host change in OptionsFlow needs reload normally
                self.hass.config_entries.async_update_entry(
                    self.config_entry,
                    data={**self.config_entry.data, **user_input},
                )
                await self.hass.config_entries.async_reload(self.config_entry.entry_id)
                return self.async_create_entry(title="", data={})
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Options flow error")
                errors["base"] = "unknown"

        current_config = self.config_entry.data

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=current_config.get(CONF_HOST)): str,
                    vol.Optional(
                        KEY_TOKEN, default=current_config.get(KEY_TOKEN, "")
                    ): str,
                }
            ),
            errors=errors,
        )


class CannotConnect(exceptions.HomeAssistantError):
    """Error to indicate we cannot connect."""


class HostNotFound(exceptions.HomeAssistantError):
    """Error to indicate DNS name is not found."""


class AlreadyConfigured(exceptions.HomeAssistantError):
    """Error to indicate device is already configured."""
