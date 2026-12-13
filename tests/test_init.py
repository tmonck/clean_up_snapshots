"""Tests of __init__.py"""

from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from aiohasupervisor import SupervisorError, SupervisorTimeoutError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError

from custom_components.clean_up_snapshots_service import (
    CleanUpSnapshots,
    async_setup,
    async_setup_entry,
)
from custom_components.clean_up_snapshots_service.const import (
    CONF_ATTR_NAME,
    DEFAULT_NUM,
    DOMAIN,
)
from tests.common import load_backups


@pytest.fixture
def supervisor_client():
    """Patch get_supervisor_client and return the mocked client."""
    client = MagicMock()
    client.backups.list = AsyncMock(return_value=load_backups())
    client.backups.remove_backup = AsyncMock(return_value=None)
    with patch(
        "custom_components.clean_up_snapshots_service.get_supervisor_client",
        return_value=client,
    ):
        yield client


def removed_slugs(client):
    return [c.args[0] for c in client.backups.remove_backup.await_args_list]


@pytest.mark.parametrize("config", [{}])
async def test_async_setup_always_returns_true(hass: HomeAssistant, config):
    """Test the async setup call"""
    result = await async_setup(hass, config)
    assert result is True


@pytest.mark.parametrize("return_value", [(True), (False)])
async def test_async_setup_entry(hass: HomeAssistant, return_value):
    is_hassio = MagicMock()
    is_hassio.return_value = return_value
    with patch("custom_components.clean_up_snapshots_service.is_hassio", is_hassio):
        entry = ConfigEntry(
            version=1,
            minor_version=0,
            source=None,
            domain=DOMAIN,
            title="",
            data={},
            subentries_data={},
            unique_id=None,
            discovery_keys=None,
            options={CONF_ATTR_NAME: 3},
        )
        result = await async_setup_entry(hass, entry)
    assert result is return_value


async def test_async_get_snapshots(hass: HomeAssistant, supervisor_client):
    thing = CleanUpSnapshots(hass, None)
    result = await thing.async_get_snapshots()
    supervisor_client.backups.list.assert_awaited_once()
    assert [b.slug for b in result] == [b.slug for b in load_backups()]


@pytest.mark.parametrize("error", [SupervisorError, SupervisorTimeoutError])
async def test_async_get_snapshots_logs_error_and_raises(
    hass: HomeAssistant, supervisor_client, caplog, error
):
    supervisor_client.backups.list.side_effect = error("boom")
    thing = CleanUpSnapshots(hass, None)
    with pytest.raises(HomeAssistantError, match="Error listing backups"):
        await thing.async_get_snapshots()
    assert "Error listing backups from Supervisor" in caplog.text


async def test_async_remove_snapshots_calls_api_for_stale_snapshots(
    hass: HomeAssistant, supervisor_client
):
    backups = load_backups()[0:3]
    thing = CleanUpSnapshots(hass, None)
    await thing.async_remove_snapshots(backups)
    assert removed_slugs(supervisor_client) == [b.slug for b in backups]


@pytest.mark.parametrize("error", [SupervisorError, SupervisorTimeoutError])
async def test_async_remove_snapshots_logs_error_and_raises(
    hass: HomeAssistant, supervisor_client, caplog, error
):
    backups = load_backups()[0:2]
    supervisor_client.backups.remove_backup.side_effect = error("boom")
    thing = CleanUpSnapshots(hass, {})
    with pytest.raises(HomeAssistantError, match=backups[0].slug):
        await thing.async_remove_snapshots(backups)
    # Stops at the first failure.
    assert supervisor_client.backups.remove_backup.await_count == 1
    assert f"Error removing backup {backups[0].slug}" in caplog.text


async def test_async_handle_clean_up_call(hass: HomeAssistant, supervisor_client):
    thing = CleanUpSnapshots(hass, {})
    await thing.async_handle_clean_up(
        ServiceCall(hass, DOMAIN, "clean_up", {CONF_ATTR_NAME: 3})
    )
    # Fixture has 7 backups, oldest first; the 4 oldest are removed.
    assert sorted(removed_slugs(supervisor_client)) == [
        "skuwe800",
        "skuwe801",
        "skuwe802",
        "skuwe803",
    ]


async def test_async_handle_clean_up_call_uses_configured_value(
    hass: HomeAssistant, supervisor_client
):
    thing = CleanUpSnapshots(hass, {CONF_ATTR_NAME: 5})
    await thing.async_handle_clean_up(ServiceCall(hass, DOMAIN, "clean_up"))
    assert sorted(removed_slugs(supervisor_client)) == ["skuwe800", "skuwe801"]


async def test_async_handle_clean_up_call_zero_does_nothing(
    hass: HomeAssistant, supervisor_client, caplog
):
    thing = CleanUpSnapshots(hass, {})
    await thing.async_handle_clean_up(
        ServiceCall(hass, DOMAIN, "clean_up", {CONF_ATTR_NAME: DEFAULT_NUM})
    )
    supervisor_client.backups.list.assert_not_awaited()
    supervisor_client.backups.remove_backup.assert_not_awaited()
    assert "Number of snapshots to keep was zero" in caplog.text


async def test_async_handle_clean_up_call_no_backups(
    hass: HomeAssistant, supervisor_client, caplog
):
    caplog.set_level("INFO")
    supervisor_client.backups.list.return_value = []
    thing = CleanUpSnapshots(hass, {})
    await thing.async_handle_clean_up(
        ServiceCall(hass, DOMAIN, "clean_up", {CONF_ATTR_NAME: 3})
    )
    supervisor_client.backups.remove_backup.assert_not_awaited()
    assert "No snapshots found" in caplog.text


async def test_async_handle_clean_up_call_below_count(
    hass: HomeAssistant, supervisor_client, caplog
):
    caplog.set_level("INFO")
    thing = CleanUpSnapshots(hass, {})
    await thing.async_handle_clean_up(
        ServiceCall(hass, DOMAIN, "clean_up", {CONF_ATTR_NAME: 7})
    )
    supervisor_client.backups.remove_backup.assert_not_awaited()
    assert "Backup count below the desired count" in caplog.text


async def test_async_handle_clean_up_call_handles_naive_and_offset_dates(
    hass: HomeAssistant, supervisor_client
):
    # 800 is naive (treated as UTC), 801 has a -01:00 offset, 802 is UTC.
    supervisor_client.backups.list.return_value = load_backups(
        "invalid_date_backups.json"
    )
    thing = CleanUpSnapshots(hass, {})
    await thing.async_handle_clean_up(
        ServiceCall(hass, DOMAIN, "clean_up", {CONF_ATTR_NAME: 1})
    )
    assert removed_slugs(supervisor_client) == ["skuwe801", "skuwe800"]
