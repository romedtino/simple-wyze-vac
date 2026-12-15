"""Shared helpers for simple_wyze_vac tests."""

from unittest.mock import AsyncMock, patch

from wyze_sdk.models.devices import (
    Vacuum,
    VacuumMapRoom,
    VacuumMode,
    VacuumSuctionLevel,
)
from wyze_sdk.models.devices.vacuums import VacuumMapSummary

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


def make_vacuum(
    mac: str = TEST_MAC,
    nickname: str = "Wyze Vacuum",
    model: str = "JA_RO2",
    mode: VacuumMode | None = VacuumMode.IDLE,
    voltage: int | None = 85,
    clean_level: VacuumSuctionLevel | None = None,
    filter: float | None = None,
    main_brush: float | None = None,
    side_brush: float | None = None,
) -> Vacuum:
    """Return a real wyze_sdk Vacuum built from wire-format values.

    The fakes are real SDK objects on purpose. The integration reads
    ``vacuum.product.model`` (there is no ``vacuum.model``), and the SDK
    silently yields unset attributes when handed an enum where it expects
    a raw integer code — so enums are converted to their first wire code
    here. ``mode=None`` simulates Wyze never reporting a mode, which
    makes the SDK raise AttributeError on ``.mode`` (the integration
    guards with getattr).
    """
    kwargs: dict = {
        "mac": mac,
        "nickname": nickname,
        "product_model": model,
    }
    if mode is not None:
        kwargs["mode"] = mode.codes[0]
    if voltage is not None:
        # Wyze's battery pid is spelled "battary" in the SDK.
        kwargs["battary"] = voltage
    if clean_level is not None:
        kwargs["clean_level"] = clean_level.code
    if filter is not None:
        kwargs["filter"] = filter
    if main_brush is not None:
        kwargs["main_brush"] = main_brush
    if side_brush is not None:
        kwargs["side_brush"] = side_brush
    return Vacuum(**kwargs)


def make_room(room_id: int, name: str | None) -> VacuumMapRoom:
    """Return a real VacuumMapRoom."""
    return VacuumMapRoom(id=room_id, name=name)


def make_map_summary(
    map_id: int = 1,
    name: str = "Main",
    rooms: list[VacuumMapRoom] | None = None,
    is_current: bool = True,
    img_url: str | None = None,
) -> VacuumMapSummary:
    """Return a real VacuumMapSummary.

    Rooms travel through ``room_info_list`` exactly as the Wyze API
    delivers them. Note that the real object reports ``rooms is None``
    for an empty or missing room list; the integration guards with
    ``or []``.
    """
    room_info_list = (
        [{"room_id": room.id, "room_name": room.name} for room in rooms]
        if rooms
        else None
    )
    return VacuumMapSummary(
        map_id=map_id,
        user_map_name=name,
        current_map=is_current,
        img_url=img_url,
        room_info_list=room_info_list,
    )
