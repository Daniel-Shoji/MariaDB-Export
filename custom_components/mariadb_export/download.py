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
from homeassistant.helpers.http import KEY_AUTHENTICATED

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
_LOGIN_MESSAGE = "Log in to Home Assistant at this same address, then reload this page."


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
    # A browser visit does not send the Home Assistant token, so the form
    # loads first. The download itself still requires that token.
    requires_auth = False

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
        if not request.get(KEY_AUTHENTICATED, False):
            return _json_error(_LOGIN_MESSAGE, 401)
        entry = _loaded_entry(hass, entry_id)
        if entry is None:
            return _json_error("MariaDB Export is not ready.", 404)
        options = _options(entry)
        if entry.runtime_data.busy:
            return _json_error("A download is already running for this database.", 409)
        try:
            form = await request.post()
        except (ValueError, TypeError):
            return _json_error("The form could not be read.", 400)
        try:
            export_request = _request_from_form(form, options)
        except RequestError as err:
            return _json_error(str(err), 400)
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
            return _json_error(str(err), 400)
        except ExportError as err:
            shutil.rmtree(directory, ignore_errors=True)
            entry.runtime_data.status.mark_error(str(err), finished_at=_now())
            return _json_error(str(err), 400)
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            _LOGGER.exception("MariaDB export failed")
            entry.runtime_data.status.mark_error("Export failed.", finished_at=_now())
            return _json_error("Export failed.", 500)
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


def _json_error(message: str, status: int) -> web.Response:
    """Return an error the download page can show."""

    return web.json_response({"error": message}, status=status)


def _browser_script() -> list[str]:
    """Send the Home Assistant login stored for this exact address."""

    return [
        "const message = document.querySelector('#message');",
        "const button = document.querySelector('button');",
        "const idleLabel = button.textContent;",
        "function show(text, failed) {",
        "  message.textContent = text;",
        "  message.className = failed ? 'error' : '';",
        "}",
        "function readTokens() {",
        "  try {",
        "    return JSON.parse(localStorage.getItem('hassTokens') || 'null');",
        "  } catch (err) {",
        "    return null;",
        "  }",
        "}",
        "async function accessToken(saved) {",
        "  if (!saved || !saved.access_token) return null;",
        "  if (!saved.expires || saved.expires > Date.now() + 60000) {",
        "    return saved.access_token;",
        "  }",
        "  const body = new URLSearchParams();",
        "  body.set('grant_type', 'refresh_token');",
        "  body.set('refresh_token', saved.refresh_token || '');",
        "  body.set('client_id', saved.clientId || location.origin);",
        "  const response = await fetch('/auth/token', {",
        "    method: 'POST',",
        "    headers: {",
        "      'Content-Type': 'application/x-www-form-urlencoded',",
        "    },",
        "    body,",
        "  });",
        "  if (!response.ok) return saved.access_token;",
        "  const data = await response.json();",
        "  saved.access_token = data.access_token;",
        "  saved.expires = Date.now() + data.expires_in * 1000;",
        "  localStorage.setItem('hassTokens', JSON.stringify(saved));",
        "  return saved.access_token;",
        "}",
        "function fileName(response) {",
        "  const header = response.headers.get('Content-Disposition') || '';",
        '  const match = /filename="([^"]+)"/.exec(header);',
        "  return match ? match[1] : 'export.csv';",
        "}",
        "document.querySelector('form').addEventListener('submit', async (event) => {",
        "  event.preventDefault();",
        "  const token = await accessToken(readTokens());",
        "  if (!token) {",
        "    show(",
        "      'Log in to Home Assistant at this same address, then reload.',",
        "      true",
        "    );",
        "    return;",
        "  }",
        "  button.disabled = true;",
        "  button.textContent = 'Preparing the file…';",
        "  try {",
        "    const response = await fetch(location.pathname, {",
        "      method: 'POST',",
        "      headers: { Authorization: 'Bearer ' + token },",
        "      body: new FormData(event.target),",
        "    });",
        "    if (!response.ok) {",
        "      let text = 'Download failed.';",
        "      const payload = await response.json().catch(() => null);",
        "      if (payload && payload.error) text = payload.error;",
        "      show(text, true);",
        "      return;",
        "    }",
        "    const blob = await response.blob();",
        "    const link = document.createElement('a');",
        "    const name = fileName(response);",
        "    link.href = URL.createObjectURL(blob);",
        "    link.download = name;",
        "    link.click();",
        "    setTimeout(() => URL.revokeObjectURL(link.href), 1500);",
        "    const cut = response.headers.get('X-MariaDB-Export-Truncated');",
        "    if (cut === 'true') {",
        "      show(",
        "        'This file was cut off. Resume from the Last export sensor.',",
        "        true",
        "      );",
        "    } else {",
        "      show('Saved ' + name + ' on this device.', false);",
        "    }",
        "  } catch (err) {",
        "    show('Download failed.', true);",
        "  } finally {",
        "    button.disabled = false;",
        "    button.textContent = idleLabel;",
        "  }",
        "});",
    ]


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
    message_class = "error" if error else ""
    message_text = ""
    if error:
        message_text = escape(error)
    elif entry.runtime_data.status.truncated:
        message_text = (
            "The last download was cut off. Use the same times again, and set "
            "Resume after time and Resume after id from the Last export sensor."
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
        "Home Assistant does not keep a copy in the config folder.</p>",
        "<p>Use the same address you use to log in.",
        "A login on localhost does not count for another hostname.",
        "Times are UTC. Leave both times empty for a recent window.</p>",
        f'<p id="message" class="{message_class}">{message_text}</p>',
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
        "<script>",
        *_browser_script(),
        "</script>",
        '<noscript><p class="error">',
        "This page needs JavaScript to use your Home Assistant login.",
        "</p></noscript>",
        "</main></body></html>",
    ]
    return web.Response(status=status, text="\n".join(lines), content_type="text/html")


def _now() -> str:
    return datetime.now(UTC).isoformat()
