"""Shared helpers for simple_wyze_vac tests."""

from unittest.mock import AsyncMock, MagicMock, patch

from wyze_sdk.models.devices import VacuumMode, VacuumSuctionLevel

from custom_components.simple_wyze_vac.coordinator import WyzeVacuumData

TEST_USERNAME = "user@example.com"
TEST_PASSWORD = "hunter2"
TEST_KEY_ID = "key-id"
TEST_API_KEY = "api-key"

TEST_ENTRY_DATA = {
    "username": TEST_USERNAME,
    "password": TEST_PASSWORD,
    "key_id": TEST_KEY_ID,
    "api_key": TEST_API_KEY,
}

TEST_MAC = "JA_RO2_ABCDEF123456"


def make_entry_data(**overrides) -> dict:
    """Return a copy of the test entry data with optional overrides."""
    data = dict(TEST_ENTRY_DATA)
    data.update(overrides)
    return data


def patched_wyze_setup(*, connect=None, update=None):
    """Patch out the SSL workaround, Wyze login and the API polling.

    Returns a tuple of patch context managers to be used together in a
    ``with`` statement. ``connect`` replaces the WyzeAuth connect ladder;
    ``update`` replaces the coordinator's data fetch.
    """
    return (
        patch("custom_components.simple_wyze_vac._patch_wyze_sdk_ssl"),
        patch(
            "custom_components.simple_wyze_vac.auth.WyzeAuth.async_connect",
            new=connect or AsyncMock(return_value=[make_vacuum()]),
        ),
        patch(
            "custom_components.simple_wyze_vac.coordinator.WyzeVacuumCoordinator._async_update_data",
            new=update
            or AsyncMock(
                return_value=WyzeVacuumData(
                    status={TEST_MAC: make_vacuum()},
                )
            ),
        ),
    )

TEST_MAC = "JA_RO2_ABCDEF123456"


def make_vacuum(
    mac: str = TEST_MAC,
    nickname: str = "Wyze Vacuum",
    model: str = "JA_RO2",
    mode: VacuumMode = VacuumMode.IDLE,
    voltage: int | None = 85,
) -> MagicMock:
    """Return a fake wyze_sdk Vacuum with the attributes we use."""
    vacuum = MagicMock()
    vacuum.mac = mac
    vacuum.nickname = nickname
    vacuum.model = model
    vacuum.mode = mode
    vacuum.voltage = voltage

    supplies = MagicMock()
    supplies.filter = None
    supplies.main_brush = None
    supplies.side_brush = None
    vacuum.supplies = supplies
    return vacuum


def make_room(room_id: int, name: str) -> MagicMock:
    """Return a fake VacuumMapRoom."""
    room = MagicMock()
    room.id = room_id
    room.name = name
    return room


def make_map_summary(
    map_id: int = 1,
    name: str = "Main",
    rooms: list | None = None,
    is_current: bool = True,
    img_url: str = "",
) -> MagicMock:
    """Return a fake VacuumMapSummary."""
    summary = MagicMock()
    summary.id = map_id
    summary.name = name
    summary.rooms = rooms if rooms is not None else []
    summary.is_current = is_current
    summary.img_url = img_url
    return summary


def make_suction_level(code: int) -> VacuumSuctionLevel:
    """Return the VacuumSuctionLevel for a Wyze clean-level code."""
    for level in VacuumSuctionLevel:
        if level.code == code:
            return level
    raise ValueError(f"No suction level for code {code}")
