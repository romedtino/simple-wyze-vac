"""Support for the Wyze vacuum sensor platform."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from wyze_sdk.models.devices import Vacuum

from . import SimpleWyzeVacConfigEntry
from .coordinator import WyzeVacuumCoordinator, device_info_for


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SimpleWyzeVacConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Wyze vacuum sensor platform."""
    runtime = entry.runtime_data
    async_add_entities(
        WyzeVacuumBatterySensor(runtime.coordinator, vacuum)
        for vacuum in runtime.vacuums
    )


class WyzeVacuumBatterySensor(
    CoordinatorEntity[WyzeVacuumCoordinator], SensorEntity
):
    """Report the battery level of a Wyze vacuum."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True
    _attr_name = "Battery"

    def __init__(
        self,
        coordinator: WyzeVacuumCoordinator,
        vacuum: Vacuum,
    ) -> None:
        """Initialize the battery sensor."""
        super().__init__(coordinator)
        self._mac = vacuum.mac
        self._attr_unique_id = f"{vacuum.mac}_battery"
        self._attr_device_info = device_info_for(vacuum)

    @property
    def native_value(self) -> int | None:
        """Return the battery level percentage."""
        if self.coordinator.data is None:
            return None
        vacuum = self.coordinator.data.status.get(self._mac)
        if vacuum is None or vacuum.voltage is None:
            return None
        return int(vacuum.voltage)
