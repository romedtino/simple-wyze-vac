"""Tests for integration setup, teardown and auth handling."""

from datetime import timedelta
from unittest.mock import AsyncMock

import requests

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.simple_wyze_vac.const import DOMAIN

from tests.common import TEST_ENTRY_DATA, TEST_MAC, patched_wyze_setup


async def test_setup_creates_entities_on_one_device(hass: HomeAssistant) -> None:
    """A successful setup creates vacuum, sensor and camera on one device."""
    entry = MockConfigEntry(domain=DOMAIN, version=2, data=dict(TEST_ENTRY_DATA))
    entry.add_to_hass(hass)

    ssl_patch, connect_patch, update_patch = patched_wyze_setup()
    with ssl_patch, connect_patch, update_patch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is not None
    assert entry.runtime_data.coordinator is not None
    assert entry.runtime_data.coordinator.data is not None

    entity_registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    assert {entity.unique_id for entity in entities} == {
        TEST_MAC,
        f"{TEST_MAC}_battery",
        f"{TEST_MAC}_filter",
        f"{TEST_MAC}_main_brush",
        f"{TEST_MAC}_side_brush",
        f"{TEST_MAC}_map",
    }

    # All entities share the vacuum's device (issue #101).
    device_registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert len(devices) == 1
    assert devices[0].identifiers == {(DOMAIN, TEST_MAC)}
    # Every registered entity is attached to that single device.
    assert {entity.device_id for entity in entities} == {devices[0].id}


async def test_setup_uses_polling_options(hass: HomeAssistant) -> None:
    """The coordinator polls on the configured interval when enabled."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data=dict(TEST_ENTRY_DATA),
        options={"poll": True, "scan_interval": "02:30:00"},
    )
    entry.add_to_hass(hass)

    ssl_patch, connect_patch, update_patch = patched_wyze_setup()
    with ssl_patch, connect_patch, update_patch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert (
        entry.runtime_data.coordinator.update_interval
        == timedelta(hours=2, minutes=30)
    )

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_without_polling_has_no_interval(hass: HomeAssistant) -> None:
    """Without the polling option the coordinator never schedules updates."""
    entry = MockConfigEntry(domain=DOMAIN, version=2, data=dict(TEST_ENTRY_DATA))
    entry.add_to_hass(hass)

    ssl_patch, connect_patch, update_patch = patched_wyze_setup()
    with ssl_patch, connect_patch, update_patch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.runtime_data.coordinator.update_interval is None


async def test_setup_network_failure_retries(hass: HomeAssistant) -> None:
    """An unreachable Wyze API results in a setup retry, not an error."""
    entry = MockConfigEntry(domain=DOMAIN, version=2, data=dict(TEST_ENTRY_DATA))
    entry.add_to_hass(hass)

    ssl_patch, connect_patch, update_patch = patched_wyze_setup(
        connect=AsyncMock(side_effect=requests.ConnectionError("no route to host"))
    )
    with ssl_patch, connect_patch, update_patch:
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_auth_failure_starts_reauth(hass: HomeAssistant) -> None:
    """A rejected Wyze login starts the reauthentication flow."""
    from homeassistant.exceptions import ConfigEntryAuthFailed

    entry = MockConfigEntry(domain=DOMAIN, version=2, data=dict(TEST_ENTRY_DATA))
    entry.add_to_hass(hass)

    ssl_patch, connect_patch, update_patch = patched_wyze_setup(
        connect=AsyncMock(side_effect=ConfigEntryAuthFailed("bad credentials"))
    )
    with ssl_patch, connect_patch, update_patch:
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    flows = [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["handler"] == DOMAIN
    ]
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"


async def test_setup_polls_faster_while_cleaning(hass: HomeAssistant) -> None:
    """With polling on, a cleaning vacuum switches to the active interval."""
    from wyze_sdk.models.devices import VacuumMode

    from custom_components.simple_wyze_vac.coordinator import WyzeVacuumData
    from tests.common import make_vacuum

    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data=dict(TEST_ENTRY_DATA),
        options={
            "poll": True,
            "scan_interval": "04:00:00",
            "active_scan_interval": "00:02:00",
        },
    )
    entry.add_to_hass(hass)

    cleaning = AsyncMock(
        return_value=WyzeVacuumData(
            status={TEST_MAC: make_vacuum(mode=VacuumMode.CLEANING)}
        )
    )
    ssl_patch, connect_patch, update_patch = patched_wyze_setup(update=cleaning)
    with ssl_patch, connect_patch, update_patch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coordinator = entry.runtime_data.coordinator
        assert coordinator.update_interval == timedelta(minutes=2)

        cleaning.return_value = WyzeVacuumData(
            status={TEST_MAC: make_vacuum(mode=VacuumMode.IDLE)}
        )
        await coordinator.async_refresh()
        assert coordinator.update_interval == timedelta(hours=4)


async def test_setup_removes_stale_devices(hass: HomeAssistant) -> None:
    """Devices this entry no longer creates are dropped on setup."""
    entry = MockConfigEntry(domain=DOMAIN, version=2, data=dict(TEST_ENTRY_DATA))
    entry.add_to_hass(hass)

    device_registry = dr.async_get(hass)
    stale = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "Wyze Vacuum_battery")},
        name="Wyze Vacuum_battery",
    )

    ssl_patch, connect_patch, update_patch = patched_wyze_setup()
    with ssl_patch, connect_patch, update_patch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert device_registry.async_get(stale.id) is None
    devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    assert [d.identifiers for d in devices] == [{(DOMAIN, TEST_MAC)}]


async def test_remove_config_entry_device(hass: HomeAssistant) -> None:
    """The UI may delete a stale device but not a vacuum still on the account."""
    from custom_components.simple_wyze_vac import async_remove_config_entry_device

    entry = MockConfigEntry(domain=DOMAIN, version=2, data=dict(TEST_ENTRY_DATA))
    entry.add_to_hass(hass)

    ssl_patch, connect_patch, update_patch = patched_wyze_setup()
    with ssl_patch, connect_patch, update_patch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    (vacuum,) = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    other = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "gone")}
    )
    assert not await async_remove_config_entry_device(hass, entry, vacuum)
    assert await async_remove_config_entry_device(hass, entry, other)
