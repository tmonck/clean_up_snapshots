"""
Support for automating the deletion of snapshots.
"""

import logging
from datetime import timezone

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from aiohasupervisor import SupervisorError
from homeassistant.components.hassio import get_supervisor_client
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.hassio import is_hassio
from homeassistant.helpers.typing import ConfigType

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


def _backup_date(backup):
    """Return the backup date, treating naive datetimes as UTC."""
    if backup.date.tzinfo is None:
        _LOGGER.info(
            "Naive DateTime found for snapshot %s, treating as UTC", backup.slug
        )
        return backup.date.replace(tzinfo=timezone.utc)
    return backup.date


class CleanUpSnapshots:
    def __init__(self, hass, options):
        self._hass = hass
        self._options = options

    async def async_get_snapshots(self):
        _LOGGER.info("Calling get snapshots")
        try:
            return await get_supervisor_client(self._hass).backups.list()
        except SupervisorError as err:
            _LOGGER.error("Error listing backups from Supervisor", exc_info=True)
            raise HomeAssistantError(
                "Error listing backups from Supervisor: %s" % err
            ) from err

    async def async_remove_snapshots(self, stale_snapshots):
        client = get_supervisor_client(self._hass)
        for snapshot in stale_snapshots:
            _LOGGER.info("Attempting to remove snapshot: slug=%s", snapshot.slug)
            try:
                await client.backups.remove_backup(snapshot.slug)
            except SupervisorError as err:
                _LOGGER.error(
                    "Error removing backup %s from Supervisor",
                    snapshot.slug,
                    exc_info=True,
                )
                raise HomeAssistantError(
                    "Error removing backup %s from Supervisor: %s"
                    % (snapshot.slug, err)
                ) from err
            _LOGGER.info("Deleted snapshot %s", snapshot.slug)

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

        if not snapshots:
            _LOGGER.info("No snapshots found.")
            return
        if len(snapshots) <= num_to_keep:
            _LOGGER.info("Backup count below the desired count %d" % num_to_keep)
            return

        snapshots = sorted(snapshots, key=_backup_date, reverse=True)
        stale_snapshots = snapshots[num_to_keep:]
        _LOGGER.debug("Stale Snapshots: %s" % stale_snapshots)
        await self.async_remove_snapshots(stale_snapshots)
