"""Tests of __init__.py"""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohasupervisor import (
    SupervisorAuthenticationError,
    SupervisorBadRequestError,
    SupervisorConnectionError,
    SupervisorError,
    SupervisorForbiddenError,
    SupervisorResponseError,
    SupervisorServiceUnavailableError,
    SupervisorTimeoutError,
)
from aiohasupervisor.exceptions import BackupRestoreUnknownError
from aiohasupervisor.models.base import Response, ResultType
from homeassistant.components.hassio.handler import HassioAPIError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from mashumaro.exceptions import InvalidFieldValue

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


@pytest.mark.parametrize(
    "error", [SupervisorAuthenticationError, SupervisorForbiddenError, SupervisorError]
)
async def test_async_get_snapshots_non_json_error_is_client_error(
    hass: HomeAssistant, supervisor_client, error
):
    # No message: Supervisor's error body was not JSON.
    supervisor_client.backups.list.side_effect = error()
    thing = CleanUpSnapshots(hass, None)
    with pytest.raises(HassioAPIError, match="Client error on calling GET /backups"):
        await thing.async_get_snapshots()


@pytest.mark.parametrize(
    "error, error_message, log_message",
    [
        (
            SupervisorTimeoutError,
            "Client timeout on GET /backups",
            "timeout error on GET /backups",
        ),
        (
            SupervisorConnectionError,
            "Client error on calling GET /backups",
            "Client error on calling GET /backups",
        ),
        (
            SupervisorResponseError,
            "Client error on calling GET /backups",
            "Client error on calling GET /backups",
        ),
        (
            SupervisorBadRequestError,
            "Unknown exception thrown when calling GET /backups",
            "Unknown exception thrown when calling GET /backups",
        ),
        (
            KeyError,
            "Unknown exception thrown when calling GET /backups",
            "Unknown exception thrown when calling GET /backups",
        ),
    ],
)
async def test_async_get_snapshots_logs_error_and_raises(
    hass: HomeAssistant, supervisor_client, caplog, error, error_message, log_message
):
    supervisor_client.backups.list.side_effect = error("boom")
    thing = CleanUpSnapshots(hass, None)
    with pytest.raises(HassioAPIError, match=error_message):
        await thing.async_get_snapshots()
    assert log_message in caplog.text


async def test_async_remove_snapshots_calls_api_for_stale_snapshots(
    hass: HomeAssistant, supervisor_client
):
    backups = load_backups()[0:3]
    thing = CleanUpSnapshots(hass, None)
    await thing.async_remove_snapshots(backups)
    assert removed_slugs(supervisor_client) == [b.slug for b in backups]


@pytest.mark.parametrize(
    "rejection",
    [
        SupervisorBadRequestError("nope"),
        SupervisorServiceUnavailableError("busy"),
        SupervisorError("generic json error"),
        BackupRestoreUnknownError(),
        # JSON body with a non-"ok", non-"error" result, e.g. {"result": "failed"}
        InvalidFieldValue("result", ResultType, "failed", Response),
    ],
)
async def test_async_remove_snapshots_warns_and_continues_when_rejected(
    hass: HomeAssistant, supervisor_client, caplog, rejection
):
    # Supervisor answered with a JSON error body: warn and carry on, like master.
    backups = load_backups()[0:3]
    supervisor_client.backups.remove_backup.side_effect = [rejection, None, None]
    thing = CleanUpSnapshots(hass, {})
    await thing.async_remove_snapshots(backups)
    assert removed_slugs(supervisor_client) == [b.slug for b in backups]
    assert f"Failed to delete snapshot {backups[0].slug}" in caplog.text


@pytest.mark.parametrize(
    "error, error_message, log_message",
    [
        (
            SupervisorTimeoutError("boom"),
            "Client timeout on DELETE /backups",
            "timeout error on DELETE /backups",
        ),
        (
            SupervisorConnectionError("boom"),
            "Client error on calling DELETE /backups",
            "Client error on calling DELETE /backups",
        ),
        (
            SupervisorResponseError("boom"),
            "Client error on calling DELETE /backups",
            "Client error on calling DELETE /backups",
        ),
        (
            SupervisorAuthenticationError(),
            "Client error on calling DELETE /backups",
            "Client error on calling DELETE /backups",
        ),
        (
            SupervisorForbiddenError(),
            "Client error on calling DELETE /backups",
            "Client error on calling DELETE /backups",
        ),
        (
            SupervisorError(),
            "Client error on calling DELETE /backups",
            "Client error on calling DELETE /backups",
        ),
        (
            KeyError("boom"),
            "Unknown exception thrown when calling DELETE /backups",
            "Unknown exception thrown when calling DELETE /backups",
        ),
    ],
)
async def test_async_remove_snapshots_logs_error_and_raises(
    hass: HomeAssistant, supervisor_client, caplog, error, error_message, log_message
):
    backups = load_backups()[0:2]
    supervisor_client.backups.remove_backup.side_effect = error
    thing = CleanUpSnapshots(hass, {})
    with pytest.raises(HassioAPIError, match=error_message):
        await thing.async_remove_snapshots(backups)
    # Stops at the first failure.
    assert supervisor_client.backups.remove_backup.await_count == 1
    assert log_message in caplog.text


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


async def test_async_handle_clean_up_call_empty_list(
    hass: HomeAssistant, supervisor_client, caplog
):
    caplog.set_level("INFO")
    supervisor_client.backups.list.return_value = []
    thing = CleanUpSnapshots(hass, {})
    await thing.async_handle_clean_up(
        ServiceCall(hass, DOMAIN, "clean_up", {CONF_ATTR_NAME: 3})
    )
    supervisor_client.backups.remove_backup.assert_not_awaited()
    assert "Backup count below the desired count" in caplog.text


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


async def test_async_handle_clean_up_call_adjusts_date_if_tz_missing(
    hass: HomeAssistant, supervisor_client
):
    supervisor_client.backups.list.return_value = load_backups(
        "invalid_date_backups.json"
    )
    thing = CleanUpSnapshots(hass, {})
    await thing.async_handle_clean_up(
        ServiceCall(hass, DOMAIN, "clean_up", {CONF_ATTR_NAME: 1})
    )
    assert removed_slugs(supervisor_client) == ["skuwe801", "skuwe800"]


async def test_async_handle_clean_up_call_none_logs_no_snapshots(
    hass: HomeAssistant, supervisor_client, caplog
):
    caplog.set_level("INFO")
    supervisor_client.backups.list.return_value = None
    thing = CleanUpSnapshots(hass, {})
    await thing.async_handle_clean_up(
        ServiceCall(hass, DOMAIN, "clean_up", {CONF_ATTR_NAME: 3})
    )
    supervisor_client.backups.remove_backup.assert_not_awaited()
    assert "No snapshots found" in caplog.text


async def test_async_handle_clean_up_call_ignores_offsets_like_before(
    hass: HomeAssistant, supervisor_client
):
    # Matches the pre-migration behaviour: a non-UTC offset is dropped and the
    # wall-clock time is treated as UTC. "east" is really 2020-09-03T04:00Z
    # (newer than "utc"), but is sorted as 2020-09-02T23:00Z, so it is removed.
    supervisor_client.backups.list.return_value = [
        SimpleNamespace(
            slug="east", date=datetime.fromisoformat("2020-09-02T23:00:00-05:00")
        ),
        SimpleNamespace(
            slug="utc", date=datetime.fromisoformat("2020-09-03T01:00:00+00:00")
        ),
    ]
    thing = CleanUpSnapshots(hass, {})
    await thing.async_handle_clean_up(
        ServiceCall(hass, DOMAIN, "clean_up", {CONF_ATTR_NAME: 1})
    )
    assert removed_slugs(supervisor_client) == ["east"]


async def test_is_api_error_response_without_error_key_attribute(
    hass: HomeAssistant, supervisor_client
):
    """Older aiohasupervisor (HA 2025.1) has no error_key attribute."""

    class OldStyleError(SupervisorError):
        def __getattribute__(self, name):
            if name == "error_key":
                raise AttributeError(name)
            return super().__getattribute__(name)

    backups = load_backups()[0:2]
    supervisor_client.backups.remove_backup.side_effect = [
        OldStyleError("json error"),
        OldStyleError(),
    ]
    thing = CleanUpSnapshots(hass, {})
    with pytest.raises(HassioAPIError, match="Client error on calling DELETE"):
        await thing.async_remove_snapshots(backups)
    assert supervisor_client.backups.remove_backup.await_count == 2
