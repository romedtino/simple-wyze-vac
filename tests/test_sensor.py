"""Tests for the Wyze vacuum sensor platform."""

from unittest.mock import MagicMock

import pytest

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant

from custom_components.simple_wyze_vac.const import DOMAIN
from custom_components.simple_wyze_vac.coordinator import (
    WyzeVacuumCoordinator,
    WyzeVacuumData,
)
from custom_components.simple_wyze_vac.sensor import (
    CONSUMABLE_SENSORS,
    WyzeVacuumConsumableSensor,
)

from tests.common import TEST_MAC, make_entry_data, make_vacuum


def _make_sensor(
    hass: HomeAssistant, key: str, data: WyzeVacuumData | None
) -> WyzeVacuumConsumableSensor:
    """Build a consumable sensor wired to a coordinator holding ``data``."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(domain=DOMAIN, version=2, data=make_entry_data())
    entry.add_to_hass(hass)
    coordinator = WyzeVacuumCoordinator(hass, entry, MagicMock(), None)
    if data is not None:
        coordinator.async_set_updated_data(data)
    description = next(d for d in CONSUMABLE_SENSORS if d.key == key)
    sensor = WyzeVacuumConsumableSensor(coordinator, make_vacuum(), description)
    sensor.hass = hass
    return sensor


@pytest.mark.parametrize(
    ("key", "usage_kwarg", "expected"),
    [
        # Usage hours against the SDK's service-life table (filter 150 h,
        # main brush 300 h, side brush 200 h); the first three mirror
        # what the real vacuum reported.
        ("filter", {"filter": 9.0}, 141.0),
        ("main_brush", {"main_brush": 181.0}, 119.0),
        ("side_brush", {"side_brush": 9.0}, 191.0),
        ("filter", {"filter": 137.5}, 12.5),
    ],
)
async def test_native_value(
    hass: HomeAssistant, key: str, usage_kwarg: dict, expected: float
) -> None:
    """Remaining life is the service-life table minus reported usage."""
    data = WyzeVacuumData(status={TEST_MAC: make_vacuum(**usage_kwarg)})
    sensor = _make_sensor(hass, key, data)
    assert sensor.native_value == expected


async def test_native_value_unreported_usage(hass: HomeAssistant) -> None:
    """Wyze never reporting usage renders "unknown", not a full lifespan."""
    data = WyzeVacuumData(status={TEST_MAC: make_vacuum()})
    sensor = _make_sensor(hass, "filter", data)
    assert sensor.native_value is None


async def test_native_value_without_data(hass: HomeAssistant) -> None:
    """No coordinator data yet means no value."""
    sensor = _make_sensor(hass, "filter", None)
    assert sensor.native_value is None


async def test_native_value_without_vacuum(hass: HomeAssistant) -> None:
    """A status payload missing this vacuum means no value."""
    data = WyzeVacuumData(status={})
    sensor = _make_sensor(hass, "filter", data)
    assert sensor.native_value is None


async def test_sensor_metadata(hass: HomeAssistant) -> None:
    """Unique ids, naming, units and classes follow HA conventions."""
    sensor = _make_sensor(hass, "main_brush", None)
    assert sensor.unique_id == f"{TEST_MAC}_main_brush"
    assert sensor.name == "Main brush"
    assert sensor.device_class is SensorDeviceClass.DURATION
    assert sensor.native_unit_of_measurement == UnitOfTime.HOURS
    assert sensor.state_class is SensorStateClass.MEASUREMENT
    assert sensor.icon == "mdi:broom"
