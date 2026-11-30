"""MariaDB Export for Home Assistant."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.loader import async_get_integration

from .connection import RecorderUnavailable, resolve_connection
from .const import DOMAIN, PLATFORMS, SERVICE_EXPORT
from .download import async_register_download_view
from .exporter.models import ExportError, InvalidAuth
from .exporter.session import ping_database
from .exporter.status import ExportStatus
from .recorder_url import recorder_database_url
from .types import DomainData, MariaDBConfigEntry, RuntimeData
from .version import display_version


async def async_setup_entry(hass: HomeAssistant, entry: MariaDBConfigEntry) -> bool:
    """Connect to MariaDB and register the download page."""

    config = _connection_for_entry(hass, entry)
    try:
        version = await hass.async_add_executor_job(ping_database, config)
    except InvalidAuth as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except ExportError as err:
        raise ConfigEntryNotReady(str(err)) from err
    integration = await async_get_integration(hass, DOMAIN)
    status = ExportStatus()
    status.server_version = version
    entry.runtime_data = RuntimeData(
        status=status, version=display_version(integration.version)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    domain = hass.data.setdefault(DOMAIN, DomainData())
    domain.entries += 1
    async_register_download_view(hass)
    if hass.services.has_service(DOMAIN, SERVICE_EXPORT):
        hass.services.async_remove(DOMAIN, SERVICE_EXPORT)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MariaDBConfigEntry) -> bool:
    """Unload one database."""

    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unloaded:
        return False
    domain: DomainData = hass.data[DOMAIN]
    domain.entries -= 1
    if domain.entries <= 0:
        if hass.services.has_service(DOMAIN, SERVICE_EXPORT):
            hass.services.async_remove(DOMAIN, SERVICE_EXPORT)
        hass.data.pop(DOMAIN, None)
    return True


def _connection_for_entry(hass: HomeAssistant, entry: MariaDBConfigEntry) -> Any:
    try:
        return resolve_connection(entry.data, recorder_database_url(hass))
    except RecorderUnavailable as err:
        raise ConfigEntryNotReady(str(err)) from err
    except ExportError as err:
        raise ConfigEntryError(str(err)) from err
