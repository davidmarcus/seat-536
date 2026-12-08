"""Build the static site from data/ into _site/."""
from __future__ import annotations

import json
import re
import shutil

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import checks, config, effects, house, identities, outcomes, scoring

VOTE_CLASS = {"Yes": "yes", "Lean Yes": "lean-yes", "Toss-up": "tossup", "Lean No": "lean-no", "No": "no",
              "Abstain": "tossup"}  # Abstain: verdicts made before values 2026.3


def _names(rows: list[dict]) -> str:
    names = [r["name"] for r in rows]
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def gauge_position(score: float, limit: float = 1.0) -> float:
    """Place a score on the gauge, 0-100. The five verdict bands get equal width so their
    labels line up with them; within a band the position is linear in the score. Two-pass
    verdicts run from -1 to +1; one-pass verdicts (before values 2026.5) from -2 to +2."""
    edges = [-limit, scoring.NO_THRESHOLD, -scoring.LEAN_THRESHOLD, scoring.LEAN_THRESHOLD,
             scoring.YES_THRESHOLD, limit]
    score = max(-limit, min(limit, score))
    for i in range(5):
        lo, hi = edges[i], edges[i + 1]
        if score <= hi or i == 4:
            return round(20 * i + 20 * (score - lo) / (hi - lo), 2)
    return 100.0


def impact_label(impact) -> str:
    if not impact:
        return "0"
    txt = f"{impact:+.0f}" if abs(impact) >= 1 else f"{impact:+.1f}"
    return txt.replace("-", "−")


def _effects_text(rows: list[dict]) -> str:
    helps = [r for r in rows if r["score"] > 0]
    hurts = [r for r in rows if r["score"] < 0]
    mixed = [r for r in rows if r["score"] == 0]
    if not rows:
        return "The bill doesn't materially affect any of these values."
    parts = []
    if helps:
        parts.append(f"Helps {_names(helps)}.")
    if hurts:
        parts.append(f"Hurts {_names(hurts)}.")
    if mixed:
        parts.append(f"Mixed effect on {_names(mixed)}.")
    return " ".join(parts)


SIGN = {1: "+", -1: "−", 0: "±"}


def brief_two_pass(bill: dict, criteria_by_id: dict) -> dict:
    """The code-built summary of a two-pass verdict: every number comes from pass 2."""
    decision = bill["decision"]
    fx_by_id = {e["id"]: e for e in bill["analysis"].get("effects", [])}
    counted = [r for r in decision["rows"] if r["counted"]]
    total = sum(r["mass"] for r in counted)
    rows = []
    for r in counted:
        e = fx_by_id.get(r["id"], {})
        contribution = r["pull"] / total if total else 0.0
        rows.append({**r, "name": criteria_by_id.get(r["id"], {"name": r["id"]})["name"],
                     "label": f'{SIGN[r["score"]]} {r["size"]}',
                     "contribution": contribution,
                     "math": (f'{r["size"].capitalize()} effect ({r["points"]} pts) × weight {r["weight"]} = '
                              f'{SIGN[r["score"]]}{r["mass"]:,} of {total:,} weighted points: '
                              f'{contribution:+.2f} toward the net direction'),
                     "evidence": e.get("headline", "")})
    rows.sort(key=lambda r: (-abs(r["pull"]), -r["mass"]))
    score = decision.get("score")
    rights = decision.get("constitutional_concern", "none")
    return {"effects": _effects_text(rows),
            "why": scoring.explain(score) if score is not None else
                   "With nothing to weigh, Seat 536 calls it a Toss-up.",
            "short": f"Net direction {score:+.2f}." if score is not None else "Nothing to weigh.",
            "helps": [r for r in rows if r["score"] > 0], "hurts": [r for r in rows if r["score"] < 0],
            "mixed": [r for r in rows if r["score"] == 0],
            "gauge": None if score is None else gauge_position(score, 1.0), "score": score,
            "top": rows[:3], "impact": decision.get("impact", 0),
            "impact_label": impact_label(decision.get("impact", 0)),
            "value_ids": [r["id"] for r in rows], "bottom_line": decision.get("bottom_line"),
            "concern": rights if rights != "none" else None, "two_pass": True}


def brief(bill: dict, criteria_by_id: dict) -> dict:
    """A short, code-generated account of how the verdict was reached.

    Built only from the published scores and weights, so it can never disagree with the vote.
    """
    decision = bill["decision"]
    analysis_by_id = {c["id"]: c for c in (bill.get("analysis") or {}).get("criteria", [])}
    counted = [r for r in decision["rows"] if r["affected"] and r.get("counted", True)]
    total_w = sum(r["weight"] for r in counted)
    rows = []
    for r in counted:
        crit = criteria_by_id.get(r["id"], {"name": r["id"]})
        a = analysis_by_id.get(r["id"], {})
        rows.append({**r, "name": crit["name"], "pull": r["weight"] * r["score"],
                     "total_weight": total_w,
                     "label": f'{r["score"]:+d}' if r["score"] else "±0",
                     "math": (f'Score {r["score"]:+d} × weight {r["weight"]} ÷ total weight {total_w} = '
                              f'{r["weight"] * r["score"] / total_w if total_w else 0:+.2f} toward the verdict'),
                     "contribution": r["weight"] * r["score"] / total_w if total_w else 0.0,
                     "evidence": a.get("evidence") or a.get("reasoning", "")})
    # Strongest pull first, so the chips read in order of influence.
    rows.sort(key=lambda r: (-abs(r["pull"]), -r["weight"]))
    helps = [r for r in rows if r["score"] > 0]
    hurts = [r for r in rows if r["score"] < 0]
    mixed = [r for r in rows if r["score"] == 0]

    parts = []
    if not rows:
        parts.append("The bill doesn't materially affect any of these values.")
    else:
        if helps:
            parts.append(f"Helps {_names(helps)}.")
        if hurts:
            parts.append(f"Hurts {_names(hurts)}.")
        if mixed:
            parts.append(f"Mixed effect on {_names(mixed)}.")
    score = decision.get("score")
    vote = decision["vote"]
    rights = checks.concerns(bill.get("analysis") or {}).get("concern", "none")
    if score is None:
        why = "With nothing to weigh, Seat 536 calls it a Toss-up."
        short = "Nothing to weigh."
    else:
        why = scoring.explain(score)
        short = f"Score {score:+.2f}."
    if decision.get("rights_override"):
        why += (" A serious constitutional rights concern makes it a No regardless."
                if rights == "serious" else
                " A possible constitutional rights concern lowers it to a Toss-up.")
        short += " Rights floor applied."
    gauge = None if score is None else gauge_position(score, 2.0)
    impact = sum(r["weight"] * r["score"] for r in rows)
    return {"impact_label": impact_label(impact), "two_pass": False,"effects": " ".join(parts), "why": why, "short": short, "helps": helps, "hurts": hurts,
            "mixed": mixed, "gauge": gauge, "score": score, "top": rows[:3],
            "impact": impact,
            "value_ids": [r["id"] for r in rows],
            "bottom_line": (bill.get("analysis") or {}).get("verdict_brief"),
            "concern": rights if rights != "none" and not decision.get("rights_override") else None}


def load_weeks(identity: str) -> list[dict]:
    weeks = []
    root = config.DATA_DIR / "weeks"
    if not root.exists():
        return weeks
    for wdir in sorted(root.iterdir(), reverse=True):
        meta_path = wdir / "week.json"
        if not meta_path.exists():
            continue
        meta = json.loads(meta_path.read_text())
        bills = []
        for slug in meta["picked"]:
            p = wdir / identity / f"{slug}.json"
            if p.exists():
                bills.append(json.loads(p.read_text()))
        meta["bills"] = bills
        if not bills and meta.get("moved_to_later_week") and not meta.get("not_analyzed"):
            continue  # every bill moved to a later week, where it shows instead
        weeks.append(meta)
    return weeks


PAGE_SIZE = 25
KEY_VOTES = 5
CHART_ROWS = 10
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]


def bill_list(weeks: list[dict]) -> tuple[list[dict], list[dict]]:
    """Every bill in one list, newest week first, plus the values that appear in any verdict
    (for the filter), most-used first."""
    bills, seen = [], {}
    for w in weeks:  # already newest first; bills keep schedule order within a week
        y, m, d = (int(x) for x in w["week_of"].split("-"))
        for b in w["bills"]:
            b["week"] = w["week_of"]
            b["short_title"] = short_title(b.get("title", ""))
            b["month_key"] = w["week_of"][:7]
            b["month_label"] = f"{MONTHS[m - 1]} {y}"
            b["date_label"] = f"Week of {MONTHS[m - 1][:3]} {d}, {y}"
            for r in (b.get("brief") or {}).get("top", []) + _all_rows(b):
                seen.setdefault(r["id"], {"id": r["id"], "name": r["name"], "count": 0})
            for vid in set((b.get("brief") or {}).get("value_ids", [])):
                seen[vid]["count"] += 1
            bills.append(b)
    options = sorted((v for v in seen.values() if v["count"]), key=lambda v: (-v["count"], v["name"]))
    # Different bills can share a popular name (e.g. a reintroduced or combined version):
    # add the bill number so they can't be mistaken for one bill shown twice.
    names: dict[str, int] = {}
    for b in bills:
        names[b["short_title"]] = names.get(b["short_title"], 0) + 1
    for b in bills:
        if names[b["short_title"]] > 1:
            b["short_title"] = f'{b["short_title"]} ({b["legis_num"]})'
    # Key votes: the bills with the largest impact either way.
    scored = sorted((b for b in bills if b.get("brief") and b["brief"]["impact"]),
                    key=lambda b: -abs(b["brief"]["impact"]))
    for i, b in enumerate(scored):
        b["impact_rank"] = i + 1
        b["key_vote"] = i < KEY_VOTES
    return bills, options


def impact_chart(bills: list[dict]) -> dict:
    """Rows for the diverging impact chart, most positive to most negative. By default it shows
    the CHART_ROWS // 2 most helpful and most harmful bills; the rest open with "Show all"."""
    rows = sorted((b for b in bills if b.get("brief")), key=lambda b: -b["brief"]["impact"])
    pos_max = max([b["brief"]["impact"] for b in rows] + [0])
    neg_max = max([-b["brief"]["impact"] for b in rows] + [0])
    total = (pos_max + neg_max) or 1
    # Each side's width is proportional to its largest bar, so one scale covers both sides;
    # a small floor leaves room for the value labels.
    neg_share = min(max(neg_max / total, 0.14), 0.86)
    half = CHART_ROWS // 2
    pos = [b for b in rows if b["brief"]["impact"] > 0]
    neg = [b for b in rows if b["brief"]["impact"] < 0]
    shown = {id(b) for b in pos[:half] + neg[-half:]}
    if len(shown) < CHART_ROWS:  # one side is short: fill from the other
        extra = [b for b in pos[half:] + neg[:-half or None][::-1] if id(b) not in shown]
        shown |= {id(b) for b in extra[:CHART_ROWS - len(shown)]}
    out = []
    for b in rows:
        i = b["brief"]["impact"]
        # Same units per pixel on both sides: each side's capacity follows its share of the width.
        cap = (pos_max or 1) if i > 0 else (pos_max or neg_max or 1) * neg_share / (1 - neg_share)
        out.append({"bill": b, "impact": i, "shown": id(b) in shown,
                    "pct": round(min(abs(i) / cap, 1) * 100, 1)})
    return {"rows": out, "neg_share": round(neg_share * 100, 1),
            "hidden": sum(1 for r in out if not r["shown"]),
            "gap": [k for k in range(1, len(out)) if out[k - 1]["shown"] and not out[k]["shown"]]}


def short_title(title: str) -> str:
    """The popular name when the official title carries one in brackets, else the title."""
    m = re.search(r"\[([^\[\]]+)\]\s*$", title)
    t = m.group(1) if m else title
    return re.sub(r",? as amended\.?$", "", t).strip()


def _all_rows(b: dict) -> list[dict]:
    br = b.get("brief") or {}
    return br.get("helps", []) + br.get("hurts", []) + br.get("mixed", [])


# Records written before "constitution" was renamed to "values".
LEGACY_VERSIONS = {"1.0.0": "2026.1"}


def values_diff(old: dict, new: dict) -> dict:
    """What changed between two values versions: criteria added, removed, reweighted or reworded."""
    a = {c["id"]: c for c in old["criteria"]}
    b = {c["id"]: c for c in new["criteria"]}
    changed = []
    # When a version moves weights onto a fixed budget, compare the poll weights it started
    # from, so a pure rescaling doesn't read as every weight changing.
    rescaled = "budget" in new and "budget" not in old
    for cid in a.keys() & b.keys():
        x, y = a[cid], b[cid]
        weight_changed = x["weight"] != (y.get("poll_weight", y["weight"]) if rescaled else y["weight"])
        if weight_changed or x["question"] != y["question"] or x["name"] != y["name"]:
            changed.append({"old": x, "new": y,
                            "weight_changed": weight_changed,
                            "question_changed": x["question"] != y["question"]})
    order = [c["id"] for c in new["criteria"]]
    changed.sort(key=lambda d: order.index(d["new"]["id"]))
    return {
        "from": old["version"], "to": new["version"],
        "added": [b[i] for i in order if i not in a],
        "removed": [c for c in old["criteria"] if c["id"] not in b],
        "changed": changed,
        "note": next((c["change"] for c in new["changelog"] if c["version"] == new["version"]), ""),
    }


def build() -> None:
    # Only the default identity has pages so far; the data for every identity is published.
    ident = identities.load(config.DEFAULT_IDENTITY)
    all_values = ident["versions"]
    values = ident["values"]
    criteria_by_id = {c["id"]: c for c in values["criteria"]}
    versions = list(all_values)
    diffs = [values_diff(all_values[a], all_values[b]) for a, b in zip(versions, versions[1:])][::-1]
    corrections = json.loads((config.DATA_DIR / "corrections.json").read_text())
    weeks = load_weeks(ident["id"])
    any_two_pass = False
    for w in weeks:
        for b in w["bills"]:
            # Show each verdict against the values version it was actually scored with.
            ver = b.get("values_version") or LEGACY_VERSIONS.get(b.get("constitution_version"))
            b["_values"] = all_values.get(ver, values)
            by_id = {c["id"]: c for c in b["_values"]["criteria"]}
            if b.get("effects_file"):
                fx = json.loads((config.DATA_DIR / b["effects_file"]).read_text())
                b["fx"] = fx
                b["analysis"] = fx.get("analysis")
                b["attempts"] = fx.get("attempts")
                b["system_prompt"] = fx.get("system_prompt")
                if b.get("status") == "published":
                    b["brief"] = brief_two_pass(b, by_id)
                    any_two_pass = True
            elif b.get("status") == "published":
                b["brief"] = brief(b, by_id)
    if any_two_pass:
        # Impact from the one-pass method used other units; while any verdict still has it
        # (only during the move to two passes), leave it out of rankings.
        for w in weeks:
            for b in w["bills"]:
                if b.get("brief") and not b["brief"]["two_pass"]:
                    b["brief"].update(impact=0, impact_label="—")

    # What the House actually did (recorded final-passage votes; whole-House totals only).
    rollcalls = outcomes.load_all()
    for w in weeks:
        for b in w["bills"]:
            v = outcomes.find_vote(b["legis_num"], rollcalls)
            if v:
                v["agree"] = (outcomes.agreement(b["decision"]["vote"], v["result"])
                              if b.get("decision") else None)
                v["passed"] = v["result"].lower().startswith(("passed", "agreed"))
                y, m, d = (int(x) for x in v["date"].split("-"))
                v["date_label"] = f"{MONTHS[m - 1][:3]} {d}, {y}"
            b["outcome"] = v

    env = Environment(loader=FileSystemLoader(config.TEMPLATE_DIR),
                      autoescape=select_autoescape(["html"]))
    common = {
        "site_name": config.SITE_NAME, "site_url": config.SITE_URL, "repo_url": config.REPO_URL,
        "author": config.AUTHOR_NAME, "values": values, "identity": ident, "vote_class": VOTE_CLASS,
        "model": config.MODEL, "effort": config.EFFORT, "criteria_by_id": criteria_by_id,
        "curation_rule": house.CURATION_RULE,
        "yes_threshold": scoring.YES_THRESHOLD, "no_threshold": scoring.NO_THRESHOLD,
        "lean_threshold": scoring.LEAN_THRESHOLD,
    }

    out = config.SITE_DIR
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copy(config.ROOT / "templates" / "style.css", out / "style.css")

    def render(name: str, dest: str, depth: int = 0, **ctx):
        html = env.get_template(name).render({**common, **ctx, "root": "../" * depth})
        path = out / dest
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(html)

    bills, value_options = bill_list(weeks)
    not_analyzed = sum(len(w.get("not_analyzed") or []) for w in weeks)
    render("index.html", "index.html", bills=bills, value_options=value_options,
           chart=impact_chart(bills), chart_rows=CHART_ROWS, key_votes=KEY_VOTES,
           not_analyzed=not_analyzed, page_size=PAGE_SIZE)
    cat = identities.catalog()
    render("values.html", "values.html", diffs=diffs, versions=versions[::-1], catalog=cat,
           system_prompt=effects.render_system_prompt(cat, identities.scored_value_ids([ident])),
           impact_divisor=scoring.IMPACT_DIVISOR, size_points=scoring.SIZE_POINTS)
    render("about.html", "about.html", corrections=corrections)
    for w in weeks:
        for b in w["bills"]:
            used = b["_values"]
            render("bill.html", f'weeks/{w["week_of"]}/{b["slug"]}.html', depth=2, bill=b, week=w,
                   bill_values=used, criteria_by_id={c["id"]: c for c in used["criteria"]},
                   catalog_by_id=cat["by_id"])

    # Raw data, so anyone can check the work.
    shutil.copytree(config.DATA_DIR, out / "data")
    shutil.copytree(config.VALUES_DIR, out / "values")
    (out / ".nojekyll").write_text("")
    print(f"Built site with {sum(len(w['bills']) for w in weeks)} bills in {out}")


if __name__ == "__main__":
    build()
