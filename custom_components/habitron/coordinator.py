"""Habitron integration using DataUpdateCoordinator."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from ipaddress import IPv4Address
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote

from habitron_client import (
    Diagnostic,
    HabitronAuthError,
    HabitronClient,
    HabitronConnectionError,
    HabitronError,
    HabitronTimeoutError,
    Module,
    Router,
    Sensor,
    SmartController,
    SmartHub,
    apply_event,
    async_build_hub,
    async_build_system,
    async_refresh_hub,
    async_refresh_system,
    decode_module_faults,
    get_host_ip,
    normalise_mac,
)

from homeassistant.components import network
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.loader import async_get_integration
from homeassistant.util import slugify

from .const import (
    CONF_DEFAULT_HOST,
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_SEA,
    KEY_TOKEN,
    SCAN_INTERVAL,
)
from .pairing import (
    async_check_hub_pairing,
    async_clear_refused,
    async_report_refused,
    entry_secret,
)

if TYPE_CHECKING:
    from .ws_provider import HabitronWebRTCProvider

# Firmware is quasi-static and slow to read: one module per tick, separately.
FW_POLL_INTERVAL = timedelta(seconds=60)

type HabitronConfigEntry = ConfigEntry["HbtnCoordinator"]
"""Config entry whose ``runtime_data`` is the HbtnCoordinator."""

_LOGGER = logging.getLogger(__name__)

MANUFACTURER = "Habitron GmbH"

# Product names shown as device model, by type code; other types keep ``mod_type``.
MODULE_MODELS: dict[bytes, str] = {
    b"\x01\x01": "Smart Controller XL-1",
    b"\x01\x02": "Smart Controller XL-2",
    b"\x01\x03": "Smart Controller XL-2 (IO II)",
    b"\x01\x04": "Smart Controller Touch",
    b"\x32\x01": "Smart Controller Compact",
    b"\x0a\x01": "Smart Out R",
    b"\x0a\x32": "Smart Out R-1",
    b"\x0a\x33": "Smart Out R-2",
    b"\x0a\x02": "Smart Out T",
    b"\x0a\x1e": "Smart IO Mini",
    b"\x0b\x1e": "Smart In 24",
    b"\x0b\x1f": "Smart In 24-1",
    b"\x0b\x01": "Smart In 230",
    b"\x0a\x14": "Smart Dim",
    b"\x0a\x15": "Smart Dim-1",
    b"\x0a\x16": "Smart Dim-2",
    b"\x14\x01": "Smart Nature",
    b"\x32\x28": "Smart Sensor",
    b"\x50\x64": "Smart Detect 180",
    b"\x50\x66": "Smart Detect 180-2",
    b"\x50\x65": "Smart Detect 360",
    b"\x1e\x01": "Smart Com E",
    b"\x1e\x03": "Smart Com G",
    b"\x1e\x04": "Smart Com M",
}

# Bus port of the SmartHub, and the port its standalone web UI answers on.
_BUS_PORT = 7777
_WEB_PORT = 7780


class LoggingLevels(Enum):
    """Definition of logging levels for selector."""

    notset = 0
    debug = 1
    info = 2
    warning = 3
    error = 4
    critical = 5


@callback
def async_hub_macs(hass: HomeAssistant, entry: ConfigEntry) -> set[str]:
    """Return the hub MACs of ``entry``: its unique id and its devices' MACs."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_SEA:
        return set()
    macs = {mac} if (mac := normalise_mac(entry.unique_id or "")) else set()
    for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id):
        macs.update(
            mac
            for kind, value in device.connections
            if kind == dr.CONNECTION_NETWORK_MAC
            and (mac := normalise_mac(value)) is not None
        )
    return macs


def _is_ipv4(value: str) -> bool:
    """Whether ``value`` is already a literal IPv4 address."""
    try:
        IPv4Address(value)
    except ValueError:
        return False
    return True


def _area_name(router: Router, area_no: int) -> str | None:
    """Return the bus area name for ``area_no``, if the bus defines it."""
    for area in router.areas:
        if area.nmbr == area_no:
            return area.name
    return None


@dataclass(frozen=True, slots=True)
class HbtnData:
    """The coordinator's change-detection key.

    Fan-out happens only when this changes, so it must hold everything no
    member notification carries.
    """

    crc: int
    host_readings_ok: bool
    sys_ok: bool


class HbtnCoordinator(DataUpdateCoordinator[HbtnData]):
    """Habitron coordinator owning the connection, the hub and the bus model."""

    def __init__(self, hass: HomeAssistant, entry: HabitronConfigEntry) -> None:
        """Initialize Habitron update coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name="Habitron updates",
            config_entry=entry,
            update_interval=SCAN_INTERVAL,
            always_update=False,
        )
        self.entry = entry

        # Empty until ``async_setup`` builds them, so nothing guards for None.
        self.hub = SmartHub()
        self.router = Router()

        # Host names and ``local`` are resolved in ``async_setup``, off the loop.
        self._host_conf: str = entry.data[CONF_HOST]
        self._host: str = self._host_conf if _is_ipv4(self._host_conf) else ""
        self._client: HabitronClient | None = None
        self._network_ip: str = ""

        # Address HA reached the hub at; the hub may report itself as 0.0.0.0.
        self.host: str = self._host
        # Self-reported address, only used to recognise its pushed events.
        self.reported_ip: str = ""
        self.is_addon: bool = True  # settled by the hub's own info
        # The hub refused the commands: wrong or missing pairing secret.
        self.auth_refused: bool = False
        # The hub signs in with a pairing secret (from its info).
        self.hub_pairs: bool = False

        self.base_url: str = ""
        self.ws_provider: HabitronWebRTCProvider | None = None

        # Bus status CRC; firmware reads keep their own per-target CRCs.
        self.crc: int = 0

        # Whether the last host poll answered; host poll errors are swallowed.
        self.host_readings_ok: bool = True
        # Read once per router fault: the read switches the router out of operate.
        self._router_errors: str | None = None
        self._stream_crc: dict[str, int] = {}

        self._hbtn_version = "0.0.0"

    @property
    def client(self) -> HabitronClient:
        """The bus client; set up by ``async_setup``."""
        if self._client is None:
            raise RuntimeError("HabitronClient is not connected; setup has not run")
        return self._client

    @property
    def uid(self) -> str:
        """The identity every device and entity of this entry is keyed by."""
        return self.hub.uid

    def owns_event_from(self, hub_id: str) -> bool:
        """Whether a pushed event stamped ``hub_id`` belongs to this hub.

        The hub chooses the stamp, so every address naming this hub is accepted.
        """
        return hub_id in (self.host, self.reported_ip, self._host_conf)

    @property
    def addon_slug(self) -> str:
        """Ingress slug of the hub's add-on, empty when it is not one."""
        return self.hub.slug

    async def async_refresh_addon_slug(self) -> str:
        """Read the add-on slug again; the hub may only know it after setup."""
        try:
            info = await self.client.get_smhub_info()
        except HabitronError as err:
            _LOGGER.debug("Could not refresh the add-on slug: %s", err)
            return self.hub.slug
        # Same wire convention as habitron_client: "none" means no add-on.
        slug = str(info["software"].get("slug", "") or "").strip()
        if slug == "none":
            slug = ""
        if slug != self.hub.slug:
            _LOGGER.info("Hub add-on slug changed from %r to %r", self.hub.slug, slug)
            self.hub.slug = slug
        return slug

    @property
    def smhub_version(self) -> str:
        """Version for SmartHub."""
        return self.hub.version

    @property
    def smhub_type(self) -> str:
        """Hardware platform type of the SmartHub."""
        return self.hub.platform

    @property
    def smhub_name(self) -> str:
        """Configured name of the SmartHub (the config entry title)."""
        return self.entry.title

    @property
    def sensors(self) -> list[Sensor]:
        """Hub host readings exposed as percentages."""
        return self.hub.sensors

    @property
    def diags(self) -> list[Diagnostic]:
        """Hub host diagnostics (CPU frequency, load, temperature)."""
        return self.hub.diags

    @property
    def loglvl(self) -> list[Sensor]:
        """Hub logging levels (console, file)."""
        return self.hub.loglevels

    @property
    def host_diags_valid(self) -> bool:
        """Whether a host poll has ever succeeded."""
        return self.hub.host_valid

    def _conf_url(self, path: str) -> str | None:
        """Return the link to ``path`` in the hub's own web UI.

        Add-on links use ``homeassistant://`` so they work locally and remotely.
        """
        if not self.host:
            return None
        if self.is_addon:
            # The page is a query value, so "/" must be encoded too.
            return f"{self.base_url}?index={quote(path, safe='')}"
        return f"{self.base_url}{path}"

    async def _async_connect(self) -> None:
        """Resolve the hub address and probe it with the client."""
        if not self._host:
            self._host = self.host = await self._async_resolve_host()
        self._network_ip = await network.async_get_source_ip(
            self.hass, target_ip=self._host
        )
        _LOGGER.debug("Resolved network ip: %s", self._network_ip)
        self._client = HabitronClient(
            self._host, _BUS_PORT, secret=entry_secret(self.entry)
        )
        await self._client.connect()

    async def _async_resolve_host(self) -> str:
        """Return the IP address to reach the hub at."""
        if _is_ipv4(self._host_conf):
            return self._host_conf
        if self._host_conf == CONF_DEFAULT_HOST:
            return await network.async_get_source_ip(self.hass)
        return await get_host_ip(self._host_conf)

    async def async_setup(self) -> None:
        """Connect, register the hub device and build the bus model."""
        integration = await async_get_integration(self.hass, DOMAIN)
        if integration.version is not None:
            self._hbtn_version = str(integration.version)
        await self._async_connect()
        self.hub = await async_build_hub(self.client)
        await self._async_read_hub_info()
        await self._async_resolve_uid()
        async_check_hub_pairing(
            self.hass, self.entry, self.is_addon, self.hub_pairs, self.smhub_version
        )

        if self.is_addon:
            # The app panel also works when the add-on is not in the sidebar.
            self.base_url = f"homeassistant://app/{self.addon_slug}"
        else:
            self.base_url = f"http://{self.host}:{_WEB_PORT}"

        dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.entry.entry_id,
            configuration_url=self._conf_url("/hub"),
            connections=(
                {(dr.CONNECTION_NETWORK_MAC, self.hub.lan_mac)}
                if self.hub.lan_mac
                else set()
            ),
            identifiers={(DOMAIN, self.uid)},
            manufacturer=MANUFACTURER,
            name=self.smhub_name,
            model=self.smhub_type,
            sw_version=self.smhub_version,
            hw_version=None,
        )
        await self._register_iconset()

        # The build needs the hub's event server stopped; always restart it, and
        # stop inside the try since a failed stop request may still have landed.
        try:
            await self.reinit_hub(0)
            # Entries created by the core integration carry no token.
            await self.send_network_info(self.entry.data.get(KEY_TOKEN, ""))
            self.router = await async_build_system(self.client, b_uid=self.uid)
            # Stream name the panel entities address the Touch client by.
            for module in self.router.modules:
                if isinstance(module, SmartController):
                    module.stream_name = f"{slugify(module.name)}_{module.addr}"
            await self._register_bus_devices()
        finally:
            await self.reinit_hub(1)

    async def _async_resolve_uid(self) -> None:
        """Check the hub belongs to this entry and key the entry by its MAC."""
        if not self.hub.uid:
            self.hub.uid = self.entry.unique_id or self.entry.entry_id
            _LOGGER.debug("Hub reported no usable MAC; using %s as uid", self.uid)
            return

        # Only the LAN MAC identifies a hub.
        hub_macs = {self.uid}

        if (bound := async_hub_macs(self.hass, self.entry)) and bound.isdisjoint(
            hub_macs
        ):
            # Another hub answers at the stored address, e.g. after a DHCP change.
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="wrong_hub",
                translation_placeholders={
                    "host": self.host,
                    "expected": min(bound),
                    "found": self.uid,
                },
            )
        # Replace an ignored entry for this hub, as a config flow would.
        for ignored in self.hass.config_entries.async_entries(
            DOMAIN, include_ignore=True
        ):
            if ignored.source == SOURCE_IGNORE and ignored.unique_id == self.uid:
                await self.hass.config_entries.async_remove(ignored.entry_id)

        # No await from here on, or a concurrent setup could pass the check too.
        if any(
            not bound_elsewhere.isdisjoint(hub_macs)
            for other in self.hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != self.entry.entry_id
            and other.source != SOURCE_IGNORE
            and (bound_elsewhere := async_hub_macs(self.hass, other))
        ):
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="duplicate_hub",
                translation_placeholders={"host": self.host, "uid": self.uid},
            )
        if self.entry.unique_id != self.uid:
            _LOGGER.debug(
                "Adopting hub identity for %s: %s -> %s",
                self.entry.title,
                self.entry.unique_id,
                self.uid,
            )
            self.hass.config_entries.async_update_entry(self.entry, unique_id=self.uid)

    async def _register_iconset(self) -> None:
        """Register the Habitron frontend iconset (HACS only, best effort)."""
        files_path = Path(__file__).parent / "logos"
        path_config = StaticPathConfig(
            "/habitronfiles/hbt-icons.js",
            str(files_path / "hbt-icons.js"),
            False,
        )
        try:
            await self.hass.http.async_register_static_paths([path_config])
            add_extra_js_url(self.hass, "/habitronfiles/hbt-icons.js")
        except RuntimeError:
            # Already registered by an earlier setup in this process.
            pass

    async def _register_bus_devices(self) -> None:
        """Register the router + module devices and push their registry ids."""
        dev_reg = dr.async_get(self.hass)
        router = self.router
        # Scoped to our entry: identifiers are only unique within an entry.
        hub_dev = dev_reg.async_get_device_by_identifier(
            (DOMAIN, self.uid), self.entry.entry_id
        )

        rt_dev = dev_reg.async_get_or_create(
            config_entry_id=self.entry.entry_id,
            configuration_url=self._conf_url("/router"),
            identifiers={(DOMAIN, router.uid)},
            manufacturer=MANUFACTURER,
            name=router.name,
            model="Smart Router",
            sw_version=router.version,
            serial_number=router.serial,
            hw_version=None,
            via_device_id=hub_dev.id if hub_dev else None,
        )
        await self.client.send_devregid(0, rt_dev.id)

        for module in router.modules:
            # Only suggested, so a user's area assignment survives reloads.
            area_name = _area_name(router, module.area)
            dev = dev_reg.async_get_or_create(
                config_entry_id=self.entry.entry_id,
                configuration_url=self._conf_url(f"/module-{module.addr}"),
                identifiers={(DOMAIN, module.uid)},
                manufacturer=MANUFACTURER,
                suggested_area=area_name,
                name=module.name,
                model=MODULE_MODELS.get(module.typ, module.mod_type),
                sw_version=module.sw_version,
                hw_version=module.hw_version,
                via_device_id=rt_dev.id,
            )
            await self.client.send_devregid(module.addr, dev.id)

    async def update(self) -> None:
        """Refresh the hub's own host readings.

        Errors are swallowed so a host hiccup cannot fail the bus tick.
        """
        try:
            await async_refresh_hub(
                self.client, self.hub, hbtn_version=self._hbtn_version
            )
        except (HabitronError, OSError, TimeoutError) as err:
            _LOGGER.debug("SmartHub host readings skipped: %s", err)
            self.host_readings_ok = False
        else:
            self.host_readings_ok = True

    async def async_close(self) -> None:
        """Release the bus client on entry unload."""
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def restart(self) -> None:
        """Restart hub."""
        await self.client.hub_restart()

    async def reboot(self) -> None:
        """Reboot hub."""
        await self.client.hub_reboot()

    def async_set_auth_refused(self, refused: bool) -> None:
        """Raise or clear the repair issue on a change only."""
        if refused == self.auth_refused:
            return
        self.auth_refused = refused
        if refused:
            async_report_refused(self.hass, self.entry)
        else:
            async_clear_refused(self.hass, self.entry)

    async def _async_setup(self) -> None:
        """Connect to the hub and build the model, translating failures."""
        try:
            await self.async_setup()
        except (TimeoutError, HabitronTimeoutError) as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="connect_timeout",
            ) from err
        except ConnectionRefusedError as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="connect_refused",
                translation_placeholders={"error": str(err)},
            ) from err
        except HabitronAuthError as err:
            # Retried: a new secret by discovery reloads the entry anyway.
            async_report_refused(self.hass, self.entry)
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="pairing_refused",
            ) from err
        except (OSError, ConnectionError, HabitronError) as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="connect_error",
                translation_placeholders={"error": str(err)},
            ) from err

    async def _async_update_data(self) -> HbtnData:
        """Poll the bus and return the change-detection key."""
        try:
            async with asyncio.timeout(20):
                crc = await self.async_system_update()
        except (TimeoutError, HabitronTimeoutError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_timeout",
            ) from err
        except HabitronAuthError as err:
            self.async_set_auth_refused(True)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="pairing_refused",
            ) from err
        except (OSError, ConnectionError, HabitronConnectionError) as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_network_error",
                translation_placeholders={"error": str(err)},
            ) from err
        except HabitronError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_protocol_error",
                translation_placeholders={"error": str(err)},
            ) from err
        self.async_set_auth_refused(False)
        # Outside the try: a host reading hiccup must not fail the tick.
        await self.update()
        await self._async_update_router_issue()
        return HbtnData(
            crc=crc,
            host_readings_ok=self.host_readings_ok,
            sys_ok=self.router.sys_ok,
        )

    @callback
    def async_clear_router_issue(self) -> None:
        """Delete this entry's router repair issue."""
        ir.async_delete_issue(
            self.hass, DOMAIN, f"router_system_error_{self.router.uid}"
        )

    async def _async_update_router_issue(self) -> None:
        """Raise or clear the repair issue for a router system error."""
        issue_id = f"router_system_error_{self.router.uid}"
        if self.router.sys_ok:
            self._router_errors = None
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        if self._router_errors is None:
            self._router_errors = await self._async_module_errors()
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="router_system_error",
            translation_placeholders={
                "name": self.smhub_name,
                "errors": self._router_errors,
            },
        )

    async def _async_module_errors(self) -> str:
        """List the module faults the router reports, one line per module."""
        try:
            errors = await self.client.get_module_errors()
        except HabitronError as err:
            _LOGGER.debug("Could not read the module errors: %s", err)
            errors = {}
        names = {module.addr: module.name for module in self.router.modules}
        lines = []
        for addr, mask in sorted(errors.items()):
            label = f"{addr} {names[addr]}" if addr in names else str(addr)
            faults = ", ".join(
                f"{f.code} {f.label}" for f in decode_module_faults(mask)
            )
            lines.append(f"- {label}: {faults}")
        return "\n".join(lines) or "-"

    async def _async_read_hub_info(self) -> None:
        """Read the reported address, add-on variant and pairing from hub info.

        ``SmartHub.is_addon`` relies on the slug, which an add-on may lack.
        """
        info = await self.client.get_smhub_info()
        self.reported_ip = str(
            info.get("hardware", {}).get("network", {}).get("ip", "")
        )
        software = cast("dict[str, Any]", info.get("software", {}))
        self.is_addon = "App" in str(software.get("type", ""))
        self.hub_pairs = software.get("pairing") is True

    async def send_network_info(self, tok: str) -> None:
        """Tell the hub how to reach Home Assistant."""
        await self.client.send_network_info(
            self._network_ip,
            tok.encode("utf-8"),
            bytes.fromhex(normalise_mac(self.hub.lan_mac) or ""),
            is_addon=self.is_addon,
            version=self._hbtn_version,
            # Lets the hub have Home Assistant reload this entry after writing.
            entry_id=self.entry.entry_id,
        )
        _LOGGER.debug("Sent network info to hub - ip: %s", self._network_ip)

    async def reinit_hub(self, mode: int) -> bytes:
        """Restart the event server on the hub."""
        resp = await self.client.reinit_hub(mode)
        _LOGGER.debug("Re-initialized hub with mode %s", mode)
        return resp

    async def async_system_update(self) -> int:
        """Poll the bus, update the model in place and return the status CRC."""
        self.crc = await async_refresh_system(
            self.client, self.router, last_crc=self.crc
        )
        return self.crc

    async def handle_firmware(self, mod_nmbr: int) -> bytes:
        """Read a target's firmware status, or ``b""`` if it has not changed."""
        return await self._read_deduped("fw", mod_nmbr, self.client.handle_firmware)

    async def update_firmware(self, mod_nmbr: int) -> bytes:
        """Start a router/module firmware update."""
        return await self._read_deduped("fwupd", mod_nmbr, self.client.update_firmware)

    async def _read_deduped(
        self,
        stream: str,
        target: int,
        read: Callable[[int], Awaitable[tuple[bytes, int]]],
    ) -> bytes:
        """Return a stream's payload, or ``b""`` when its CRC has not moved."""
        payload, crc = await read(target)
        key = f"{stream}:{target}"
        if crc == self._stream_crc.get(key):
            return b""
        self._stream_crc[key] = crc
        return payload

    async def update_entity(
        self,
        hub_id: str,
        mod_id: int,
        evnt: int,
        arg1: int,
        arg2: int,
        arg3: int = 0,
        arg4: int = 0,
        arg5: int = 0,
    ) -> None:
        """Feed a SmartHub push event into the model."""
        if not self.owns_event_from(hub_id):
            return
        apply_event(self.router, mod_id, evnt, arg1, arg2, arg3, arg4, arg5)


class HbtnFirmwareCoordinator(DataUpdateCoordinator[dict[str, tuple[str, str]]]):
    """Poll firmware versions round-robin as ``{uid: (installed, latest)}``."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: HabitronConfigEntry,
        status: HbtnCoordinator,
    ) -> None:
        """Initialize the firmware coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name="Habitron firmware",
            config_entry=entry,
            update_interval=FW_POLL_INTERVAL,
        )
        self.status = status
        self._index = 0
        self.data = {}

    async def _async_update_data(self) -> dict[str, tuple[str, str]]:
        """Read one target's firmware (round-robin) and merge it into data."""
        targets: list[Router | Module] = [
            self.status.router,
            *self.status.router.modules,
        ]
        if targets:
            target = targets[self._index % len(targets)]
            self._index += 1
            await self._read_target(target)
        return self.data

    async def async_read_target(self, target: Router | Module) -> None:
        """Read one target's firmware now, e.g. right after flashing it."""
        await self._read_target(target)
        self.async_update_listeners()

    async def _read_target(self, target: Router | Module) -> None:
        """Read installed/latest firmware for a single target into data."""
        # The router answers as address 0; a module by its own bus address.
        addr = target.addr if isinstance(target, Module) else 0
        try:
            resp = await self.status.handle_firmware(addr)
        except (OSError, ConnectionError, HabitronError) as err:
            _LOGGER.debug("Firmware read failed for %s: %s", target.name, err)
            return
        if not resp:
            return  # unchanged (crc match) or read error
        versions = resp.decode("iso8859-1").split("\n")
        if len(versions) != 2:
            return
        installed, latest = versions[0], versions[1]
        if self.data.get(target.uid) == (installed, latest):
            return
        self.data[target.uid] = (installed, latest)
        if latest != installed:
            _LOGGER.info("Firmware %s: %s -> %s", target.name, installed, latest)


def hub_entries(hass: HomeAssistant) -> list[HabitronConfigEntry]:
    """Return the loaded SmartHub entries, without the SEA entry."""
    return [
        entry
        for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        if entry.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_SEA
    ]
