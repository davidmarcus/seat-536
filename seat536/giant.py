"""Pass 1 for bills too long to read in one pass (the NDAA, omnibus spending bills).

1. Split the text into parts at its titles and divisions (big titles at section breaks).
2. Triage: a cheap model marks each part relevant or routine against the value catalog.
3. Analyze each relevant part with the pass-1 model and rules. Quotes are checked against
   that part; anything that fails is dropped before the next step.
4. Synthesize: one more call nets the parts' findings into the normal pass-1 format for the
   whole bill, sized by real-world effect rather than by how many provisions there are. It is
   checked like any other pass 1 (quotes against the full text, no people, every value listed).

Pass 2 is unchanged, so every voter scores a giant bill the same way as any other bill.

Plan a bill without API calls:  python -m seat536.giant data/texts/<week>/<slug>.txt
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

from . import checks, config, effects

TRIAGE_PROMPT = config.ROOT / "prompts" / "giant_triage.md"

_HEADING = re.compile(r"(?m)^[ \t]*(?:DIVISION [A-Z]{1,2}|TITLE [IVXLC]+)[ \t]*[—–-]")
_SECTION = re.compile(r"(?m)^[ \t]*SEC\. \d+[A-Z]?\.")
_TOC_LINE = re.compile(r"(?m)^[ \t]*Sec\. \d+[A-Z]?\.")
_DIVISION = re.compile(r"^\s*(DIVISION [A-Z]{1,2})")
_TRAILING_LINE_NO = re.compile(r"\s*\d{1,2}\s*$")

# Rough sizes for the cost guard. Legal text with margin numbers tokenizes densely, so
# assume 3 characters per token (an overestimate keeps the guard on the safe side).
CHARS_PER_TOKEN = 3
PART_OUTPUT_TOKENS = 12_000
SYNTH_OUTPUT_TOKENS = 20_000
TRIAGE_OUTPUT_TOKENS = 1_000


# --- 1. split ---

def _label(piece: str) -> str:
    """The heading, rejoined across the line breaks of a printed bill."""
    out = ""
    for i, line in enumerate(piece.strip().split("\n")[:4]):
        line = _TRAILING_LINE_NO.sub("", line).strip()
        if i and (re.search(r"[a-z]", line) or not line or _HEADING.match(line)
                  or line.startswith("SEC.")):
            break
        out = out[:-1] + line if out.endswith("-") else (out + " " + line).strip()
    return out


def _split_sections(piece: str, limit: int) -> list[str]:
    """Cut one oversized title at section breaks (at line breaks if a section is itself too big)."""
    starts = [m.start() for m in _SECTION.finditer(piece)]
    cuts = sorted({0, *starts})
    out: list[str] = []

    def add(u: str) -> None:
        if out and len(out[-1]) + len(u) <= limit:
            out[-1] += u
        else:
            out.append(u)

    for a, b in zip(cuts, cuts[1:] + [len(piece)]):
        unit = piece[a:b]
        if len(unit) <= limit:
            add(unit)
        else:
            for line in unit.splitlines(keepends=True):
                add(line)
    return out


def split(text: str, limit: int = config.GIANT_PART_CHARS) -> tuple[str, list[dict]]:
    """Return (table of contents, parts). Each part: label, start, end (offsets in text)."""
    idx = [m.start() for m in _HEADING.finditer(text)]
    bounds = list(zip([0] + idx, idx + [len(text)]))
    # Table-of-contents entries read "Sec. 101."; the body reads "SEC. 101.". The body starts
    # at the first heading with real sections under it, or the bare headings just above it.
    def is_body(a, b):
        n = len(_SECTION.findall(text, a, b))
        return n > len(_TOC_LINE.findall(text, a, b))
    first = next((k for k, (a, b) in enumerate(bounds) if is_body(a, b)), 0)
    while first > 0 and _DIVISION.match(text[slice(*bounds[first - 1])]) and \
            not _TOC_LINE.search(text, *bounds[first - 1]):
        first -= 1
    contents = [text[a:b] for a, b in bounds[:first]]
    pieces = []
    division = ""
    for a, b in bounds[first:]:
        piece = text[a:b]
        if not piece.strip():
            continue
        label = _label(piece)
        m = _DIVISION.match(label)
        if m:
            division = m.group(1).title()
        elif division and not label.lower().startswith("division"):
            label = f"{division}, {label}"
        pieces.append({"label": label, "start": a, "end": b})

    # A bare heading (a division title with nothing under it yet) joins the piece after it.
    merged: list[dict] = []
    carry = None
    for p in pieces:
        if carry:
            p = {"label": _merge_label(carry["label"], p["label"]), "start": carry["start"], "end": p["end"]}
            carry = None
        if p["end"] - p["start"] < 2_000 and p is not pieces[-1]:
            carry = p
        else:
            merged.append(p)
    pieces = merged

    # Oversized pieces are cut at section breaks; small neighbors are merged.
    parts: list[dict] = []
    for p in pieces:
        body = text[p["start"]:p["end"]]
        subs = _split_sections(body, limit) if len(body) > limit else [body]
        pos = p["start"]
        for i, s in enumerate(subs):
            label = p["label"] + (f" (part {i + 1} of {len(subs)})" if len(subs) > 1 else "")
            new = {"label": label, "start": pos, "end": pos + len(s)}
            pos += len(s)
            prev = parts[-1] if parts else None
            # A whole title, or the first cut of a split one, absorbs small neighbors before it.
            if (prev and i == 0 and prev["end"] == new["start"]
                    and new["end"] - prev["start"] <= limit and "(part " not in prev["label"]):
                prev["end"] = new["end"]
                prev["label"] = _merge_label(prev["label"], new["label"])
            else:
                parts.append(new)
    return "".join(contents), parts


def _merge_label(a: str, b: str) -> str:
    first = a.split(" to ")[0]
    return f"{first} to {b}"


# --- cost guard ---

def _opus_cost(in_chars: int, out_tokens: int) -> float:
    return (in_chars / CHARS_PER_TOKEN * config.PRICE_IN + out_tokens * config.PRICE_OUT) / 1e6


def estimate(text: str, parts: list[dict], relevant: list[int] | None = None,
             system_chars: int = 12_000) -> dict:
    """Worst-case USD for the remaining steps. `relevant` None means triage hasn't run yet."""
    tri = 0.0
    if relevant is None:
        for p in parts:
            toks = (p["end"] - p["start"] + system_chars) / CHARS_PER_TOKEN
            pin, pout = config.prices(config.TRIAGE_MODEL, int(toks))
            tri += (toks * pin + TRIAGE_OUTPUT_TOKENS * pout) / 1e6
        relevant = list(range(len(parts)))
    analyze = sum(_opus_cost(parts[i]["end"] - parts[i]["start"] + system_chars, PART_OUTPUT_TOKENS)
                  for i in relevant)
    synth = _opus_cost(system_chars + 60_000 + 25_000 * len(relevant), SYNTH_OUTPUT_TOKENS)
    return {"triage": round(tri, 2), "analyze": round(analyze, 2), "synthesize": round(synth, 2),
            "total": round(tri + analyze + synth, 2)}


class OverBudget(Exception):
    pass


class Spend:
    def __init__(self, cap: float):
        self.cap = cap
        self.spent = 0.0

    def check(self, next_cost: float, what: str) -> None:
        if self.spent + next_cost > self.cap:
            raise OverBudget(f"{what} would bring this bill to about ${self.spent + next_cost:.2f}, "
                             f"over its cap of ${self.cap:.2f}")


# --- 2. triage ---

def triage_schema(value_ids: list[str]) -> dict:
    return {"type": "object", "properties": {
        "relevant": {"type": "boolean"},
        "value_ids": {"type": "array", "items": {"type": "string", "enum": value_ids}},
        "reason": {"type": "string"}},
        "required": ["relevant", "value_ids", "reason"], "additionalProperties": False}


def render_triage_prompt(catalog: dict, value_ids: list[str]) -> str:
    by_id = catalog["by_id"]
    lines = [f'- {i} ({by_id[i]["name"]}): {by_id[i]["question"]}' for i in value_ids]
    return TRIAGE_PROMPT.read_text().format(catalog_version=catalog["version"], values="\n".join(lines))


def triage(client, system: str, schema: dict, legis_num: str, part: dict, body: str) -> tuple[dict, float]:
    content = [{"type": "text", "text": (
        f"Bill: {legis_num}\nPart: {part['label']}\n\n<bill_part>\n{body}\n</bill_part>\n\n"
        "Sort this part.")}]
    msg = effects.call_model(client, system, schema, content, model=config.TRIAGE_MODEL,
                             effort=config.TRIAGE_EFFORT)
    cost = effects.cost_usd(msg.usage, config.TRIAGE_MODEL)
    raw = "".join(b.text for b in msg.content if b.type == "text")
    try:
        got = json.loads(raw)
        assert msg.stop_reason == "end_turn" and isinstance(got["relevant"], bool)
    except Exception:
        # A triage answer we can't read sends the part to the analyst: never skip by accident.
        got = {"relevant": True, "value_ids": [], "reason": "Triage answer unreadable; analyzed to be safe."}
    return got, cost


# --- 3. analyze one part ---

def part_schema(value_ids: list[str]) -> dict:
    full = effects.output_schema(value_ids)["properties"]
    props = {k: full[k] for k in ("key_provisions", "effects", "constitutional_concerns")}
    props["summary"] = {"type": "string"}
    return {"type": "object", "properties": props, "required": list(props),
            "additionalProperties": False}


def part_content(legis_num: str, title: str, part: dict, n: int, total: int, body: str) -> list[dict]:
    return [{"type": "text", "text": (
        f"Bill: {legis_num}\nOfficial title: {title}\n"
        f"This is part {n} of {total}: {part['label']}\n\n<bill_part>\n{body}\n</bill_part>\n\n"
        "This bill is too long to analyze at once, so each relevant part is analyzed on its own "
        "and the findings are combined afterwards. Analyze only this part, following the rules, "
        "with these changes:\n"
        "- Leave out the \"untouched\" list. List effects only for values this part materially "
        "and directly changes; most parts touch few or none.\n"
        "- Size each effect by what this part alone would do to the national outcome. Routine "
        "reports, briefings, studies and internal management are not effects.\n"
        "- Quote only from this part.\n"
        "- \"summary\": two or three sentences on what this part does.\n"
        "- \"key_provisions\": the few provisions in this part that matter most to the public, "
        "if any.")}]


def clean_part(analysis: dict, body: str, member_names: list[str], title: str) -> list[str]:
    """Drop, in place, anything that fails the checks. Returns what was dropped."""
    dropped = []

    def bad_quote(q: str) -> bool:
        return bool(checks.check_quotes({"key_provisions": [{"quote": q}]}, body))

    kept = []
    for e in analysis.get("effects", []):
        e["quotes"] = [q for q in e.get("quotes", []) if not bad_quote(q)]
        errs = checks.check_people({"effects": [e]}, member_names, title)
        if not e["quotes"] or errs or not e.get("evidence", "").strip():
            dropped.append(f"effect on {e.get('id')}: " + ("; ".join(errs) or "no checked quote or evidence"))
        else:
            kept.append(e)
    analysis["effects"] = kept
    provs = []
    for p in analysis.get("key_provisions", []):
        if bad_quote(p.get("quote", "")) or checks.check_people({"key_provisions": [p]}, member_names, title):
            dropped.append(f"key provision: {p.get('description', '')[:80]}")
        else:
            provs.append(p)
    analysis["key_provisions"] = provs
    cc = analysis.get("constitutional_concerns") or {}
    cc["quotes"] = [q for q in cc.get("quotes", []) if not bad_quote(q)]
    if cc.get("concern") not in (None, "none") and not cc["quotes"]:
        dropped.append("constitutional concern without a checked quote")
        analysis["constitutional_concerns"] = {"concern": "none", "rights_involved": [],
                                               "reasoning": "", "quotes": []}
    if checks.check_people({"summary": analysis.get("summary", "")}, member_names, title):
        analysis["summary"] = ""
        dropped.append("part summary (named a person or party)")
    return dropped


def analyze_part(client, system: str, schema: dict, legis_num: str, title: str, part: dict,
                 n: int, total: int, body: str, member_names: list[str]) -> dict:
    msg = effects.call_model(client, system, schema, part_content(legis_num, title, part, n, total, body))
    cost = effects.cost_usd(msg.usage)
    raw = "".join(b.text for b in msg.content if b.type == "text")
    rec = {"model": msg.model, "stop_reason": msg.stop_reason, "raw_output": raw,
           "usage": {"input_tokens": msg.usage.input_tokens, "output_tokens": msg.usage.output_tokens},
           "cost_usd": round(cost, 4)}
    try:
        analysis = json.loads(raw) if msg.stop_reason == "end_turn" else None
    except json.JSONDecodeError:
        analysis = None
    if analysis is None:
        rec.update({"analysis": None, "dropped": [f"unusable output ({msg.stop_reason})"]})
    else:
        rec["dropped"] = clean_part(analysis, body, member_names, title)
        rec["analysis"] = analysis
    return rec


# --- 4. synthesize ---

def synth_content(legis_num: str, title: str, contents: str, parts: list[dict],
                  feedback: list[str] | None) -> list[dict]:
    lines = []
    for i, p in enumerate(parts, 1):
        t = p["triage"]
        if not t["relevant"]:
            lines.append(f"Part {i}, {p['label']}: routine, not analyzed ({t['reason']})")
        elif not (p.get("analysis") or {}).get("analysis"):
            lines.append(f"Part {i}, {p['label']}: analysis failed; no findings")
    findings = [{"part": i, "label": p["label"], **{k: p["analysis"]["analysis"].get(k) for k in
                 ("summary", "key_provisions", "effects", "constitutional_concerns")}}
                for i, p in enumerate(parts, 1) if (p.get("analysis") or {}).get("analysis")]
    blocks = [{"type": "text", "text": (
        f"Bill: {legis_num}\nOfficial title: {title}\n\n"
        "This bill was too long to analyze at once. It was split into parts; a first pass set "
        "aside routine parts, and each remaining part was analyzed on its own under the same "
        "rules. Every quote in the findings below has been checked against the bill text.\n\n"
        f"<table_of_contents>\n{contents[:150_000]}\n</table_of_contents>\n\n"
        "Parts without findings:\n" + ("\n".join(lines) or "(none)") + "\n\n"
        f"<part_findings>\n{json.dumps(findings, ensure_ascii=False, indent=1)}\n</part_findings>\n\n"
        "Combine these findings into one analysis of the whole bill, following the rules. Put "
        "every value in the catalog in exactly one of \"untouched\" or \"effects\".\n"
        "- Net each value across parts: one effect per value, for the bill as a whole.\n"
        "- Size each effect by its real-world effect on the national outcome, not by how many "
        "provisions touch it or how large the bill is. Many small effects on one value stay "
        "small or moderate unless together they clearly move the national outcome. A value "
        "touched only by small, scattered provisions may be untouched.\n"
        "- Reuse quotes from the findings exactly as given; do not quote anything else.\n"
        "- If two parts point in opposite directions on a value, weigh their sizes; use "
        "\"mixed\" only when they are of similar size.\n"
        "- The summary and the case for and against should be about the bill as a whole."),
        "cache_control": {"type": "ephemeral"}}]
    if feedback:
        blocks.append({"type": "text", "text": (
            "A previous attempt at this analysis failed the automated checks and was thrown "
            "out. Avoid these problems:\n- " + "\n- ".join(feedback[:20]))})
    return blocks


# --- the whole thing ---

def _checkpoint_key(text: str, system: str, tri_system: str, parts: list[dict]) -> str:
    h = hashlib.sha256()
    for x in (text, system, tri_system, config.TRIAGE_MODEL, config.MODEL,
              json.dumps([(p["start"], p["end"]) for p in parts])):
        h.update(x.encode())
        h.update(b"\0")
    return h.hexdigest()


def score_giant(client, catalog: dict, value_ids: list[str], legis_num: str, title: str,
                text: str, member_names: list[str], cap_usd: float, log=print,
                checkpoint: Path | None = None) -> dict:
    """Like effects.score_bill, for a giant bill. Status "published" or "held" (cached like any
    pass 1), or "over_budget" / "interrupted" (not cached: rerun once there is budget).

    Triage and part analyses are saved to `checkpoint` as they finish, so a run that stops
    part way (budget, an outage) doesn't pay for them again. `cap_usd` is what this run may
    spend; the bill as a whole never goes over config.GIANT_BILL_CAP_USD.
    cost_usd is the bill's total over all runs; run_cost_usd is this run's share."""
    contents, parts = split(text)
    system = effects.render_system_prompt(catalog, value_ids)
    tri_system = render_triage_prompt(catalog, value_ids)
    key = _checkpoint_key(text, system, tri_system, parts)
    saved = json.loads(checkpoint.read_text()) if checkpoint and checkpoint.exists() else {}
    if saved.get("key") != key:
        saved = {}
    prior = saved.get("cost_usd", 0.0)
    spend = Spend(min(cap_usd, config.GIANT_BILL_CAP_USD - prior))
    rec = {"method": "giant", "cap_usd": config.GIANT_BILL_CAP_USD, "system_prompt": system,
           "triage_model": config.TRIAGE_MODEL, "triage_prompt": tri_system,
           "parts": saved.get("parts", [])}
    if prior:
        log(f"    giant bill: resuming; ${prior:.2f} already spent in earlier runs")

    def save() -> None:
        if checkpoint:
            checkpoint.parent.mkdir(parents=True, exist_ok=True)
            checkpoint.write_text(json.dumps({"key": key, "legis_num": legis_num,
                                              "cost_usd": round(prior + spend.spent, 4),
                                              "parts": rec["parts"]}, ensure_ascii=False) + "\n")

    def done(status: str, **kw) -> dict:
        rec.update({"status": status, "cost_usd": round(prior + spend.spent, 4),
                    "run_cost_usd": round(spend.spent, 4), **kw})
        if status in ("published", "held") and checkpoint and checkpoint.exists():
            checkpoint.unlink()  # everything is in the pass-1 record now
        else:
            save()
        return rec

    try:
        todo = parts[len(rec["parts"]):]
        spend.check(estimate(text, todo, None, len(system))["triage"] if todo else 0, "Triage")
        tri_schema = triage_schema(value_ids)
        for p in todo:
            got, cost = triage(client, tri_system, tri_schema, legis_num, p, text[p["start"]:p["end"]])
            spend.spent += cost
            rec["parts"].append({**p, "chars": p["end"] - p["start"], "triage": got,
                                 "triage_cost_usd": round(cost, 4)})
            save()
        relevant = [i for i, p in enumerate(rec["parts"]) if p["triage"]["relevant"]]
        pending = [i for i in relevant if "analysis" not in rec["parts"][i]]
        est = estimate(text, parts, pending, len(system))
        rec["estimate_after_triage"] = est
        log(f"    giant bill: {len(parts)} parts, {len(relevant)} relevant, {len(pending)} to analyze; "
            f"worst case for this run ${spend.spent + est['analyze'] + est['synthesize']:.2f}")
        spend.check(est["analyze"] + est["synthesize"], "Analyzing the relevant parts")

        schema = part_schema(value_ids)
        for i in pending:
            p = rec["parts"][i]
            body = text[p["start"]:p["end"]]
            spend.check(_opus_cost(len(body) + len(system), PART_OUTPUT_TOKENS), f"Part {i + 1}")
            a = analyze_part(client, system, schema, legis_num, title, p, i + 1, len(parts), body,
                             member_names)
            spend.spent += a["cost_usd"]
            p["analysis"] = a
            save()
            n = len((a.get("analysis") or {}).get("effects", []))
            log(f"    part {i + 1}/{len(parts)} {p['label'][:50]}: {n} effects, ${a['cost_usd']:.2f}")

        full_schema = effects.output_schema(value_ids)
        attempts, feedback = [], None
        for _ in range(2):
            content = synth_content(legis_num, title, contents, rec["parts"], feedback)
            spend.check(_opus_cost(len(content[0]["text"]) + len(system), SYNTH_OUTPUT_TOKENS),
                        "Combining the parts")
            msg = effects.call_model(client, system, full_schema, content)
            cost = effects.cost_usd(msg.usage)
            spend.spent += cost
            raw = "".join(b.text for b in msg.content if b.type == "text")
            att = {"model": msg.model, "stop_reason": msg.stop_reason, "raw_output": raw,
                   "usage": {"input_tokens": msg.usage.input_tokens,
                             "output_tokens": msg.usage.output_tokens},
                   "cost_usd": round(cost, 4)}
            attempts.append(att)
            rec["attempts"] = attempts
            if msg.stop_reason != "end_turn":
                att["errors"] = [f"Model stopped with reason {msg.stop_reason!r}."]
                continue
            try:
                analysis = json.loads(raw)
            except json.JSONDecodeError as e:
                att["errors"] = [f"Output was not valid JSON: {e}"]
                continue
            errors = effects.check(analysis, value_ids, text, member_names, title)
            att["errors"] = errors
            if not errors:
                return done("published", analysis=analysis)
            feedback = errors
        return done("held", analysis=None)
    except OverBudget as e:
        log(f"    giant bill stopped: {e}")
        return done("over_budget", analysis=None, reason=str(e))
    except Exception as e:  # an outage: keep what was paid for, record the spend, retry later
        log(f"    giant bill interrupted: {e!r}")
        return done("interrupted", analysis=None, reason=repr(e))


def main(argv=None):
    path = (argv or sys.argv[1:])[0]
    text = open(path).read()
    contents, parts = split(text)
    print(f"{len(text):,} characters; contents {len(contents):,}; {len(parts)} parts")
    for i, p in enumerate(parts, 1):
        print(f"  {i:2}. {p['end'] - p['start']:>8,}  {p['label'][:90]}")
    est = estimate(text, parts)
    print(f"Worst case if every part is relevant: ${est['total']:.2f} "
          f"(triage ${est['triage']:.2f}, parts ${est['analyze']:.2f}, combine ${est['synthesize']:.2f})")


if __name__ == "__main__":
    main()
