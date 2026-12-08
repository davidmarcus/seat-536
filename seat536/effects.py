"""Pass 1: ask Claude what one bill does to every value in the shared catalog, then check its work.

This is the only step that uses the model. It runs once per version of a bill's text, for every
voter at once, and is stored in data/effects/ keyed by a hash of the text. Pass 2
(seat536/scoring.py) turns these effects into each voter's verdict with plain arithmetic.
"""
from __future__ import annotations

import hashlib

from . import checks, config

PROMPT_PATH = config.ROOT / "prompts" / "effects.md"
DIRECTIONS = ["improves", "worsens", "mixed"]
HORIZONS = ["near", "medium", "long"]
SIZES = {"small": 1, "moderate": 3, "large": 10, "major": 30}


def prompt_sha256() -> str:
    return hashlib.sha256(PROMPT_PATH.read_bytes()).hexdigest()


def render_system_prompt(catalog: dict, value_ids: list[str]) -> str:
    by_id = catalog["by_id"]
    lines = [f'- {i} ({by_id[i]["name"]}): {by_id[i]["question"]}' for i in value_ids]
    return PROMPT_PATH.read_text().format(catalog_version=catalog["version"], values="\n".join(lines))


def output_schema(value_ids: list[str]) -> dict:
    str_list = {"type": "array", "items": {"type": "string"}}
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "key_provisions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"description": {"type": "string"}, "quote": {"type": "string"}},
                    "required": ["description", "quote"],
                    "additionalProperties": False,
                },
            },
            "untouched": {"type": "array", "items": {"type": "string", "enum": value_ids}},
            "effects": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "enum": value_ids},
                        "direction": {"type": "string", "enum": DIRECTIONS},
                        "size": {"type": "string", "enum": list(SIZES)},
                        "horizon": {"type": "string", "enum": HORIZONS},
                        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                        "headline": {"type": "string"},
                        "reasoning": {"type": "string"},
                        "evidence": {"type": "string"},
                        "quotes": str_list,
                    },
                    "required": ["id", "direction", "size", "horizon", "confidence", "headline", "reasoning",
                                 "evidence", "quotes"],
                    "additionalProperties": False,
                },
            },
            "constitutional_concerns": {
                "type": "object",
                "properties": {
                    "concern": {"type": "string", "enum": ["none", "possible", "serious"]},
                    "rights_involved": str_list,
                    "reasoning": {"type": "string"},
                    "quotes": str_list,
                },
                "required": ["concern", "rights_involved", "reasoning", "quotes"],
                "additionalProperties": False,
            },
            "case_for": {"type": "string"},
            "case_against": {"type": "string"},
            "uncertainties": str_list,
        },
        "required": ["summary", "key_provisions", "untouched", "effects", "constitutional_concerns",
                     "case_for", "case_against", "uncertainties"],
        "additionalProperties": False,
    }


def user_content(legis_num: str, title: str, bill_text: str, feedback: list[str] | None) -> list[dict]:
    blocks = [{
        "type": "text",
        "text": (
            f"Bill: {legis_num}\nOfficial title: {title}\n\n"
            f"<bill_text>\n{bill_text}\n</bill_text>\n\n"
            "Analyze this bill following the rules. Put every value in the catalog in exactly "
            "one of \"untouched\" or \"effects\"."
        ),
        # Cached so a retry after a failed check costs far less.
        "cache_control": {"type": "ephemeral"},
    }]
    if feedback:
        blocks.append({
            "type": "text",
            "text": (
                "A previous attempt at this analysis failed the automated checks and was thrown "
                "out. Avoid these problems:\n- " + "\n- ".join(feedback[:20])
            ),
        })
    return blocks


def structural_errors(analysis: dict, value_ids: list[str]) -> list[str]:
    errors = []
    got = list(analysis.get("untouched", [])) + [e["id"] for e in analysis.get("effects", [])]
    if sorted(got) != sorted(value_ids):
        missing = sorted(set(value_ids) - set(got))
        dupes = sorted({i for i in got if got.count(i) > 1})
        errors.append("Every catalog value must appear exactly once, in untouched or effects. "
                      f"Missing: {missing}. Listed twice: {dupes}.")
    for e in analysis.get("effects", []):
        if not e["quotes"]:
            errors.append(f'Effect on {e["id"]} has no supporting quote.')
        if not e.get("evidence", "").strip():
            errors.append(f'Effect on {e["id"]} does not summarize the evidence.')
        if not e.get("headline", "").strip():
            errors.append(f'Effect on {e["id"]} has no headline.')
        elif len(e["headline"].split()) > 35:
            errors.append(f'Headline for {e["id"]} must be under 25 words.')
    return errors


def cost_usd(usage, model: str = config.MODEL) -> float:
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    fresh = usage.input_tokens or 0
    price_in, price_out = config.prices(model, fresh + cache_write + cache_read)
    input_cost = (fresh + 1.25 * cache_write + 0.1 * cache_read) * price_in
    return (input_cost + (usage.output_tokens or 0) * price_out) / 1_000_000


def call_model(client, system: str, schema: dict, content: list[dict], model: str = config.MODEL,
               effort: str = config.EFFORT):
    kw = {}
    if model == config.MODEL:
        # Server-side fallback when a safety classifier declines; not offered for Haiku.
        kw = {"betas": [config.FALLBACK_BETA], "fallbacks": "default"}
    with client.beta.messages.stream(
        model=model,
        max_tokens=config.MAX_OUTPUT_TOKENS,
        system=system,
        messages=[{"role": "user", "content": content}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        **kw,
    ) as stream:
        return stream.get_final_message()


def check(analysis: dict, value_ids: list[str], bill_text: str, member_names: list[str],
          title: str) -> list[str]:
    return (structural_errors(analysis, value_ids) + checks.check_quotes(analysis, bill_text)
            + checks.check_people(analysis, member_names, title))


def score_bill(client, catalog: dict, value_ids: list[str], legis_num: str, title: str,
               bill_text: str, member_names: list[str], max_attempts: int = 2) -> dict:
    """Return a pass-1 record with the effects, the checks and the cost. Never raises on bad output."""
    import json
    system = render_system_prompt(catalog, value_ids)
    schema = output_schema(value_ids)
    attempts = []
    feedback = None
    total_cost = 0.0
    for _ in range(max_attempts):
        msg = call_model(client, system, schema, user_content(legis_num, title, bill_text, feedback))
        cost = cost_usd(msg.usage)
        total_cost += cost
        raw = "".join(b.text for b in msg.content if b.type == "text")
        attempt = {"model": msg.model, "stop_reason": msg.stop_reason, "raw_output": raw,
                   "usage": {"input_tokens": msg.usage.input_tokens,
                             "output_tokens": msg.usage.output_tokens},
                   "cost_usd": round(cost, 4)}
        attempts.append(attempt)
        if msg.stop_reason != "end_turn":
            attempt["errors"] = [f"Model stopped with reason {msg.stop_reason!r}."]
            feedback = None
            continue
        try:
            analysis = json.loads(raw)
        except json.JSONDecodeError as e:
            attempt["errors"] = [f"Output was not valid JSON: {e}"]
            continue
        errors = check(analysis, value_ids, bill_text, member_names, title)
        attempt["errors"] = errors
        if not errors:
            return {"status": "published", "analysis": analysis, "attempts": attempts,
                    "system_prompt": system, "cost_usd": round(total_cost, 4)}
        feedback = errors
    return {"status": "held", "analysis": None, "attempts": attempts,
            "system_prompt": system, "cost_usd": round(total_cost, 4)}
