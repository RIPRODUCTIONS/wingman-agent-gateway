"""The package, the registry entry and the README must agree, or publishing half-succeeds."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_registry_entry_matches_the_package():
    entry = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    toml = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    name = re.search(r'^name = "([^"]+)"', toml, re.MULTILINE).group(1)
    version = re.search(r'^version = "([^"]+)"', toml, re.MULTILINE).group(1)
    package = entry["packages"][0]
    assert (package["identifier"], package["version"]) == (name, version)
    assert entry["version"] == version
    assert len(entry["description"]) <= 100  # registry limit
    # The registry proves we own the PyPI package by finding this line in its README.
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"<!-- mcp-name: {entry['name']} -->" in readme


def test_registry_entry_names_only_settings_the_server_reads():
    entry = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    source = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "src").rglob("*.py"))
    for var in entry["packages"][0]["environmentVariables"]:
        assert var["name"] in source, var["name"]
