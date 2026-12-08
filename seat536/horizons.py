"""One-time supplement: add a time horizon to each effect of pass-1 records made before pass 1
asked for one. Reads only the stored, published analysis (not the bill text), changes nothing
in it except adding "horizon" to each effect, and records the call in the effects file."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from . import config, effects

PROMPT_PATH = config.ROOT / "prompts" / "horizons.md"


def schema(ids: list[str]) -> dict:
    return {"type": "object", "properties": {"horizons": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "string", "enum": ids},
                       "horizon": {"type": "string", "enum": effects.HORIZONS}},
        "required": ["id", "horizon"], "additionalProperties": False}}},
        "required": ["horizons"], "additionalProperties": False}


def content(fx: dict, catalog: dict) -> list[dict]:
    a = fx["analysis"]
    lines = [f"Bill: {fx['legis_num']}", f"Summary: {a['summary']}", "", "What the bill does:"]
    lines += [f"- {p['description']}" for p in a.get("key_provisions", [])]
    lines += ["", "Effects found:"]
    for e in a["effects"]:
        name = catalog["by_id"].get(e["id"], {"name": e["id"]})["name"]
        lines.append(f"- {e['id']} ({name}): {e['direction']}, {e['size']}. {e['headline']} "
                     f"{e['reasoning']} Evidence: {e['evidence']}")
    return [{"type": "text", "text": "\n".join(lines)}]


def needs(fx: dict | None) -> bool:
    return bool(fx) and fx.get("status") == "published" and any(
        "horizon" not in e for e in fx["analysis"].get("effects", []))


def add(client, fx: dict, catalog: dict) -> float:
    """Tag fx in place. Returns the cost. Leaves fx unchanged if the answer doesn't fit."""
    ids = [e["id"] for e in fx["analysis"]["effects"]]
    system = PROMPT_PATH.read_text()
    msg = effects.call_model(client, system, schema(ids), content(fx, catalog))
    cost = effects.cost_usd(msg.usage)
    raw = "".join(b.text for b in msg.content if b.type == "text")
    try:
        got = {h["id"]: h["horizon"] for h in json.loads(raw)["horizons"]}
    except (json.JSONDecodeError, KeyError, TypeError):
        return cost
    if msg.stop_reason != "end_turn" or sorted(got) != sorted(ids):
        return cost
    for e in fx["analysis"]["effects"]:
        e["horizon"] = got[e["id"]]
    fx.setdefault("supplements", []).append({
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "what": "Added a time horizon to each effect, from the stored analysis only; nothing else changed.",
        "model": msg.model, "prompt_sha256": hashlib.sha256(PROMPT_PATH.read_bytes()).hexdigest(),
        "system_prompt": system, "raw_output": raw, "cost_usd": round(cost, 4)})
    return cost
