"""The repository layout HACS and hassfest expect."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import yaml

from version import MANIFEST_VERSION, VERSION, display_version

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "mariadb_export"


def test_hacs_repository_layout() -> None:
    """One integration lives under custom_components, with HACS metadata."""

    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    manifest = json.loads((COMPONENT / "manifest.json").read_text(encoding="utf-8"))
    strings = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
    english = json.loads(
        (COMPONENT / "translations" / "en.json").read_text(encoding="utf-8")
    )
    assert hacs["name"] == "MariaDB Export"
    assert manifest["domain"] == "mariadb_export"
    assert manifest["config_flow"] is True
    assert manifest["version"]
    assert manifest["documentation"].startswith("https://")
    assert manifest["issue_tracker"].startswith("https://")
    assert manifest["codeowners"] == ["@Daniel-Shoji"]
    assert "PyMySQL" in "".join(manifest["requirements"])
    assert (COMPONENT / "__init__.py").is_file()
    assert (COMPONENT / "config_flow.py").is_file()
    assert not (COMPONENT / "services.yaml").exists()
    assert strings["entity"]["sensor"]["last_export"]["state"]["success"] == "Success"
    manual = english["config"]["step"]["manual"]
    assert manual["data"]["host"] == "Host"
    assert "core-mariadb" in manual["data_description"]["host"]
    assert "3306" in manual["data_description"]["port"]
    assert "homeassistant" in manual["data_description"]["database"]
    assert english["config"]["error"]["not_mariadb"]
    assert (
        english["config"]["step"]["user"]["menu_options"]["manual"]
        == "Enter a MariaDB connection"
    )
    names = {
        path.name
        for path in (ROOT / "custom_components").iterdir()
        if path.name != "__pycache__" and not path.name.startswith(".")
    }
    assert names == {"mariadb_export"}


def test_version_is_vx_y() -> None:
    """People see Vx.y, while the manifest keeps the packaging form x.y.0."""

    manifest = json.loads((COMPONENT / "manifest.json").read_text(encoding="utf-8"))
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    bug = yaml.safe_load(
        (ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml").read_text(
            encoding="utf-8"
        )
    )
    placeholders = [
        item.get("attributes", {}).get("placeholder")
        for item in bug["body"]
        if item.get("attributes", {}).get("label") == "MariaDB Export version"
    ]

    assert VERSION == "V2.0"
    assert manifest["version"] == MANIFEST_VERSION == "2.0.0"
    assert pyproject["project"]["version"] == MANIFEST_VERSION
    assert placeholders == [VERSION]
    assert display_version(None) == VERSION
    assert display_version("0") == VERSION
    assert display_version("2.0.0") == "V2.0"
    assert display_version("v1.4") == "V1.4"
    assert display_version("1.2.3") == "V1.2"
    assert display_version("1.2.3-beta") == VERSION


def test_brand_icon_is_a_png() -> None:
    """HACS and a manual copy of the integration both have the same icon."""

    root_icon = (ROOT / "icon.png").read_bytes()
    component_icon = (COMPONENT / "icon.png").read_bytes()
    assert root_icon.startswith(b"\x89PNG\r\n\x1a\n")
    assert root_icon == component_icon
