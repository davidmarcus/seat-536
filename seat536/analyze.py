"""Ask Claude to analyze one bill against the published values, then check its work."""
from __future__ import annotations

import json

from . import checks, config


def render_system_prompt(values: dict) -> str:
    template = config.PROMPT_PATH.read_text()
    lines = []
    for c in values["criteria"]:
        tier = " [minor]" if c.get("tier") in {"minor", "majority"} else ""
        lines.append(f'- {c["id"]} ({c["name"]}){tier}: {c["question"]}')
    if "rights_floor" in values:  # values up to 2026.3: a hard floor that overrides the score
        rights_note = "Rights floor: " + values["rights_floor"]["rule"]
        concern_rule = (
            'Rights floor: say whether the bill raises a constitutional rights concern: "none", '
            '"possible" (a reasonable legal argument exists that it infringes a constitutional right) '
            'or "serious" (it plainly restricts a constitutional right in a way courts would likely '
            'strike down). Name the rights involved and quote the relevant text, or leave the lists '
            'empty for "none".')
    else:
        rights_note = ("Constitutional rights: effects on rights count only through the rights values "
                       "above, scored like any other value. There is no separate override.")
        concern_rule = (
            'Constitutional concerns: separately from scoring, say whether the bill raises a '
            'constitutional concern: "none", "possible" (a reasonable legal argument exists that it '
            'infringes a constitutional right or exceeds Congress\'s powers) or "serious" (it plainly '
            'does so in a way courts would likely strike down). Name the rights or limits involved and '
            'quote the relevant text, or leave the lists empty for "none". This is shown to readers '
            'as a flag and does not change the vote; if the concern also affects a rights value, score '
            'that value as usual.')
    return template.format(
        version=values["version"],
        criteria="\n".join(lines),
        rights_note=rights_note,
        concern_rule=concern_rule,
    )


def concern_key(values: dict) -> str:
    return "rights_floor" if "rights_floor" in values else "constitutional_concerns"


def output_schema(values: dict) -> dict:
    ids = [c["id"] for c in values["criteria"]]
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
            "criteria": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "enum": ids},
                        "affected": {"type": "boolean"},
                        "score": {"type": "integer", "enum": [-2, -1, 0, 1, 2]},
                        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                        "reasoning": {"type": "string"},
                        "evidence": {"type": "string"},
                        "quotes": str_list,
                    },
                    "required": ["id", "affected", "score", "confidence", "reasoning", "evidence", "quotes"],
                    "additionalProperties": False,
                },
            },
            concern_key(values): {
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
            "verdict_brief": {"type": "string"},
            "case_for": {"type": "string"},
            "case_against": {"type": "string"},
            "uncertainties": str_list,
        },
        "required": ["summary", "key_provisions", "criteria", concern_key(values), "verdict_brief",
                     "case_for", "case_against", "uncertainties"],
        "additionalProperties": False,
    }


def user_content(legis_num: str, title: str, bill_text: str, feedback: list[str] | None) -> list[dict]:
    blocks = [{
        "type": "text",
        "text": (
            f"Bill: {legis_num}\nOfficial title: {title}\n\n"
            f"<bill_text>\n{bill_text}\n</bill_text>\n\n"
            "Analyze this bill following the rules. Score every criterion in the values, "
            "each exactly once, in the order listed."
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


def structural_errors(analysis: dict, values: dict) -> list[str]:
    ids = [c["id"] for c in values["criteria"]]
    got = [c["id"] for c in analysis.get("criteria", [])]
    errors = []
    if sorted(got) != sorted(ids):
        errors.append(f"Criteria must be exactly {ids}, each once; got {got}.")
    for c in analysis.get("criteria", []):
        if c["affected"] and not c["quotes"]:
            errors.append(f'Criterion {c["id"]} is marked affected but has no supporting quote.')
        if c["affected"] and not c.get("evidence", "").strip():
            errors.append(f'Criterion {c["id"]} is marked affected but does not summarize the evidence.')
    if len(analysis.get("verdict_brief", "").split()) > 60:
        errors.append("verdict_brief must be under 50 words.")
    return errors


def cost_usd(usage) -> float:
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    fresh = usage.input_tokens or 0
    input_cost = (fresh + 1.25 * cache_write + 0.1 * cache_read) * config.PRICE_IN
    return (input_cost + (usage.output_tokens or 0) * config.PRICE_OUT) / 1_000_000


def call_model(client, system: str, schema: dict, content: list[dict]):
    with client.beta.messages.stream(
        model=config.MODEL,
        max_tokens=config.MAX_OUTPUT_TOKENS,
        system=system,
        messages=[{"role": "user", "content": content}],
        output_config={"effort": config.EFFORT, "format": {"type": "json_schema", "schema": schema}},
        betas=[config.FALLBACK_BETA],
        fallbacks="default",
    ) as stream:
        return stream.get_final_message()


def analyze_bill(client, values: dict, legis_num: str, title: str, bill_text: str,
                 member_names: list[str], max_attempts: int = 2) -> dict:
    """Return a record with the analysis, the checks and the cost. Never raises on bad output."""
    system = render_system_prompt(values)
    schema = output_schema(values)
    attempts = []
    feedback = None
    total_cost = 0.0
    for _ in range(max_attempts):
        content = user_content(legis_num, title, bill_text, feedback)
        msg = call_model(client, system, schema, content)
        cost = cost_usd(msg.usage)
        total_cost += cost
        raw = "".join(b.text for b in msg.content if b.type == "text")
        attempt = {"model": msg.model, "stop_reason": msg.stop_reason, "raw_output": raw,
                   "usage": {"input_tokens": msg.usage.input_tokens,
                             "output_tokens": msg.usage.output_tokens},
                   "cost_usd": round(cost, 4)}
        if msg.stop_reason != "end_turn":
            attempt["errors"] = [f"Model stopped with reason {msg.stop_reason!r}."]
            attempts.append(attempt)
            feedback = None
            continue
        try:
            analysis = json.loads(raw)
        except json.JSONDecodeError as e:
            attempt["errors"] = [f"Output was not valid JSON: {e}"]
            attempts.append(attempt)
            continue
        errors = structural_errors(analysis, values)
        errors += checks.check_quotes(analysis, bill_text)
        errors += checks.check_people(analysis, member_names, title)
        attempt["errors"] = errors
        attempts.append(attempt)
        if not errors:
            return {"status": "published", "analysis": analysis, "attempts": attempts,
                    "system_prompt": system, "cost_usd": round(total_cost, 4)}
        feedback = errors
    return {"status": "held", "analysis": None, "attempts": attempts,
            "system_prompt": system, "cost_usd": round(total_cost, 4)}
