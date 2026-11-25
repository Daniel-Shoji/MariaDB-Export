"""Authenticated download of an export file to the user's computer."""

from __future__ import annotations

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .connection import export_directory
from .const import CONF_BROWSER_DOWNLOAD, CONF_EXPORT_DIR, DEFAULT_OPTIONS, DOMAIN
from .exporter.models import UnsafePath
from .exporter.paths import download_file
from .types import MariaDBConfigEntry

DATA_DOWNLOAD_VIEW = f"{DOMAIN}_download_view"


def async_register_download_view(hass: HomeAssistant) -> None:
    """Register the download route once for this Home Assistant process."""

    if hass.data.get(DATA_DOWNLOAD_VIEW):
        return
    hass.http.register_view(ExportDownloadView())
    hass.data[DATA_DOWNLOAD_VIEW] = True


class ExportDownloadView(HomeAssistantView):
    """Send one export file as a browser download."""

    url = "/api/mariadb_export/{entry_id}/{filename}"
    name = "api:mariadb_export:download"
    requires_auth = True

    async def get(
        self, request: web.Request, entry_id: str, filename: str
    ) -> web.Response:
        """Return the file when the caller is logged in and download is on."""

        hass: HomeAssistant = request.app["hass"]
        entry = _loaded_entry(hass, entry_id)
        if entry is None or not _download_enabled(entry):
            return web.Response(status=404)
        options = {**DEFAULT_OPTIONS, **entry.options}
        try:
            directory = export_directory(hass, str(options[CONF_EXPORT_DIR]))
            path = download_file(directory, filename)
        except (OSError, UnsafePath):
            return web.Response(status=404)
        if not path.is_file():
            return web.Response(status=404)
        return web.FileResponse(
            path,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="{path.name}"',
            },
        )


def _loaded_entry(hass: HomeAssistant, entry_id: str) -> MariaDBConfigEntry | None:
    entry = hass.config_entries.async_get_entry(entry_id)
    if (
        entry is None
        or entry.domain != DOMAIN
        or entry.state is not ConfigEntryState.LOADED
    ):
        return None
    return entry


def _download_enabled(entry: MariaDBConfigEntry) -> bool:
    options = {**DEFAULT_OPTIONS, **entry.options}
    return bool(options.get(CONF_BROWSER_DOWNLOAD, True))
