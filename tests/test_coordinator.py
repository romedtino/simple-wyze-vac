"""Tests for coordinator helper functions."""

from datetime import timedelta

import pytest

from homeassistant.components.vacuum.const import VacuumActivity

from wyze_sdk.models.devices import VacuumMode

from custom_components.simple_wyze_vac.coordinator import (
    parse_scan_interval,
    wyze_mode_to_activity,
)
from custom_components.simple_wyze_vac.const import DEFAULT_SCAN_INTERVAL


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("01:30:00", timedelta(hours=1, minutes=30)),
        ("00:05:00", timedelta(minutes=5)),
        ("04:00:00", timedelta(hours=4)),
        (None, DEFAULT_SCAN_INTERVAL),
        ("", DEFAULT_SCAN_INTERVAL),
        ("not-an-interval", DEFAULT_SCAN_INTERVAL),
        ("25:00", DEFAULT_SCAN_INTERVAL),  # too few parts
        ("00:00:00", DEFAULT_SCAN_INTERVAL),  # non-positive
        ("-01:00:00", DEFAULT_SCAN_INTERVAL),  # negative
    ],
)
def test_parse_scan_interval(value: str | None, expected: timedelta) -> None:
    """Valid HH:MM:SS strings parse; anything else falls back to the default."""
    assert parse_scan_interval(value) == expected


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (VacuumMode.CLEANING, VacuumActivity.CLEANING),
        (VacuumMode.SWEEPING, VacuumActivity.CLEANING),
        (VacuumMode.QUICK_MAPPING_MAPPING, VacuumActivity.CLEANING),
        (VacuumMode.IDLE, VacuumActivity.DOCKED),
        (VacuumMode.BREAK_POINT, VacuumActivity.DOCKED),
        (VacuumMode.DOCKED_NOT_COMPLETE, VacuumActivity.DOCKED),
        (VacuumMode.RETURNING_TO_CHARGE, VacuumActivity.RETURNING),
        (VacuumMode.ON_WAY_CHARGE, VacuumActivity.RETURNING),
        (VacuumMode.FINISHED_RETURNING_TO_CHARGE, VacuumActivity.RETURNING),
        (VacuumMode.FULL_FINISH_SWEEPING_ON_WAY_CHARGE, VacuumActivity.RETURNING),
        (VacuumMode.PAUSED, VacuumActivity.PAUSED),
        (VacuumMode.PAUSE, VacuumActivity.PAUSED),
        (VacuumMode.QUICK_MAPPING_PAUSED, VacuumActivity.PAUSED),
        # Wyze never reported a mode: render "unknown", don't guess.
        (None, None),
    ],
)
def test_wyze_mode_to_activity(
    mode: VacuumMode | None, expected: VacuumActivity | None
) -> None:
    """Wyze modes map onto HA vacuum activities as designed."""
    assert wyze_mode_to_activity(mode) is expected