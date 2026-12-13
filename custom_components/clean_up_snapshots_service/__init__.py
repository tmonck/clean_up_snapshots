"""
Support for automating the deletion of snapshots.
"""

import logging
from datetime import timedelta, timezone

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from aiohasupervisor import (
    SupervisorConnectionError,
    SupervisorError,
    SupervisorResponseError,
    SupervisorTimeoutError,
)
from homeassistant.components.hassio import get_supervisor_client
from homeassistant.components.hassio.handler import HassioAPIError
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.hassio import is_hassio
from homeassistant.helpers.typing import ConfigType
from mashumaro.exceptions import InvalidFieldValue

from .const import CONF_ATTR_NAME, DEFAULT_NUM, DOMAIN

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = vol.Schema(
    vol.All(
        cv.deprecated(DOMAIN),
        {
            DOMAIN: vol.Schema(
                {
                    vol.Optional(CONF_ATTR_NAME, default=DEFAULT_NUM): int,
                }
            ),
        },
    ),
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType):
    if DOMAIN in config:
        conf = config.get(DOMAIN, {})
        num_to_keep = conf.get(CONF_ATTR_NAME, DEFAULT_NUM)
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_IMPORT},
                data={CONF_ATTR_NAME: num_to_keep},
            )
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    # check for supervisor
    if not is_hassio(hass):
        _LOGGER.error("You must be running Supervisor for this integration to work.")
        return False

    options = {CONF_ATTR_NAME: entry.data.get(CONF_ATTR_NAME, DEFAULT_NUM)}

    cleanup_snapshots = CleanUpSnapshots(hass, options)

    hass.services.async_register(
        DOMAIN, "clean_up", cleanup_snapshots.async_handle_clean_up
    )

    return True


def _sort_key(backup):
    """Sort key matching the pre-migration behaviour.

    Dates that are not UTC have their tzinfo replaced with UTC (the wall-clock
    time is kept and any offset is ignored), as the old dateutil code did.
    """
    if backup.date.utcoffset() != timedelta(0):
        _LOGGER.info(
            "Naive DateTime found for snapshot %s, setting to UTC...", backup.slug
        )
    return backup.date.replace(tzinfo=timezone.utc)


def _is_api_error_response(err):
    """Return True if Supervisor sent a JSON error body.

    The pre-migration code read every response as JSON: a JSON error was
    handled as an API error, while a non-JSON body (e.g. a plain-text 401)
    raised an aiohttp ClientError. aiohasupervisor only sets a message or a
    keyed subclass when the error body was JSON, so use that to tell them apart.
    Supervisor always includes a message in its JSON errors, so a JSON error
    without one cannot occur in practice. error_key only exists in
    aiohasupervisor >= 0.3.x, hence getattr.
    """
    return getattr(err, "error_key", None) is not None or bool(err.args)


class CleanUpSnapshots:
    def __init__(self, hass, options):
        self._hass = hass
        self._options = options

    async def async_get_snapshots(self):
        _LOGGER.info("Calling get snapshots")
        try:
            return await get_supervisor_client(self._hass).backups.list()
        except SupervisorTimeoutError:
            _LOGGER.error("Client timeout error on GET /backups", exc_info=True)
            raise HassioAPIError("Client timeout on GET /backups")
        except (SupervisorConnectionError, SupervisorResponseError) as err:
            _LOGGER.error("Client error on calling GET /backups", exc_info=True)
            raise HassioAPIError("Client error on calling GET /backups %s" % err)
        except SupervisorError as err:
            if _is_api_error_response(err):
                _LOGGER.error(
                    "Unknown exception thrown when calling GET /backups ",
                    exc_info=True,
                )
                raise HassioAPIError(
                    "Unknown exception thrown when calling GET /backups %s" % err
                )
            _LOGGER.error("Client error on calling GET /backups", exc_info=True)
            raise HassioAPIError("Client error on calling GET /backups %s" % err)
        except Exception as err:
            _LOGGER.error(
                "Unknown exception thrown when calling GET /backups ", exc_info=True
            )
            raise HassioAPIError(
                "Unknown exception thrown when calling GET /backups %s" % err
            )

    async def async_remove_snapshots(self, stale_snapshots):
        for snapshot in stale_snapshots:
            _LOGGER.info("Attempting to remove snapshot: slug=%s", snapshot.slug)

            # call hassio API deletion
            try:
                client = get_supervisor_client(self._hass)
                await client.backups.remove_backup(snapshot.slug)
                _LOGGER.info("Deleted snapshot %s", snapshot.slug)
            except SupervisorTimeoutError:
                _LOGGER.error("Client timeout error on DELETE /backups", exc_info=True)
                raise HassioAPIError(
                    "Client timeout on DELETE /backups/%s" % snapshot.slug
                )
            except SupervisorError as err:
                if not isinstance(
                    err, (SupervisorConnectionError, SupervisorResponseError)
                ) and _is_api_error_response(err):
                    # Supervisor answered with a JSON error: log and carry on.
                    _LOGGER.warning(
                        "Failed to delete snapshot %s: %s", snapshot.slug, str(err)
                    )
                    continue
                _LOGGER.error("Client error on calling DELETE /backups", exc_info=True)
                raise HassioAPIError(
                    "Client error on calling DELETE /backups/%s %s"
                    % (snapshot.slug, err)
                )
            except InvalidFieldValue as err:
                # JSON error body with an unexpected "result" value: master
                # treated any non-"ok" result as a failed delete and carried on.
                _LOGGER.warning(
                    "Failed to delete snapshot %s: %s", snapshot.slug, str(err)
                )
            except Exception as err:
                _LOGGER.error(
                    "Unknown exception thrown when calling DELETE /backups/%s"
                    % snapshot.slug,
                    exc_info=True,
                )
                raise HassioAPIError(
                    "Unknown exception thrown when calling DELETE /backups/%s %s"
                    % (snapshot.slug, err)
                )

    async def async_handle_clean_up(self, call):
        # Allow the service call override the configuration.
        num_to_keep = call.data.get(
            CONF_ATTR_NAME, self._options.get(CONF_ATTR_NAME, DEFAULT_NUM)
        )
        _LOGGER.info("Number of snapshots we are going to keep: %s", str(num_to_keep))

        if num_to_keep == 0:
            _LOGGER.info(
                "Number of snapshots to keep was zero which is default so no snapshots will be removed"
            )
            return

        snapshots = await self.async_get_snapshots()
        _LOGGER.debug("Snapshots: %s", snapshots)

        # filter the snapshots
        if snapshots is not None:
            if len(snapshots) <= num_to_keep:
                _LOGGER.info("Backup count below the desired count %d" % num_to_keep)
                return
            snapshots = sorted(snapshots, key=_sort_key, reverse=True)
            stale_snapshots = snapshots[num_to_keep:]
            _LOGGER.debug("Stale Snapshots: %s" % stale_snapshots)
            await self.async_remove_snapshots(stale_snapshots)
        else:
            _LOGGER.info("No snapshots found.")
