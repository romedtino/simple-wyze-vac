"""Support for the Wyze vacuum map camera platform."""

from __future__ import annotations

from homeassistant.components.local_file.camera import LocalFile
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from wyze_sdk.models.devices import Vacuum

from . import SimpleWyzeVacConfigEntry
from .coordinator import device_info_for, map_image_path


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SimpleWyzeVacConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Wyze vacuum map camera platform."""
    runtime = entry.runtime_data
    async_add_entities(WyzeVacuumMapCamera(hass, vacuum) for vacuum in runtime.vacuums)


class WyzeVacuumMapCamera(LocalFile):
    """Show the latest map image downloaded by the coordinator.

    The image file is refreshed on every coordinator update; the camera
    serves it on demand, so the view is always up to date.
    """

    def __init__(self, hass: HomeAssistant, vacuum: Vacuum) -> None:
        """Initialize the map camera."""
        super().__init__(
            name=f"{vacuum.nickname} Map",
            file_path=map_image_path(hass, vacuum.mac),
            unique_id=f"{vacuum.mac}_map",
        )
        self._attr_device_info = device_info_for(vacuum)
