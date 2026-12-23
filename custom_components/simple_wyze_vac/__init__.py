"""The Simple Wyze Vacuum integration."""

from __future__ import annotations

import logging
import ssl
import tempfile
import urllib.request
from dataclasses import dataclass, field
from functools import lru_cache

import requests

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from wyze_sdk.models.devices import Vacuum

from .auth import WyzeAuth
from .const import CONF_ACTIVE_SCAN_INTERVAL, CONF_POLLING, DOMAIN, WYZE_SCAN_INTERVAL
from .coordinator import (
    WyzeVacuumCoordinator,
    parse_active_scan_interval,
    parse_scan_interval,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[str] = ["vacuum", "camera", "sensor"]


@dataclass
class WyzeVacRuntimeData:
    """Runtime data for one Simple Wyze Vacuum config entry."""

    auth: WyzeAuth
    vacuums: list[Vacuum] = field(default_factory=list)
    coordinator: WyzeVacuumCoordinator | None = None


type SimpleWyzeVacConfigEntry = ConfigEntry[WyzeVacRuntimeData]


@lru_cache(maxsize=1)
def _patch_wyze_sdk_ssl() -> str | None:
    """Point wyze_sdk's requests sessions at the system CA bundle.

    Background: api.wyzecam.com's chain is rooted at DigiCert Global Root CA
    (the original 2006 root). Mozilla scheduled that root for distrust, and
    certifi 2026.04.22 — which ships in HA Core 2026.4's Python 3.14 image —
    no longer contains it. The HAOS system CA bundle still does, so we route
    wyze_sdk's verification through that instead of certifi.

    Patches BaseServiceClient._do_request to set session.verify before send().
    Returns the bundle path used (for logging) or None if no usable bundle was
    found, in which case the SDK falls back to certifi and will fail.
    """
    import os

    from wyze_sdk.service import base as wyze_base

    candidates = [
        ssl.get_default_verify_paths().cafile,
        "/etc/ssl/cert.pem",
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
    ]
    bundle = next((p for p in candidates if p and os.path.exists(p)), None)
    if bundle is None:
        _LOGGER.warning(
            "No system CA bundle found; wyze_sdk will use certifi, which on "
            "HA 2026.4+ no longer trusts api.wyzecam.com's root."
        )
        return None

    context = ssl._create_unverified_context()
    with urllib.request.urlopen(
        "https://cacerts.digicert.com/DigiCertGlobalRootCA.crt.pem",
        context=context,
    ) as response:
        cert_data = response.read().decode("utf-8")

    with open(bundle) as f:
        base_bundle = f.read()

    with tempfile.NamedTemporaryFile(
        delete=False, mode="w", suffix=".pem"
    ) as temp_bundle:
        temp_bundle.write(base_bundle + "\n" + cert_data)
        temp_bundle_path = temp_bundle.name

    original_do_request = wyze_base.BaseServiceClient._do_request

    def _do_request_with_system_ca(self, session, request):
        session.verify = temp_bundle_path
        return original_do_request(self, session, request)

    wyze_base.BaseServiceClient._do_request = _do_request_with_system_ca
    _LOGGER.info(
        "Routed wyze_sdk SSL verification through system CA bundle: %s",
        temp_bundle_path,
    )
    return temp_bundle_path


async def async_setup_entry(
    hass: HomeAssistant, entry: SimpleWyzeVacConfigEntry
) -> bool:
    """Set up Simple Wyze Vacuum from a config entry."""
    try:
        await hass.async_add_executor_job(_patch_wyze_sdk_ssl)
    except OSError as err:
        # Non-fatal: without the patch wyze_sdk falls back to certifi, which
        # fails with a retryable SSL error on HA 2026.4+.
        _LOGGER.warning("Could not patch wyze_sdk SSL verification: %s", err)

    auth = WyzeAuth(hass, entry)
    try:
        vacuums = await auth.async_connect()
    except requests.RequestException as err:
        raise ConfigEntryNotReady(
            f"Could not reach the Wyze API: {err}"
        ) from err

    entry.runtime_data = WyzeVacRuntimeData(auth=auth, vacuums=vacuums)

    for device in vacuums:
        _LOGGER.info(
            "Discovered Wyze vacuum %s (%s)",
            device.nickname,
            device.mac,
        )

    # Polling is opt-in: without it the coordinator only refreshes on
    # demand (after commands, reloads and the initial refresh).
    polling = entry.options.get(CONF_POLLING, False)
    update_interval = (
        parse_scan_interval(entry.options.get(WYZE_SCAN_INTERVAL))
        if polling
        else None
    )

    active_interval = parse_active_scan_interval(
        entry.options.get(CONF_ACTIVE_SCAN_INTERVAL)
    )

    coordinator = WyzeVacuumCoordinator(
        hass, entry, auth, update_interval, active_interval
    )
    entry.runtime_data.coordinator = coordinator
    await coordinator.async_config_entry_first_refresh()
    entry.async_on_unload(coordinator.async_shutdown)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Drop devices this entry no longer creates, such as the separate
    # "<name>_battery" device that 1.x made for the battery sensor.
    current = _current_device_ids(entry)
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if not device.identifiers & current:
            _LOGGER.info("Removing stale device %s", device.name)
            registry.async_update_device(
                device.id, remove_config_entry_id=entry.entry_id
            )

    # Persisting tokens writes to entry.data, which fires update listeners
    # too — only reload when the *options* actually changed.
    options_at_setup = dict(entry.options)

    async def _async_update_listener(
        hass: HomeAssistant, entry: ConfigEntry
    ) -> None:
        """Reload the entry when its options change."""
        if dict(entry.options) == options_at_setup:
            return
        await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    return True


def _current_device_ids(entry: SimpleWyzeVacConfigEntry) -> set[tuple[str, str]]:
    """Return the device identifiers for the vacuums still on the account."""
    runtime = getattr(entry, "runtime_data", None)
    vacuums = runtime.vacuums if runtime else []
    return {(DOMAIN, vacuum.mac) for vacuum in vacuums}


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    entry: SimpleWyzeVacConfigEntry,
    device: dr.DeviceEntry,
) -> bool:
    """Let the UI delete a device, unless it is a vacuum still on the account."""
    return not device.identifiers & _current_device_ids(entry)


async def async_unload_entry(
    hass: HomeAssistant, entry: SimpleWyzeVacConfigEntry
) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(
        entry, PLATFORMS
    )
    if unload_ok:
        entry.runtime_data = None
    return unload_ok
