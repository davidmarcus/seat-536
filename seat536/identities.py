"""AI identities. Each has its own folder in values/ with identity.json and one file per
values version. Each identity's verdicts live in data/weeks/<week>/<identity>/."""
from __future__ import annotations

import json
from pathlib import Path

from . import config


def _version_key(path: Path) -> list[int]:
    return [int(x) for x in path.stem.split(".")]


def ids() -> list[str]:
    """Every identity, the default first."""
    found = sorted(p.parent.name for p in config.VALUES_DIR.glob("*/identity.json"))
    return sorted(found, key=lambda i: i != config.DEFAULT_IDENTITY)


def load(identity: str) -> dict:
    """An identity with its current values and every past version, oldest first."""
    folder = config.VALUES_DIR / identity
    meta = json.loads((folder / "identity.json").read_text())
    versions = {}
    for p in sorted((p for p in folder.glob("*.json") if p.name != "identity.json"), key=_version_key):
        v = json.loads(p.read_text())
        versions[v["version"]] = v
    meta["versions"] = versions
    meta["values"] = versions[meta["current_version"]]
    return meta


def current_values(identity: str = "") -> dict:
    return load(identity or config.DEFAULT_IDENTITY)["values"]
