"""The packaged version of MariaDB Export.

Keep this identical to ``manifest.json`` and ``pyproject.toml``.
"""

from __future__ import annotations

import re

VERSION = "1.0.2"

_EXACT = re.compile(r"^\d+\.\d+\.\d+$")


def display_version(raw: str | None) -> str:
    """Return a major.minor.patch version for the device page.

    A leading ``v`` is removed. Anything else, including a missing version,
    falls back to the packaged version so the device never shows ``0``.
    """

    if raw is None:
        return VERSION
    text = raw.strip()
    if text[:1] in {"v", "V"}:
        text = text[1:]
    if _EXACT.fullmatch(text):
        return text
    return VERSION
