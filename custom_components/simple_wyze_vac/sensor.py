"""Support for the Wyze vacuum sensor platform."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from wyze_sdk.models.devices import Vacuum

from . import SimpleWyzeVacConfigEntry
from .coordinator import WyzeVacuumCoordinator, device_info_for

# The consumables Wyze tracks, keyed by their attribute on the SDK's
# ``Vacuum.supplies``. Remaining life is derived from the SDK's
# service-life table (filter 150 h, main brush 300 h, side brush 200 h).
CONSUMABLE_SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="filter",
        name="Filter",
        icon="mdi:air-filter",
    ),
    SensorEntityDescription(
        key="main_brush",
        name="Main brush",
        icon="mdi:broom",
    ),
    SensorEntityDescription(
        key="side_brush",
        name="Side brush",
        icon="mdi:brush",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SimpleWyzeVacConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Wyze vacuum sensor platform."""
    runtime = entry.runtime_data
    entities: list[SensorEntity] = []
    for vacuum in runtime.vacuums:
        entities.append(WyzeVacuumBatterySensor(runtime.coordinator, vacuum))
        entities.extend(
            WyzeVacuumConsumableSensor(runtime.coordinator, vacuum, description)
            for description in CONSUMABLE_SENSORS
        )
    async_add_entities(entities)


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


class WyzeVacuumConsumableSensor(
    CoordinatorEntity[WyzeVacuumCoordinator], SensorEntity
):
    """Report the remaining service life of one vacuum consumable."""

    entity_description: SensorEntityDescription

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: WyzeVacuumCoordinator,
        vacuum: Vacuum,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the consumable sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._mac = vacuum.mac
        self._attr_unique_id = f"{vacuum.mac}_{description.key}"
        self._attr_device_info = device_info_for(vacuum)

    @property
    def native_value(self) -> float | None:
        """Return the remaining service life in hours."""
        if self.coordinator.data is None:
            return None
        vacuum = self.coordinator.data.status.get(self._mac)
        if vacuum is None or vacuum.supplies is None:
            return None
        supply = getattr(vacuum.supplies, self.entity_description.key, None)
        # ``remaining`` computes ``type.max_hours - usage`` and raises
        # when usage was never reported; the supply type always comes
        # from the SDK's service-life table.
        if supply is None or supply.usage is None:
            return None
        return round(supply.remaining, 1)
