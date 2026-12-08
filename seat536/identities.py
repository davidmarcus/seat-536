"""AI voters ("identities") and the shared value catalog.

values/catalog.json lists every value (an outcome goal) any voter can weight. Each voter has
its own folder in values/ with identity.json and one file per values version; a version gives
the voter's weights over the catalog. From 2026.5 on, weights add up to a fixed budget and a
version names values only by id (the name and question come from the catalog). Older
versions carry their own names and questions. Verdicts live in data/weeks/<week>/<identity>/."""
from __future__ import annotations

import json
from pathlib import Path

from . import config

CATALOG_PATH = config.VALUES_DIR / "catalog.json"


def _version_key(path: Path) -> list[int]:
    return [int(x) for x in path.stem.split(".")]


def catalog() -> dict:
    cat = json.loads(CATALOG_PATH.read_text())
    cat["by_id"] = {v["id"]: v for v in cat["values"]}
    return cat


def ids() -> list[str]:
    """Every identity, the default first."""
    found = sorted(p.parent.name for p in config.VALUES_DIR.glob("*/identity.json"))
    return sorted(found, key=lambda i: i != config.DEFAULT_IDENTITY)


def _merge_catalog(v: dict, cat: dict) -> dict:
    for c in v["criteria"]:
        entry = cat["by_id"].get(c["id"])
        if entry:
            c.setdefault("name", entry["name"])
            c.setdefault("question", entry["question"])
    return v


def load(identity: str) -> dict:
    """An identity with its current values and every past version, oldest first."""
    folder = config.VALUES_DIR / identity
    meta = json.loads((folder / "identity.json").read_text())
    cat = catalog()
    versions = {}
    for p in sorted((p for p in folder.glob("*.json") if p.name != "identity.json"), key=_version_key):
        v = _merge_catalog(json.loads(p.read_text()), cat)
        versions[v["version"]] = v
    meta["versions"] = versions
    meta["values"] = versions[meta["current_version"]]
    return meta


def current_values(identity: str = "") -> dict:
    return load(identity or config.DEFAULT_IDENTITY)["values"]


def is_two_pass(values: dict) -> bool:
    """Values versions scored with the two-pass method (shared effects, weights on a budget)."""
    return "budget" in values


def scored_value_ids(all_identities: list[dict]) -> list[str]:
    """Catalog values that pass 1 must score: every value some voter currently weights."""
    cat = catalog()
    wanted = {c["id"] for ident in all_identities if is_two_pass(ident["values"])
              for c in ident["values"]["criteria"] if c["weight"] > 0}
    return [v["id"] for v in cat["values"] if v["id"] in wanted]
