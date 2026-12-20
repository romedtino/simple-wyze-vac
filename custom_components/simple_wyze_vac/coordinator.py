"""Data update coordinator for the Simple Wyze Vacuum integration."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING

import aiohttp
import requests

from homeassistant.components.vacuum.const import VacuumActivity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from wyze_sdk.errors import WyzeClientError
from wyze_sdk.models.devices import Vacuum, VacuumMode

from .auth import WyzeAuth, is_auth_error
from .const import (
    DEFAULT_ACTIVE_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_ACTIVE_SCAN_INTERVAL,
)

if TYPE_CHECKING:
    from wyze_sdk.models.devices.vacuums import (
        VacuumMapSummary,
        VacuumSweepRecord,
    )

    from . import SimpleWyzeVacConfigEntry

_LOGGER = logging.getLogger(__name__)

MAP_IMAGE_TIMEOUT = 30

# Activities that mean "the vacuum was just cleaning and may have a new
# sweep record now that it is docked".
_ACTIVE_ACTIVITIES = (VacuumActivity.CLEANING, VacuumActivity.RETURNING)


@dataclass(slots=True)
class WyzeVacuumData:
    """Snapshot of the Wyze account's vacuums, keyed by MAC address."""

    status: dict[str, Vacuum] = field(default_factory=dict)
    maps: dict[str, list[VacuumMapSummary]] = field(default_factory=dict)
    map_paths: dict[str, str] = field(default_factory=dict)
    last_clean: dict[str, VacuumSweepRecord | None] = field(default_factory=dict)


def parse_scan_interval(
    value: str | None, default: timedelta = DEFAULT_SCAN_INTERVAL
) -> timedelta:
    """Parse an ``HH:MM:SS`` interval string into a timedelta.

    Falls back to ``default`` (:data:`DEFAULT_SCAN_INTERVAL`) for missing, malformed or
    non-positive values.
    """
    if value:
        try:
            hours, minutes, seconds = (int(part) for part in value.split(":"))
            interval = timedelta(hours=hours, minutes=minutes, seconds=seconds)
        except (ValueError, TypeError):
            _LOGGER.warning(
                "Invalid scan interval %r; using %s", value, default
            )
        else:
            if interval.total_seconds() > 0:
                return interval
            _LOGGER.warning(
                "Scan interval must be positive; using %s", default
            )
    return default


def parse_active_scan_interval(value: str | None) -> timedelta:
    """Parse the active-polling interval, defaulting to 60 s, floored at 30 s."""
    interval = parse_scan_interval(value, DEFAULT_ACTIVE_SCAN_INTERVAL)
    return max(interval, MIN_ACTIVE_SCAN_INTERVAL)


# Activities that warrant the faster active-polling interval.
_POLL_FAST_ACTIVITIES = (
    VacuumActivity.CLEANING,
    VacuumActivity.RETURNING,
    VacuumActivity.PAUSED,
)


def next_update_interval(
    status: dict[str, Vacuum],
    idle_interval: timedelta | None,
    active_interval: timedelta,
) -> timedelta | None:
    """Return the interval until the next poll.

    ``None`` (polling disabled) stays ``None``. Otherwise poll at the active
    interval while any vacuum is busy, and at the idle interval when all are
    docked or idle.
    """
    if idle_interval is None:
        return None
    busy = any(
        wyze_mode_to_activity(getattr(vac, "mode", None)) in _POLL_FAST_ACTIVITIES
        for vac in status.values()
    )
    return min(idle_interval, active_interval) if busy else idle_interval


def wyze_mode_to_activity(mode: VacuumMode | None) -> VacuumActivity | None:
    """Map a Wyze vacuum mode onto a Home Assistant vacuum activity.

    ``None`` means Wyze never reported a mode — the SDK leaves the attribute
    unset in that case. HA renders it as "unknown", which is more honest
    than guessing "error".
    """
    if mode is None:
        return None
    if mode in (
        VacuumMode.SWEEPING,
        VacuumMode.CLEANING,
        VacuumMode.QUICK_MAPPING_MAPPING,
    ):
        return VacuumActivity.CLEANING
    if mode in (
        VacuumMode.IDLE,
        VacuumMode.BREAK_POINT,
        VacuumMode.DOCKED_NOT_COMPLETE,
        VacuumMode.QUICK_MAPPING_DOCKED_NOT_COMPLETE,
    ):
        return VacuumActivity.DOCKED
    if mode in (
        VacuumMode.ON_WAY_CHARGE,
        VacuumMode.FULL_FINISH_SWEEPING_ON_WAY_CHARGE,
        VacuumMode.FINISHED_RETURNING_TO_CHARGE,
        VacuumMode.RETURNING_TO_CHARGE,
        VacuumMode.QUICK_MAPPING_COMPLETED_RETURNING_TO_CHARGE,
    ):
        return VacuumActivity.RETURNING
    if mode in (
        VacuumMode.PAUSED,
        VacuumMode.PAUSE,
        VacuumMode.QUICK_MAPPING_PAUSED,
    ):
        return VacuumActivity.PAUSED
    return VacuumActivity.ERROR


def device_info_for(vacuum: Vacuum) -> DeviceInfo:
    """Return the device registry info shared by all of a vacuum's entities."""
    return DeviceInfo(
        identifiers={(DOMAIN, vacuum.mac)},
        name=vacuum.nickname,
        manufacturer="Wyze Inc.",
        # The SDK hangs the model string off the product, not the device.
        model=vacuum.product.model,
        serial_number=vacuum.mac,
    )


def map_image_path(hass: HomeAssistant, mac: str) -> str:
    """Return the absolute path of a vacuum's downloaded map image."""
    return hass.config.path("www", DOMAIN, f"{mac}_map.jpg")


class WyzeVacuumCoordinator(DataUpdateCoordinator[WyzeVacuumData]):
    """Coordinate Wyze API polling for one config entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SimpleWyzeVacConfigEntry,
        auth: WyzeAuth,
        update_interval: timedelta | None,
        active_interval: timedelta = DEFAULT_ACTIVE_SCAN_INTERVAL,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=update_interval,
        )
        self._entry = entry
        self._auth = auth
        self._idle_interval = update_interval
        self._active_interval = active_interval

    @property
    def auth(self) -> WyzeAuth:
        """Return the auth manager backing this coordinator."""
        return self._auth

    async def _async_update_data(self) -> WyzeVacuumData:
        """Fetch fresh data and pick the interval until the next poll."""
        data = await self._async_fetch_data()
        self.update_interval = next_update_interval(
            data.status, self._idle_interval, self._active_interval
        )
        return data

    async def _async_fetch_data(self) -> WyzeVacuumData:
        """Fetch status, maps, map images and last-clean records."""
        vacuums = self._entry.runtime_data.vacuums

        previous: dict[str, VacuumActivity] = {}
        if self.data is not None:
            previous = {
                # The SDK property raises AttributeError when Wyze never
                # reported a mode, hence getattr with a default.
                mac: wyze_mode_to_activity(getattr(vac, "mode", None))
                for mac, vac in self.data.status.items()
            }

        status: dict[str, Vacuum] = {}
        for vacuum in vacuums:
            status[vacuum.mac] = await self._async_fetch_info(vacuum)

        maps = await self._async_fetch_maps(vacuums)
        map_paths = await self._async_fetch_map_images(maps)

        # Sweep records only change when a clean finishes; fetching them on
        # the first update and on cleaning -> docked transitions keeps the
        # Wyze API call count low.
        last_clean: dict[str, VacuumSweepRecord | None] = {}
        for vacuum in vacuums:
            mac = vacuum.mac
            known = mac in previous
            activity = wyze_mode_to_activity(getattr(status[mac], "mode", None))
            just_finished = (
                not known
                or (previous.get(mac) in _ACTIVE_ACTIVITIES and activity is VacuumActivity.DOCKED)
            )
            if just_finished:
                last_clean[mac] = await self._async_fetch_last_clean(mac)

        return WyzeVacuumData(
            status=status, maps=maps, map_paths=map_paths, last_clean=last_clean
        )

    async def _async_fetch_info(self, vacuum: Vacuum) -> Vacuum:
        """Fetch one vacuum's status, recovering the session when needed."""
        try:
            return await self._async_info_call(vacuum.mac)
        except (WyzeClientError, requests.RequestException) as err:
            if not is_auth_error(err):
                raise UpdateFailed(
                    f"Could not fetch {vacuum.nickname} status: {err}"
                ) from err

        # Session expired: try to recover silently before bothering anyone.
        try:
            recovered = await self._auth.async_recover()
        except (WyzeClientError, requests.RequestException) as rec_err:
            _LOGGER.debug("Wyze session recovery failed: %s", rec_err)
            recovered = None

        if recovered is None:
            _LOGGER.info(
                "Wyze session for %s expired; starting reauthentication",
                vacuum.nickname,
            )
            self._entry.async_start_reauth(self.hass)
            raise UpdateFailed(
                "Wyze session expired; reauthentication has been started"
            )

        try:
            return await self._async_info_call(vacuum.mac)
        except (WyzeClientError, requests.RequestException) as err:
            raise UpdateFailed(
                f"Could not fetch {vacuum.nickname} status: {err}"
            ) from err

    async def _async_info_call(self, mac: str) -> Vacuum:
        client = self._auth.client
        return await self.hass.async_add_executor_job(
            lambda: client.vacuums.info(device_mac=mac)
        )

    async def _async_fetch_maps(
        self, vacuums: list[Vacuum]
    ) -> dict[str, list[VacuumMapSummary]]:
        """Fetch map summaries for every vacuum; failures are non-fatal."""
        maps: dict[str, list[VacuumMapSummary]] = {}
        client = self._auth.client
        for vacuum in vacuums:
            try:
                maps[vacuum.mac] = list(
                    await self.hass.async_add_executor_job(
                        lambda mac=vacuum.mac: client.vacuums.get_maps(device_mac=mac)
                    )
                )
            except (WyzeClientError, requests.RequestException) as err:
                _LOGGER.warning(
                    "Could not fetch maps for %s: %s", vacuum.nickname, err
                )
                maps[vacuum.mac] = []
        return maps

    async def _async_fetch_map_images(
        self, maps: dict[str, list[VacuumMapSummary]]
    ) -> dict[str, str]:
        """Download the current map image of every vacuum; non-fatal."""
        paths: dict[str, str] = {}
        session = async_get_clientsession(self.hass)
        for mac, map_list in maps.items():
            current = next((m for m in map_list if m.is_current), None)
            if current is None or not current.img_url:
                continue
            path = map_image_path(self.hass, mac)
            try:
                await self.hass.async_add_executor_job(
                    partial(os.makedirs, os.path.dirname(path), exist_ok=True)
                )
                async with session.get(
                    current.img_url,
                    timeout=aiohttp.ClientTimeout(total=MAP_IMAGE_TIMEOUT),
                ) as response:
                    if response.status != 200:
                        _LOGGER.debug(
                            "Map image for %s returned HTTP %s",
                            mac,
                            response.status,
                        )
                        continue
                    content = await response.read()
                await self.hass.async_add_executor_job(_write_file, path, content)
                paths[mac] = path
            except (aiohttp.ClientError, TimeoutError, OSError) as err:
                _LOGGER.debug(
                    "Could not download map image for %s: %s", mac, err
                )
        return paths

    async def _async_fetch_last_clean(
        self, mac: str
    ) -> VacuumSweepRecord | None:
        """Fetch the most recent sweep record; failures are non-fatal."""
        client = self._auth.client
        try:
            records = await self.hass.async_add_executor_job(
                lambda: client.vacuums.get_sweep_records(
                    device_mac=mac, limit=5, since=datetime.now()
                )
            )
        except (WyzeClientError, requests.RequestException) as err:
            _LOGGER.debug("Could not fetch sweep records for %s: %s", mac, err)
            return None
        return records[0] if records else None


def _write_file(path: str, content: bytes) -> None:
    """Write downloaded map image bytes to disk (runs in the executor)."""
    with open(path, "wb") as file:
        file.write(content)
