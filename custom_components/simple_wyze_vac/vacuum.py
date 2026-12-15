"""Support for the Wyze vacuum platform."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import requests
import voluptuous as vol

from homeassistant.components.vacuum import (
    Segment,
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from wyze_sdk.errors import WyzeClientError
from wyze_sdk.models.devices import VacuumSuctionLevel

from . import SimpleWyzeVacConfigEntry
from .auth import WyzeAuth, is_auth_error
from .coordinator import WyzeVacuumCoordinator, device_info_for, wyze_mode_to_activity

if TYPE_CHECKING:
    from wyze_sdk.models.devices import Vacuum, VacuumMapRoom, VacuumMapSummary

_LOGGER = logging.getLogger(__name__)

SET_CURRENT_MAP_SERVICE = "set_current_map"

FAN_SPEEDS: list[str] = [
    VacuumSuctionLevel.QUIET.describe(),
    VacuumSuctionLevel.STANDARD.describe(),
    VacuumSuctionLevel.STRONG.describe(),
]

_FAN_SPEED_LEVELS: dict[str, VacuumSuctionLevel] = {
    level.describe(): level
    for level in (
        VacuumSuctionLevel.QUIET,
        VacuumSuctionLevel.STANDARD,
        VacuumSuctionLevel.STRONG,
    )
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SimpleWyzeVacConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Wyze vacuum platform."""
    runtime = entry.runtime_data

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SET_CURRENT_MAP_SERVICE,
        {vol.Required("map_id"): cv.positive_int},
        "async_set_current_map",
    )

    async_add_entities(
        WyzeVacuum(runtime.coordinator, runtime.auth, vacuum)
        for vacuum in runtime.vacuums
    )


class WyzeVacuum(CoordinatorEntity[WyzeVacuumCoordinator], StateVacuumEntity):
    """Representation of a Wyze vacuum cleaner."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = (
        VacuumEntityFeature.CLEAN_AREA
        | VacuumEntityFeature.FAN_SPEED
        | VacuumEntityFeature.MAP
        | VacuumEntityFeature.PAUSE
        | VacuumEntityFeature.RETURN_HOME
        | VacuumEntityFeature.START
        | VacuumEntityFeature.STATE
        | VacuumEntityFeature.STOP
    )

    def __init__(
        self,
        coordinator: WyzeVacuumCoordinator,
        auth: WyzeAuth,
        vacuum: Vacuum,
    ) -> None:
        """Initialize the vacuum entity."""
        super().__init__(coordinator)
        self._auth = auth
        self._mac = vacuum.mac
        self._attr_unique_id = vacuum.mac
        self._attr_device_info = device_info_for(vacuum)

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    @property
    def _vacuum(self) -> Vacuum | None:
        """Return the latest known status of this vacuum."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.status.get(self._mac)

    @property
    def activity(self) -> VacuumActivity | None:
        """Return the current vacuum activity."""
        vacuum = self._vacuum
        if vacuum is None:
            return None
        # The SDK property raises AttributeError when Wyze never reported a
        # mode, hence getattr with a default.
        return wyze_mode_to_activity(getattr(vacuum, "mode", None))

    @property
    def fan_speed(self) -> str | None:
        """Return the current fan speed."""
        vacuum = self._vacuum
        if vacuum is None:
            return None
        # The SDK property raises AttributeError when Wyze never reported a
        # clean level, hence getattr with a default.
        level = getattr(vacuum, "clean_level", None)
        if level is None:
            return None
        return level.describe()

    @property
    def fan_speed_list(self) -> list[str]:
        """Return the list of available fan speeds."""
        return FAN_SPEEDS

    @property
    def battery_level(self) -> int | None:
        """Return the battery level.

        Wyze reports the battery percentage through the oddly-named
        ``voltage`` property.
        """
        vacuum = self._vacuum
        if vacuum is None or vacuum.voltage is None:
            return None
        return int(vacuum.voltage)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the vacuum cleaner."""
        data: dict[str, Any] = {}
        if self.coordinator.data is None:
            return data

        vacuum = self._vacuum
        if vacuum is not None and vacuum.supplies is not None:
            for name in ("filter", "main_brush", "side_brush"):
                supply = getattr(vacuum.supplies, name, None)
                # ``remaining`` raises when ``usage`` was never reported,
                # so check usage first.
                if supply is not None and supply.usage is not None:
                    # Remaining service life, in hours.
                    data[name] = supply.remaining

        record = self.coordinator.data.last_clean.get(self._mac)
        if record is not None:
            if record.clean_size is not None:
                # The SDK already converts the raw API value to sq.ft.
                data["last_clean_size"] = round(record.clean_size, 1)
            if record.clean_time is not None:
                data["last_clean_duration"] = record.clean_time  # minutes
            if record.started is not None:
                data["last_cleaned"] = record.started.isoformat()

        maps = self.coordinator.data.maps.get(self._mac, [])
        if maps:
            data["maps"] = [
                {
                    "id": map_summary.id,
                    "name": map_summary.name,
                    "current": map_summary.is_current,
                }
                for map_summary in maps
            ]

        return data

    # ------------------------------------------------------------------
    # Segments (room cleaning via HA areas)
    # ------------------------------------------------------------------

    def _current_map(self) -> VacuumMapSummary | None:
        """Return the vacuum's current map, if known."""
        if self.coordinator.data is None:
            return None
        for map_summary in self.coordinator.data.maps.get(self._mac, []):
            if map_summary.is_current:
                return map_summary
        return None

    def _segments(self) -> list[Segment]:
        """Return the cleanable segments (rooms of the current map)."""
        current_map = self._current_map()
        if current_map is None:
            return []
        rooms: list[VacuumMapRoom] = list(current_map.rooms or [])
        return [
            Segment(id=str(room.id), name=room.name or f"Room {room.id}")
            for room in rooms
        ]

    async def async_get_segments(self) -> list[Segment]:
        """Get the segments that can be cleaned."""
        return self._segments()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator.

        Creates a repair issue when the vacuum reports different segments
        than what was available when the area mapping was last configured.
        """
        super()._handle_coordinator_update()
        if self.registry_entry is None:
            return
        last_seen = self.last_seen_segments
        if last_seen is None:
            # No area mapping has been configured yet; nothing to check.
            return
        current_map = self._current_map()
        if current_map is None:
            # Map not loaded yet; avoid false alarms.
            return
        current_ids = {segment.id for segment in self._segments()}
        if current_ids != {segment.id for segment in last_seen}:
            self.async_create_segments_issue()

    async def async_clean_segments(self, segment_ids: list[str], **kwargs: Any) -> None:
        """Clean the selected rooms."""
        room_ids = [int(segment_id) for segment_id in segment_ids]
        await self._async_call(
            lambda: self._auth.client.vacuums.sweep_rooms(
                device_mac=self._mac, room_ids=room_ids
            )
        )
        await self.coordinator.async_request_refresh()

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def _async_call(self, command: Callable[[], Any]) -> Any:
        """Run a Wyze command in the executor.

        If the Wyze session expired underneath us, recover it once (token
        refresh or re-login) and retry, so commands keep working across
        token rotation. When recovery fails, kick off reauthentication.
        """
        try:
            return await self.hass.async_add_executor_job(command)
        except (WyzeClientError, requests.RequestException) as err:
            if not is_auth_error(err):
                raise
            _LOGGER.debug("Wyze session expired during command; recovering")
            if await self._auth.async_recover() is None:
                self.coordinator.config_entry.async_start_reauth(self.hass)
                raise HomeAssistantError(
                    "Wyze session expired; reauthentication has been started"
                ) from err
            return await self.hass.async_add_executor_job(command)

    async def async_start(self) -> None:
        """Start or resume the cleaning task."""
        await self._async_call(
            lambda: self._auth.client.vacuums.clean(device_mac=self._mac)
        )
        await self.coordinator.async_request_refresh()

    async def async_pause(self) -> None:
        """Pause the cleaning task."""
        await self._async_call(
            lambda: self._auth.client.vacuums.pause(device_mac=self._mac)
        )
        await self.coordinator.async_request_refresh()

    async def async_stop(self, **kwargs: Any) -> None:
        """Stop the vacuum cleaner.

        Wyze robots cannot halt in place; stopping pauses the current clean
        so that it can be resumed later.
        """
        await self.async_pause()

    async def async_return_to_base(self) -> None:
        """Set the vacuum cleaner to return to the dock."""
        await self._async_call(
            lambda: self._auth.client.vacuums.dock(device_mac=self._mac)
        )
        await self.coordinator.async_request_refresh()

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        """Set the vacuum's fan speed."""
        level = _FAN_SPEED_LEVELS.get(fan_speed)
        if level is None:
            raise HomeAssistantError(f"Invalid fan speed: {fan_speed}")
        vacuum = self._vacuum
        if vacuum is None:
            raise HomeAssistantError(
                "Vacuum status is unknown; cannot set fan speed"
            )
        await self._async_call(
            lambda: self._auth.client.vacuums.set_suction_level(
                device_mac=self._mac,
                # The SDK hangs the model string off the product, not the device.
                device_model=vacuum.product.model,
                suction_level=level,
            )
        )
        await self.coordinator.async_request_refresh()

    async def async_set_current_map(self, map_id: int) -> None:
        """Set the vacuum's current map (service: set_current_map)."""
        await self._async_call(
            lambda: self._auth.client.vacuums.set_current_map(
                device_mac=self._mac, map_id=map_id
            )
        )
        await self.coordinator.async_request_refresh()
