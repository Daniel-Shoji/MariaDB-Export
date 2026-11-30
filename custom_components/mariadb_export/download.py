"""Download page that saves an export on the device opening it."""

from __future__ import annotations

import logging
import shutil
import tempfile
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .connection import resolve_connection
from .const import (
    CONF_DEFAULT_FORMAT,
    CONF_DEFAULT_LIMIT,
    CONF_STATEMENT_TIMEOUT,
    DEFAULT_FORMAT,
    DEFAULT_LIMIT,
    DEFAULT_OPTIONS,
    DEFAULT_STATEMENT_TIMEOUT,
    DOMAIN,
    MAX_LIMIT,
    MAX_STATEMENT_TIMEOUT,
)
from .exporter.models import (
    Dataset,
    ExportError,
    ExportFormat,
    ExportRequest,
    UnsafePath,
)
from .exporter.paths import download_page_path
from .exporter.requests import RequestError, build_request
from .exporter.session import MariaDBSession
from .recorder_url import recorder_database_url
from .types import MariaDBConfigEntry

_LOGGER = logging.getLogger(__name__)
DATA_DOWNLOAD_VIEW = f"{DOMAIN}_download_view"
_CONTENT_TYPES = {
    "csv": "text/csv; charset=utf-8",
    "json": "application/json; charset=utf-8",
    "jsonl": "application/x-ndjson; charset=utf-8",
}


def async_register_download_view(hass: HomeAssistant) -> None:
    """Register the download page once for this Home Assistant process."""

    if hass.data.get(DATA_DOWNLOAD_VIEW):
        return
    hass.http.register_view(ExportDownloadView())
    hass.data[DATA_DOWNLOAD_VIEW] = True


class ExportDownloadView(HomeAssistantView):
    """A form whose result is a file saved by the browser."""

    url = "/api/mariadb_export/{entry_id}"
    name = "api:mariadb_export:download"
    requires_auth = True

    async def get(self, request: web.Request, entry_id: str) -> web.Response:
        """Show the download form."""

        hass: HomeAssistant = request.app["hass"]
        entry = _loaded_entry(hass, entry_id)
        if entry is None:
            return web.Response(status=404, text="MariaDB Export is not ready.")
        return _page(entry, _options(entry))

    async def post(self, request: web.Request, entry_id: str) -> web.Response:
        """Build the export and send it to the browser."""

        hass: HomeAssistant = request.app["hass"]
        entry = _loaded_entry(hass, entry_id)
        if entry is None:
            return web.Response(status=404, text="MariaDB Export is not ready.")
        options = _options(entry)
        if entry.runtime_data.busy:
            return _page(
                entry,
                options,
                error="A download is already running for this database.",
                status=409,
            )
        try:
            form = await request.post()
        except (ValueError, TypeError) as err:
            raise web.HTTPBadRequest(text="The form could not be read.") from err
        try:
            export_request = _request_from_form(form, options)
        except RequestError as err:
            return _page(entry, options, error=str(err), status=400)
        directory = Path(tempfile.mkdtemp(prefix="mariadb-export-"))
        entry.runtime_data.busy = True
        entry.runtime_data.status.mark_running(export_request.dataset.value)
        try:
            config = resolve_connection(entry.data, recorder_database_url(hass))
            raw_timeout = options.get(CONF_STATEMENT_TIMEOUT, DEFAULT_STATEMENT_TIMEOUT)
            timeout = min(max(int(raw_timeout), 0), MAX_STATEMENT_TIMEOUT)
            result = await hass.async_add_executor_job(
                _run_export,
                config,
                export_request,
                directory,
                timeout,
            )
        except RequestError as err:
            shutil.rmtree(directory, ignore_errors=True)
            entry.runtime_data.status.mark_error(str(err), finished_at=_now())
            return _page(entry, options, error=str(err), status=400)
        except ExportError as err:
            shutil.rmtree(directory, ignore_errors=True)
            entry.runtime_data.status.mark_error(str(err), finished_at=_now())
            return _page(entry, options, error=str(err), status=400)
        except Exception as err:
            shutil.rmtree(directory, ignore_errors=True)
            _LOGGER.exception("MariaDB export failed")
            entry.runtime_data.status.mark_error("Export failed.", finished_at=_now())
            raise web.HTTPInternalServerError(text="Export failed.") from err
        finally:
            entry.runtime_data.busy = False
        filename = result.path.name
        entry.runtime_data.status.mark_success(
            rows=result.rows,
            dataset=result.dataset,
            export_format=result.export_format,
            file=filename,
            truncated=result.truncated,
            warnings=result.warnings,
            last_id=result.last_id,
            last_time=result.last_time,
            download_url=download_page_path(entry.entry_id),
            finished_at=_now(),
        )
        _LOGGER.info(
            "Sent %s %s rows as %s",
            result.rows,
            result.dataset,
            filename,
        )
        return _DownloadResponse(
            result.path,
            directory,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Content-Type": _CONTENT_TYPES.get(
                    result.export_format, "application/octet-stream"
                ),
                "X-MariaDB-Export-Rows": str(result.rows),
                "X-MariaDB-Export-Truncated": "true" if result.truncated else "false",
                "X-MariaDB-Export-Last-Id": ""
                if result.last_id is None
                else str(result.last_id),
                "X-MariaDB-Export-Last-Time": result.last_time or "",
            },
        )


class _DownloadResponse(web.FileResponse):
    """Send one temporary export, then delete its folder."""

    def __init__(self, path: Path, directory: Path, **kwargs: Any) -> None:
        self._directory = directory
        super().__init__(path, **kwargs)

    async def prepare(self, request: web.Request) -> Any:
        """Send the file and remove the temporary folder afterwards."""

        try:
            return await super().prepare(request)
        finally:
            shutil.rmtree(self._directory, ignore_errors=True)


def _run_export(
    config: Any, request: ExportRequest, directory: Path, timeout: int
) -> Any:
    """Run the blocking export on the executor thread."""

    return MariaDBSession(config).export(
        request,
        directory,
        statement_timeout=timeout,
    )


def _loaded_entry(hass: HomeAssistant, entry_id: str) -> MariaDBConfigEntry | None:
    try:
        download_page_path(entry_id)
    except UnsafePath:
        return None
    entry = hass.config_entries.async_get_entry(entry_id)
    if (
        entry is None
        or entry.domain != DOMAIN
        or entry.state is not ConfigEntryState.LOADED
    ):
        return None
    return entry


def _options(entry: MariaDBConfigEntry) -> dict[str, Any]:
    return {**DEFAULT_OPTIONS, **entry.options}


def _request_from_form(form: Any, options: dict[str, Any]) -> ExportRequest:
    def text(name: str) -> str:
        value = form.get(name, "")
        return "" if value is None else str(value).strip()

    try:
        limit = int(text("limit")) if text("limit") else None
        after_id = int(text("after_id")) if text("after_id") else None
    except ValueError as err:
        raise RequestError("Enter whole numbers for the limit and resume id.") from err
    return build_request(
        dataset=text("dataset") or Dataset.STATES.value,
        export_format=text("format") or None,
        default_format=str(options.get(CONF_DEFAULT_FORMAT, DEFAULT_FORMAT)),
        start=_parse_time(text("start")),
        end=_parse_time(text("end")),
        entity_ids=text("entity_id"),
        event_types=text("event_type"),
        statistic_ids=text("statistic_id"),
        query=text("query") or None,
        limit=limit,
        default_limit=int(options.get(CONF_DEFAULT_LIMIT, DEFAULT_LIMIT)),
        max_limit=MAX_LIMIT,
        include_attributes=form.get("include_attributes") is not None,
        include_context=form.get("include_context") is not None,
        changed_only=form.get("changed_only") is not None,
        after_time=_parse_time(text("after_time")),
        after_id=after_id,
        filename=text("filename") or None,
        now=datetime.now(UTC),
    )


def _parse_time(value: str) -> datetime | None:
    if not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as err:
        raise RequestError("Enter times as UTC, such as 2026-01-01T00:00.") from err
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _page(
    entry: MariaDBConfigEntry,
    options: dict[str, Any],
    *,
    error: str | None = None,
    status: int = 200,
) -> web.Response:
    format_default = escape(str(options.get(CONF_DEFAULT_FORMAT, DEFAULT_FORMAT)))
    limit_default = escape(str(options.get(CONF_DEFAULT_LIMIT, DEFAULT_LIMIT)))
    datasets = "\n".join(
        f'<option value="{escape(item.value)}">{escape(item.value)}</option>'
        for item in Dataset
    )
    chosen_format = str(options.get(CONF_DEFAULT_FORMAT, DEFAULT_FORMAT))
    format_lines: list[str] = []
    for item in ExportFormat:
        selected = " selected" if item.value == chosen_format else ""
        label = escape(item.value)
        format_lines.append(f'<option value="{label}"{selected}>{label}</option>')
    formats = "\n".join(format_lines)
    message = ""
    if error:
        message = f'<p class="error">{escape(error)}</p>'
    elif entry.runtime_data.status.truncated:
        message = (
            "<p>The last download was cut off. Use the same times again, and set "
            "Resume after time and Resume after id from the Last export sensor.</p>"
        )
    title = escape(entry.title)
    lines = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8" />',
        '<meta name="viewport" content="width=device-width, initial-scale=1" />',
        "<title>Download MariaDB export</title>",
        "<style>",
        "body { margin: 0; font-family: system-ui, sans-serif;",
        "background: #f4faf8; color: #12211f; }",
        "main { max-width: 40rem; margin: 0 auto; padding: 1.5rem 1rem 3rem; }",
        "h1 { font-size: 1.4rem; }",
        "form { display: grid; gap: 0.75rem; background: white;",
        "border: 1px solid #d5e4e0; border-radius: 1rem; padding: 1rem; }",
        "label { display: grid; gap: 0.25rem; font-size: 0.92rem; }",
        "input, select, textarea { font: inherit; padding: 0.4rem 0.5rem; }",
        "button { font: inherit; background: #0f766e; color: white;",
        "border: 0; border-radius: 0.6rem; padding: 0.7rem 1rem; }",
        ".error { background: #fee2e2; padding: 0.6rem 0.75rem;",
        "border-radius: 0.5rem; }",
        ".check { display: flex; gap: 0.5rem; align-items: center; }",
        "</style>",
        "</head>",
        "<body><main>",
        f"<h1>Download {title}</h1>",
        "<p>The file is saved by this browser onto this device.",
        "Home Assistant does not keep a copy in the config folder.",
        "Times are UTC. Leave both times empty for a recent window.</p>",
        message,
        '<form method="post">',
        "<label>Dataset",
        f'<select name="dataset" required>{datasets}</select>',
        "</label>",
        "<label>Format",
        f'<select name="format">{formats}</select>',
        "</label>",
        "<label>Start, UTC",
        '<input name="start" placeholder="2026-01-01T00:00:00Z" />',
        "</label>",
        "<label>End, UTC",
        '<input name="end" placeholder="2026-02-01T00:00:00Z" />',
        "</label>",
        "<label>Entities",
        '<input name="entity_id" placeholder="sensor.kitchen" />',
        "</label>",
        "<label>Event types",
        '<input name="event_type" placeholder="automation_triggered" />',
        "</label>",
        '<label>Statistic ids <input name="statistic_id" /></label>',
        "<label>Row limit",
        f'<input name="limit" type="number" min="1" max="{MAX_LIMIT}"',
        f'value="{limit_default}" /></label>',
        '<label class="check">',
        '<input name="changed_only" type="checkbox" /> State changes only',
        "</label>",
        '<label class="check">',
        '<input name="include_attributes" type="checkbox" checked />',
        "Include attributes</label>",
        '<label class="check">',
        '<input name="include_context" type="checkbox" />',
        "Include context ids</label>",
        "<label>Custom SQL",
        '<textarea name="query" rows="4"',
        'placeholder="Used only for the custom dataset"></textarea>',
        "</label>",
        "<label>File name",
        '<input name="filename" placeholder="Optional" />',
        "</label>",
        "<label>Resume after time, UTC",
        '<input name="after_time" placeholder="2026-01-01T12:00:00Z" />',
        "</label>",
        "<label>Resume after id",
        '<input name="after_id" type="number" min="0" />',
        "</label>",
        '<button type="submit">Download to this device</button>',
        "</form>",
        f"<p>Default format is {format_default}.",
        "If the sensor says truncated, use the resume fields.</p>",
        "</main></body></html>",
    ]
    return web.Response(status=status, text="\n".join(lines), content_type="text/html")


def _now() -> str:
    return datetime.now(UTC).isoformat()
