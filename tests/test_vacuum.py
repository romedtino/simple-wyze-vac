"""Tests for the Wyze vacuum entity."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from homeassistant.components.vacuum import (
    ISSUE_SEGMENTS_CHANGED,
    Segment,
    VacuumActivity,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from wyze_sdk.errors import WyzeApiError, WyzeClientError
from wyze_sdk.models.devices import (
    VacuumMapRoom,
    VacuumMode,
    VacuumSuctionLevel,
)
from wyze_sdk.models.devices.vacuums import VacuumSweepRecord

from custom_components.simple_wyze_vac.const import DOMAIN
from custom_components.simple_wyze_vac.coordinator import (
    WyzeVacuumCoordinator,
    WyzeVacuumData,
)
from custom_components.simple_wyze_vac.vacuum import FAN_SPEEDS, WyzeVacuum

from tests.common import (
    TEST_MAC,
    make_entry_data,
    make_map_summary,
    make_room,
    make_vacuum,
    patched_wyze_setup,
)


def _make_entity(
    hass: HomeAssistant,
    data: WyzeVacuumData | None = None,
    auth: MagicMock | None = None,
):
    """Build a vacuum entity wired to a coordinator holding ``data``.

    Returns ``(vacuum, coordinator, auth, entry)``.
    """
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(domain=DOMAIN, version=2, data=make_entry_data())
    entry.add_to_hass(hass)
    auth = auth if auth is not None else MagicMock()
    auth.async_recover = AsyncMock(return_value=None)
    coordinator = WyzeVacuumCoordinator(hass, entry, auth, None)
    if data is not None:
        coordinator.async_set_updated_data(data)
    vacuum = WyzeVacuum(coordinator, auth, make_vacuum())
    vacuum.hass = hass
    return vacuum, coordinator, auth, entry


def _data_with_map(
    rooms: list[VacuumMapRoom], is_current: bool = True
) -> WyzeVacuumData:
    """Return coordinator data whose current map has the given rooms."""
    return WyzeVacuumData(
        status={TEST_MAC: make_vacuum()},
        maps={TEST_MAC: [make_map_summary(rooms=rooms, is_current=is_current)]},
    )


# ----------------------------------------------------------------------
# State properties
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (VacuumMode.IDLE, VacuumActivity.DOCKED),
        (VacuumMode.SWEEPING, VacuumActivity.CLEANING),
        (VacuumMode.PAUSED, VacuumActivity.PAUSED),
        # Wyze never reported a mode: the SDK leaves the attribute unset
        # and the entity renders "unknown" instead of guessing.
        (None, None),
    ],
)
async def test_activity(
    hass: HomeAssistant, mode: VacuumMode | None, expected
) -> None:
    """The entity activity follows the vacuum mode from coordinator data."""
    vacuum = make_vacuum(mode=mode)
    entity, *_ = _make_entity(hass, WyzeVacuumData(status={TEST_MAC: vacuum}))
    assert entity.activity is expected


async def test_activity_without_data(hass: HomeAssistant) -> None:
    """Without coordinator data the activity is unknown."""
    entity, *_ = _make_entity(hass)
    assert entity.activity is None


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        (None, None),
        (VacuumSuctionLevel.QUIET, VacuumSuctionLevel.QUIET.describe()),
        (VacuumSuctionLevel.STRONG, VacuumSuctionLevel.STRONG.describe()),
    ],
)
async def test_fan_speed(hass: HomeAssistant, level, expected) -> None:
    """The fan speed reflects the last reported clean level."""
    vacuum = make_vacuum(clean_level=level)
    entity, *_ = _make_entity(hass, WyzeVacuumData(status={TEST_MAC: vacuum}))
    assert entity.fan_speed == expected


@pytest.mark.parametrize(("voltage", "expected"), [(85, 85), (None, None)])
async def test_battery_level(hass: HomeAssistant, voltage, expected) -> None:
    """Wyze reports battery percentage through the ``voltage`` property."""
    vacuum = make_vacuum(voltage=voltage)
    entity, *_ = _make_entity(hass, WyzeVacuumData(status={TEST_MAC: vacuum}))
    assert entity.battery_level == expected


async def test_extra_state_attributes(hass: HomeAssistant) -> None:
    """Last-clean record and maps end up in the state attributes."""
    vacuum = make_vacuum()

    record = VacuumSweepRecord(
        started=datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc),
        clean_time=32,
        clean_size=1147,  # raw API value; the SDK converts to sq.ft.
    )

    data = WyzeVacuumData(
        status={TEST_MAC: vacuum},
        maps={
            TEST_MAC: [
                make_map_summary(map_id=1, name="Main", is_current=True),
                make_map_summary(map_id=2, name="Upstairs", is_current=False),
            ]
        },
        last_clean={TEST_MAC: record},
    )
    entity, *_ = _make_entity(hass, data)

    attributes = entity.extra_state_attributes
    # Consumable life moved to dedicated sensor entities (test_sensor.py).
    assert "filter" not in attributes
    assert "main_brush" not in attributes
    assert "side_brush" not in attributes
    assert attributes["last_clean_size"] == 123
    assert attributes["last_clean_duration"] == 32
    assert attributes["last_cleaned"] == "2026-12-01T10:30:00+00:00"
    assert attributes["maps"] == [
        {"id": 1, "name": "Main", "current": True},
        {"id": 2, "name": "Upstairs", "current": False},
    ]


async def test_extra_state_attributes_without_data(hass: HomeAssistant) -> None:
    """No coordinator data means no attributes."""
    entity, *_ = _make_entity(hass)
    assert entity.extra_state_attributes == {}


# ----------------------------------------------------------------------
# Segments (room cleaning via HA areas)
# ----------------------------------------------------------------------


async def test_get_segments_from_current_map(hass: HomeAssistant) -> None:
    """Segments come from the rooms of the current map only."""
    current = [make_room(1, "Kitchen"), make_room(2, "Living Room")]
    other = [make_room(9, "Attic")]
    data = WyzeVacuumData(
        status={TEST_MAC: make_vacuum()},
        maps={
            TEST_MAC: [
                make_map_summary(map_id=2, name="Old", rooms=other, is_current=False),
                make_map_summary(map_id=1, name="Main", rooms=current, is_current=True),
            ]
        },
    )
    entity, *_ = _make_entity(hass, data)
    assert await entity.async_get_segments() == [
        Segment(id="1", name="Kitchen"),
        Segment(id="2", name="Living Room"),
    ]


async def test_get_segments_unnamed_room_fallback(hass: HomeAssistant) -> None:
    """Rooms without a name fall back to ``Room <id>``."""
    data = _data_with_map([make_room(7, None)])
    entity, *_ = _make_entity(hass, data)
    assert await entity.async_get_segments() == [Segment(id="7", name="Room 7")]


async def test_get_segments_without_map(hass: HomeAssistant) -> None:
    """No current map means no segments."""
    entity, *_ = _make_entity(hass, WyzeVacuumData(status={TEST_MAC: make_vacuum()}))
    assert await entity.async_get_segments() == []


# ----------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entity_method", "sdk_method"),
    [
        ("async_start", "clean"),
        ("async_pause", "pause"),
        # Wyze robots cannot halt in place: stop pauses so cleaning resumes.
        ("async_stop", "pause"),
        ("async_return_to_base", "dock"),
    ],
)
async def test_commands(hass: HomeAssistant, entity_method: str, sdk_method: str) -> None:
    """Each command calls the matching Wyze SDK method and refreshes."""
    entity, coordinator, auth, _ = _make_entity(
        hass, WyzeVacuumData(status={TEST_MAC: make_vacuum()})
    )
    coordinator.async_request_refresh = AsyncMock()

    await getattr(entity, entity_method)()

    getattr(auth.client.vacuums, sdk_method).assert_called_once_with(
        device_mac=TEST_MAC
    )
    coordinator.async_request_refresh.assert_awaited_once()


async def test_clean_segments(hass: HomeAssistant) -> None:
    """Cleaning selected segments maps segment ids onto room ids."""
    entity, coordinator, auth, _ = _make_entity(
        hass, WyzeVacuumData(status={TEST_MAC: make_vacuum()})
    )
    coordinator.async_request_refresh = AsyncMock()

    await entity.async_clean_segments(["1", "3"])

    auth.client.vacuums.sweep_rooms.assert_called_once_with(
        device_mac=TEST_MAC, room_ids=[1, 3]
    )
    coordinator.async_request_refresh.assert_awaited_once()


async def test_set_fan_speed(hass: HomeAssistant) -> None:
    """Setting a fan speed maps the description onto the SDK suction level."""
    entity, coordinator, auth, _ = _make_entity(
        hass, WyzeVacuumData(status={TEST_MAC: make_vacuum()})
    )
    coordinator.async_request_refresh = AsyncMock()

    await entity.async_set_fan_speed(FAN_SPEEDS[2])

    auth.client.vacuums.set_suction_level.assert_called_once_with(
        device_mac=TEST_MAC,
        device_model="JA_RO2",
        suction_level=VacuumSuctionLevel.STRONG,
    )
    coordinator.async_request_refresh.assert_awaited_once()


async def test_set_fan_speed_invalid(hass: HomeAssistant) -> None:
    """An unknown fan speed is rejected without touching the API."""
    entity, _, auth, _ = _make_entity(
        hass, WyzeVacuumData(status={TEST_MAC: make_vacuum()})
    )

    with pytest.raises(HomeAssistantError, match="Invalid fan speed"):
        await entity.async_set_fan_speed("Turbo")

    auth.client.vacuums.set_suction_level.assert_not_called()


async def test_set_fan_speed_unknown_status(hass: HomeAssistant) -> None:
    """Without a known vacuum status the fan speed cannot be set."""
    entity, _, auth, _ = _make_entity(hass)

    with pytest.raises(HomeAssistantError, match="status is unknown"):
        await entity.async_set_fan_speed(FAN_SPEEDS[0])

    auth.client.vacuums.set_suction_level.assert_not_called()


async def test_set_current_map(hass: HomeAssistant) -> None:
    """The set_current_map service call reaches the Wyze SDK."""
    entity, coordinator, auth, _ = _make_entity(
        hass, WyzeVacuumData(status={TEST_MAC: make_vacuum()})
    )
    coordinator.async_request_refresh = AsyncMock()

    await entity.async_set_current_map(4)

    auth.client.vacuums.set_current_map.assert_called_once_with(
        device_mac=TEST_MAC, map_id=4
    )
    coordinator.async_request_refresh.assert_awaited_once()


# ----------------------------------------------------------------------
# Runtime session recovery
# ----------------------------------------------------------------------


def _auth_error() -> WyzeApiError:
    """Return a WyzeApiError signalling an expired session."""
    return WyzeApiError("expired", {"code": "2001"})


async def test_command_recovers_after_auth_error(hass: HomeAssistant) -> None:
    """An expired session is recovered silently and the command retried."""
    entity, coordinator, auth, entry = _make_entity(
        hass, WyzeVacuumData(status={TEST_MAC: make_vacuum()})
    )
    coordinator.async_request_refresh = AsyncMock()
    auth.client.vacuums.clean.side_effect = [_auth_error(), None]
    auth.async_recover = AsyncMock(return_value=[make_vacuum()])
    entry.async_start_reauth = MagicMock()

    await entity.async_start()

    assert auth.client.vacuums.clean.call_count == 2
    auth.async_recover.assert_awaited_once()
    entry.async_start_reauth.assert_not_called()


async def test_command_recovery_failure_starts_reauth(hass: HomeAssistant) -> None:
    """When recovery fails, reauthentication starts and the command errors."""
    entity, _, auth, entry = _make_entity(
        hass, WyzeVacuumData(status={TEST_MAC: make_vacuum()})
    )
    auth.client.vacuums.clean.side_effect = _auth_error()
    auth.async_recover = AsyncMock(return_value=None)
    entry.async_start_reauth = MagicMock()

    with pytest.raises(HomeAssistantError, match="reauthentication"):
        await entity.async_start()

    auth.client.vacuums.clean.assert_called_once_with(device_mac=TEST_MAC)
    entry.async_start_reauth.assert_called_once_with(hass)


async def test_command_non_auth_error_propagates(hass: HomeAssistant) -> None:
    """Non-auth errors surface unchanged and do not trigger recovery."""
    entity, _, auth, entry = _make_entity(
        hass, WyzeVacuumData(status={TEST_MAC: make_vacuum()})
    )
    auth.client.vacuums.clean.side_effect = WyzeClientError("boom")
    entry.async_start_reauth = MagicMock()

    with pytest.raises(WyzeClientError):
        await entity.async_start()

    auth.async_recover.assert_not_awaited()
    entry.async_start_reauth.assert_not_called()


# ----------------------------------------------------------------------
# Segment-change repair issue
# ----------------------------------------------------------------------


def _entity_with_last_seen(
    hass: HomeAssistant, rooms: list[VacuumMapRoom]
):
    """Build an entity with a registry entry remembering the given rooms."""
    entity, *_ = _make_entity(hass, _data_with_map(rooms))
    entity.entity_id = "vacuum.wyze_vacuum"
    entity.registry_entry = MagicMock(
        id="test-registry-id",
        options={
            "vacuum": {
                "last_seen_segments": [
                    {"id": str(room.id), "name": room.name or f"Room {room.id}"}
                    for room in rooms
                ]
            }
        },
    )
    entity.async_write_ha_state = MagicMock()
    return entity


async def test_segments_change_creates_repair_issue(hass: HomeAssistant) -> None:
    """A room appearing since the last mapping raises a repair issue."""
    entity = _entity_with_last_seen(hass, [make_room(1, "Kitchen")])
    # The vacuum now reports an extra room.
    entity.coordinator.async_set_updated_data(
        _data_with_map([make_room(1, "Kitchen"), make_room(2, "Bedroom")])
    )

    entity._handle_coordinator_update()

    issues = ir.async_get(hass).issues
    assert len(issues) == 1
    issue = next(iter(issues.values()))
    assert issue.domain == "vacuum"
    assert issue.issue_id == f"{ISSUE_SEGMENTS_CHANGED}_test-registry-id"


async def test_segments_unchanged_no_issue(hass: HomeAssistant) -> None:
    """Matching segments do not raise a repair issue."""
    rooms = [make_room(1, "Kitchen")]
    entity = _entity_with_last_seen(hass, rooms)

    entity._handle_coordinator_update()

    assert ir.async_get(hass).issues == {}


async def test_no_last_seen_segments_no_issue(hass: HomeAssistant) -> None:
    """Without a saved area mapping there is nothing to compare against."""
    entity, *_ = _make_entity(hass, _data_with_map([make_room(1, "Kitchen")]))
    entity.entity_id = "vacuum.wyze_vacuum"
    entity.registry_entry = MagicMock(id="test-registry-id", options={})
    entity.async_write_ha_state = MagicMock()

    entity._handle_coordinator_update()

    assert ir.async_get(hass).issues == {}


async def test_no_registry_entry_no_crash(hass: HomeAssistant) -> None:
    """An entity outside the registry simply skips the segment check."""
    entity, *_ = _make_entity(hass, _data_with_map([make_room(1, "Kitchen")]))
    entity.async_write_ha_state = MagicMock()

    entity._handle_coordinator_update()

    assert ir.async_get(hass).issues == {}


# ----------------------------------------------------------------------
# End-to-end: platform setup + service calls
# ----------------------------------------------------------------------


async def test_services_end_to_end(hass: HomeAssistant) -> None:
    """Full setup plus vacuum/service calls drive the Wyze SDK correctly."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(domain=DOMAIN, version=2, data=make_entry_data())
    entry.add_to_hass(hass)

    vacuum = make_vacuum()
    update = AsyncMock(return_value=WyzeVacuumData(status={TEST_MAC: vacuum}))
    ssl_patch, connect_patch, update_patch = patched_wyze_setup(update=update)
    with ssl_patch, connect_patch, update_patch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    # The patched connect ladder never adopts a client; give the auth
    # manager a fake one. The patches are released above, so the refreshes
    # triggered by commands run the real coordinator update against it.
    auth = entry.runtime_data.auth
    client = MagicMock()
    client.vacuums.info.return_value = vacuum
    client.vacuums.get_maps.return_value = []
    auth._client = client

    registry = er.async_get(hass)
    entities = [
        entity
        for entity in registry.entities.values()
        if entity.config_entry_id == entry.entry_id
    ]
    # RegistryEntry.platform is the integration domain; the component
    # domain lives in the entity_id prefix.
    vacuum_entity = next(e for e in entities if e.entity_id.startswith("vacuum."))
    battery_entity = next(
        e for e in entities if e.unique_id == f"{TEST_MAC}_battery"
    )
    consumables = {
        e.unique_id
        for e in entities
        if e.entity_id.startswith("sensor.") and e.unique_id != f"{TEST_MAC}_battery"
    }
    assert consumables == {
        f"{TEST_MAC}_filter",
        f"{TEST_MAC}_main_brush",
        f"{TEST_MAC}_side_brush",
    }
    entity_id = vacuum_entity.entity_id

    # Count refresh requests; the coordinator debounces actual refreshes,
    # so the number of fetches is not predictable.
    coordinator = entry.runtime_data.coordinator
    real_request_refresh = coordinator.async_request_refresh
    refresh_requests = 0

    async def _counting_request_refresh() -> None:
        nonlocal refresh_requests
        refresh_requests += 1
        await real_request_refresh()

    coordinator.async_request_refresh = _counting_request_refresh

    # Initial state mirrors the docked, idle vacuum.
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == VacuumActivity.DOCKED
    assert hass.states.get(battery_entity.entity_id).state == "85"
    # The default fake never reports consumable usage: unknown, not a
    # fabricated full lifespan.
    filter_entity = next(e for e in entities if e.unique_id == f"{TEST_MAC}_filter")
    assert hass.states.get(filter_entity.entity_id).state == STATE_UNKNOWN

    await hass.services.async_call(
        "vacuum", "start", {"entity_id": entity_id}, blocking=True
    )
    client.vacuums.clean.assert_called_once_with(device_mac=TEST_MAC)

    await hass.services.async_call(
        "vacuum", "stop", {"entity_id": entity_id}, blocking=True
    )
    client.vacuums.pause.assert_called_once_with(device_mac=TEST_MAC)

    await hass.services.async_call(
        "vacuum", "return_to_base", {"entity_id": entity_id}, blocking=True
    )
    client.vacuums.dock.assert_called_once_with(device_mac=TEST_MAC)

    await hass.services.async_call(
        "vacuum",
        "set_fan_speed",
        {"entity_id": entity_id, "fan_speed": FAN_SPEEDS[2]},
        blocking=True,
    )
    client.vacuums.set_suction_level.assert_called_once_with(
        device_mac=TEST_MAC,
        device_model="JA_RO2",
        suction_level=VacuumSuctionLevel.STRONG,
    )

    await hass.services.async_call(
        DOMAIN,
        "set_current_map",
        {"entity_id": entity_id, "map_id": 2},
        blocking=True,
    )
    client.vacuums.set_current_map.assert_called_once_with(
        device_mac=TEST_MAC, map_id=2
    )

    # Every command requested a refresh after it completed.
    await hass.async_block_till_done()
    assert refresh_requests == 5