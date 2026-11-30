"""Versions for MariaDB Export.

People see ``Vx.y``: ``x`` is the main version and ``y`` counts updates to it.
Home Assistant and Python packaging reject that form, so ``manifest.json`` and
``pyproject.toml`` store the same release as ``x.y.0``.
"""

from __future__ import annotations

import re

VERSION = "V2.0"
MANIFEST_VERSION = "2.0.0"

_PARTS = re.compile(r"^(\d+)\.(\d+)(?:\.\d+)?$")


def display_version(raw: str | None) -> str:
    """Return ``Vx.y`` for a packaged version.

    A leading ``v`` is kept as ``V``. A three-part version drops the last
    number. Anything else falls back to the current display version.
    """

    if raw is None:
        return VERSION
    text = raw.strip()
    if text[:1] in {"v", "V"}:
        text = text[1:]
    match = _PARTS.fullmatch(text)
    if match is None:
        return VERSION
    return f"V{int(match.group(1))}.{int(match.group(2))}"
