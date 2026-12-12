"""Build the static site from data/ into _site/."""
from __future__ import annotations

import json
import re
import shutil
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import checks, config, effects, house, identities, outcomes, scoring, seo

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
                     "math": (f'{r["size"].capitalize()} effect ({r["points"]} pts) × weight {r["weight"]}'
                              + (f' × {r["discount"]:.2f} long-run discount' if r.get("discount", 1) < 1 else '')
                              + ' = '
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
            "top": rows[:3], "rows": rows, "impact": decision.get("impact", 0),
            "impact_label": impact_label(decision.get("impact", 0)),
            "value_ids": [r["id"] for r in rows], "bottom_line": _bottom_line(decision),
            "concern": rights if rights != "none" else None, "two_pass": True}


def _bottom_line(decision: dict) -> str | None:
    """Rebuilt from the stored rows so older verdicts get the current wording. Display only:
    the vote and score are never recomputed here."""
    rows = decision.get("rows") or []
    if rows and all("counted" in r and "pull" in r for r in rows):
        try:
            return scoring.bottom_line(rows)
        except KeyError:
            pass
    return decision.get("bottom_line")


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


def load_weeks(voter_ids: list[str]) -> list[dict]:
    """Every week with its bills; each bill carries one raw record per voter that has one."""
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
            recs = {}
            for vid in voter_ids:
                p = wdir / vid / f"{slug}.json"
                if p.exists():
                    recs[vid] = json.loads(p.read_text())
            if recs:
                bills.append({"records": recs})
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
# Which side of the question a verdict is on: disagreement means opposite sides.
SIDE = {"Yes": 1, "Lean Yes": 1, "Toss-up": 0, "Abstain": 0, "Lean No": -1, "No": -1}
# Bill fields that are the same for every voter (they come from the shared text and pass 1).
SHARED = ("legis_num", "title", "category", "week_of", "slug", "source_url", "text_sha256",
          "text_chars", "preliminary", "analyzed_at", "effects_file", "cost_usd", "reason")


def voter_meta(ident: dict) -> dict:
    """How a voter is shown: its name, a short name for tight spots and a two-letter avatar."""
    short = re.sub(r"^The ", "", ident["name"])
    return {"id": ident["id"], "name": ident["name"], "short": short,
            "avatar": ident.get("avatar") or short[:2], "tagline": ident.get("tagline", ""),
            "explainer": ident.get("explainer", ""), "current": ident["values"],
            "versions": ident["versions"]}


def bill_list(weeks: list[dict], voters: list[dict]) -> tuple[list[dict], list[dict]]:
    """Every bill in one list, newest week first, plus the values that appear in any verdict
    (for the filter), most-used first. Key votes and impact ranks are per voter."""
    bills, seen = [], {}
    for w in weeks:  # already newest first; bills keep schedule order within a week
        y, m, d = (int(x) for x in w["week_of"].split("-"))
        for b in w["bills"]:
            b["week"] = w["week_of"]
            b["short_title"] = short_title(b.get("title", ""))
            b["month_key"] = w["week_of"][:7]
            b["month_label"] = f"{MONTHS[m - 1]} {y}"
            b["date_label"] = f"Week of {MONTHS[m - 1][:3]} {d}, {y}"
            ids = set()
            for v in b["votes"]:
                for r in _all_rows(v):
                    seen.setdefault(r["id"], {"id": r["id"], "name": r["name"], "count": 0})
                ids |= set((v.get("brief") or {}).get("value_ids", []))
            for vid in ids:
                seen[vid]["count"] += 1
            b["value_ids"] = sorted(ids)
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
    # Key votes: each voter's bills with the largest impact either way.
    for voter in voters:
        mine = [b["by"][voter["id"]] for b in bills if voter["id"] in b["by"]]
        scored = sorted((v for v in mine if v.get("brief") and v["brief"]["impact"]),
                        key=lambda v: -abs(v["brief"]["impact"]))
        for i, v in enumerate(scored):
            v["impact_rank"] = i + 1
            v["key_vote"] = i < KEY_VOTES
    return bills, options


def impact_chart(bills: list[dict], voter_id: str) -> dict:
    """Rows for one voter's diverging impact chart, most positive to most negative. By default it
    shows the CHART_ROWS // 2 most helpful and most harmful bills; the rest open with "Show all"."""
    rows = sorted(({"bill": b, "v": b["by"][voter_id], "impact": b["by"][voter_id]["brief"]["impact"]}
                   for b in bills if (b["by"].get(voter_id) or {}).get("brief")),
                  key=lambda r: -r["impact"])
    pos_max = max([r["impact"] for r in rows] + [0])
    neg_max = max([-r["impact"] for r in rows] + [0])
    total = (pos_max + neg_max) or 1
    # Each side's width is proportional to its largest bar, so one scale covers both sides;
    # a small floor leaves room for the value labels.
    neg_share = min(max(neg_max / total, 0.14), 0.86)
    half = CHART_ROWS // 2
    pos = [r for r in rows if r["impact"] > 0]
    neg = [r for r in rows if r["impact"] < 0]
    shown = {id(r) for r in pos[:half] + neg[-half:]}
    if len(shown) < CHART_ROWS:  # one side is short: fill from the other
        extra = [r for r in pos[half:] + neg[:-half or None][::-1] if id(r) not in shown]
        shown |= {id(r) for r in extra[:CHART_ROWS - len(shown)]}
    for r in rows:
        i = r["impact"]
        # Same units per pixel on both sides: each side's capacity follows its share of the width.
        cap = (pos_max or 1) if i > 0 else (pos_max or neg_max or 1) * neg_share / (1 - neg_share)
        r["shown"] = id(r) in shown
        r["pct"] = round(min(abs(i) / cap, 1) * 100, 1)
    return {"rows": rows, "neg_share": round(neg_share * 100, 1),
            "hidden": sum(1 for r in rows if not r["shown"]),
            "gap": [k for k in range(1, len(rows)) if rows[k - 1]["shown"] and not rows[k]["shown"]]}


def _signed(x: float) -> str:
    return f"{x:+.2f}".replace("-", "−")


def compare(bill: dict) -> dict | None:
    """Why the voters' verdicts on one bill differ, from the pass-2 arithmetic alone.

    Every voter sees the same effects, so a difference can only come from weights (including a
    weight of zero) or from how much a voter discounts long-run effects. For each value the bill
    touches, a voter's contribution is its pull ÷ that voter's total weighted points; the
    contributions add up to the voter's net direction."""
    pub = [v for v in bill["votes"] if v.get("brief") and v["brief"].get("two_pass")
           and v["brief"].get("score") is not None]
    if len(pub) < 2:
        return None
    sides = {SIDE.get(v["vote"], 0) for v in pub}
    # Different strengths on the same side (Yes and Lean Yes) count as agreement.
    split = "opposite" if {1, -1} <= sides else "differ" if len(sides) > 1 else "same"
    effects_by_id = {e["id"]: e for e in (bill.get("analysis") or {}).get("effects", [])}
    order: list[str] = []
    for v in pub:
        for r in v["brief"]["rows"]:
            if r["id"] not in order:
                order.append(r["id"])
    rows = []
    for vid in order:
        cells = []
        for v in pub:
            r = next((x for x in v["brief"]["rows"] if x["id"] == vid), None)
            w = next((c["weight"] for c in v["vals"]["criteria"] if c["id"] == vid), 0)
            cells.append({"voter": v["voter"], "weight": w, "counted": r is not None,
                          "contribution": r["contribution"] if r else 0.0,
                          "label": _signed(r["contribution"]) if r else "0",
                          "discount": (r.get("discount", 1.0) if r else 1.0)})
        cs = [c["contribution"] for c in cells]
        e = effects_by_id.get(vid, {})
        name = next((x["name"] for v in pub for x in v["brief"]["rows"] if x["id"] == vid), vid)
        rows.append({"id": vid, "name": name, "cells": cells, "spread": max(cs) - min(cs),
                     "effect": f'{e.get("direction", "")}, {e.get("size", "")}'.strip(", "),
                     "horizon": e.get("horizon")})
    rows.sort(key=lambda r: -r["spread"])
    hi = max(pub, key=lambda v: v["brief"]["score"])
    lo = min(pub, key=lambda v: v["brief"]["score"])
    reasons = []
    if hi is not lo:
        ih, il = pub.index(hi), pub.index(lo)
        for r in rows[:3]:
            a, b = r["cells"][ih], r["cells"][il]
            if abs(a["contribution"] - b["contribution"]) < 0.03:
                continue
            more, less = (a, b) if abs(a["contribution"]) > abs(b["contribution"]) else (b, a)
            mv, lv = (hi, lo) if more is a else (lo, hi)
            if less["weight"] == 0:
                why = f'{lv["voter"]["name"]} gives it no weight'
            elif abs(a["discount"] - b["discount"]) >= 0.05:
                d, who = min((a["discount"], hi), (b["discount"], lo), key=lambda t: t[0])
                why = f'{who["voter"]["name"]} discounts this long-run effect to {d:.0%}'
            elif more["weight"] >= 1.25 * less["weight"]:
                why = (f'{mv["voter"]["name"]} weights it more, '
                       f'{more["weight"]} against {less["weight"]}')
            else:
                why = (f'it makes up more of what {mv["voter"]["name"]} weighs on this bill, '
                       f'with fewer other effects to offset it')
            reasons.append({"name": r["name"], "effect": r["effect"], "hi": a["label"],
                            "lo": b["label"], "why": why})
    return {"split": split, "voters": [v["voter"] for v in pub], "rows": rows,
            "top": [r for r in rows if r["spread"] >= 0.02][:6], "hi": hi, "lo": lo,
            "gap": hi["brief"]["score"] - lo["brief"]["score"], "reasons": reasons}


def short_title(title: str) -> str:
    """The popular name when the official title carries one in brackets, else the title."""
    m = re.search(r"\[([^\[\]]+)\]\s*$", title)
    t = m.group(1) if m else title
    return re.sub(r",? as amended\.?$", "", t).strip()


def _all_rows(v: dict) -> list[dict]:
    br = v.get("brief") or {}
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


def _voter_view(voter: dict, rec: dict, shared: dict) -> dict:
    """One voter's verdict on a bill, with its code-built summary."""
    all_values = voter["versions"]
    # Show each verdict against the values version it was actually scored with.
    ver = rec.get("values_version") or LEGACY_VERSIONS.get(rec.get("constitution_version"))
    used = all_values.get(ver, voter["current"])
    v = {**rec, "voter": voter, "vals": used, "brief": None,
         "vote": (rec.get("decision") or {}).get("vote")}
    if rec.get("status") == "published" and rec.get("decision"):
        by_id = {c["id"]: c for c in used["criteria"]}
        if rec.get("effects_file"):
            v["brief"] = brief_two_pass({**rec, "analysis": shared.get("analysis") or {}}, by_id)
        else:
            v["brief"] = brief(rec, by_id)
    v["cls"] = VOTE_CLASS.get(v["vote"], "held") if v["vote"] else "held"
    return v


def current_monday() -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return house.week_monday(datetime.now(ZoneInfo("America/New_York")).date()).isoformat()


def build() -> tuple[list[dict], list[dict]]:
    """Write the site to _site/ and return every bill (with each persona's vote) and the personas."""
    voters_all = [voter_meta(identities.load(i)) for i in identities.ids()]
    corrections = json.loads((config.DATA_DIR / "corrections.json").read_text())
    weeks = load_weeks([v["id"] for v in voters_all])
    # Only voters with at least one verdict appear on the site.
    have = {vid for w in weeks for b in w["bills"] for vid in b["records"]}
    voters = [v for v in voters_all if v["id"] in have] or voters_all[:1]
    for i, v in enumerate(voters):
        v["idx"] = i  # fixed color slot, in voter order
    by_voter = {v["id"]: v for v in voters}
    default = voters[0]
    any_two_pass = False
    for w in weeks:
        for b in w["bills"]:
            recs = b.pop("records")
            first = next(iter(recs.values()))
            b.update({k: first[k] for k in SHARED if k in first})
            b["status"] = first.get("status")
            if b.get("effects_file"):
                fx = json.loads((config.DATA_DIR / b["effects_file"]).read_text())
                b.update(fx=fx, analysis=fx.get("analysis"), attempts=fx.get("attempts"),
                         system_prompt=fx.get("system_prompt"), status=fx.get("status", b["status"]))
            else:  # one-pass records carry their own analysis
                b.update(analysis=first.get("analysis"), attempts=first.get("attempts"),
                         system_prompt=first.get("system_prompt"))
            b["votes"] = [_voter_view(by_voter[vid], recs[vid], b) for vid in by_voter if vid in recs]
            b["by"] = {v["voter"]["id"]: v for v in b["votes"]}
            any_two_pass |= any(v["brief"] and v["brief"]["two_pass"] for v in b["votes"])
    if any_two_pass:
        # Impact from the one-pass method used other units; while any verdict still has it
        # (only during the move to two passes), leave it out of rankings.
        for w in weeks:
            for b in w["bills"]:
                for v in b["votes"]:
                    if v["brief"] and not v["brief"]["two_pass"]:
                        v["brief"].update(impact=0, impact_label="—")

    # What the House actually did (recorded final-passage votes; whole-House totals only).
    rollcalls = outcomes.load_all()
    for w in weeks:
        for b in w["bills"]:
            o = outcomes.find_vote(b["legis_num"], rollcalls)
            if o:
                o["passed"] = o["result"].lower().startswith(("passed", "agreed"))
                y, m, d = (int(x) for x in o["date"].split("-"))
                o["date_label"] = f"{MONTHS[m - 1][:3]} {d}, {y}"
                # Share of Yes among Yes + No, and the share the question needed to pass:
                # two-thirds to suspend the rules or override a veto, otherwise a majority.
                cast = (o.get("yea") or 0) + (o.get("nay") or 0)
                o["yea_pct"] = round(100 * o["yea"] / cast, 1) if cast else 0
                two_thirds = re.search(r"Suspend the Rules|Objections of the President", o.get("question", ""), re.I)
                o["needed_pct"] = 66.7 if two_thirds else 50
                o["needed_label"] = "two-thirds" if two_thirds else "a majority"
            b["outcome"] = o
            for v in b["votes"]:
                v["agree"] = outcomes.agreement(v["vote"], o["result"]) if o and v["vote"] else None
            b["compare"] = compare(b)
            # When every voter's one-line reason is the same (it comes from the shared effects),
            # show it once and give each voter the values that moved its own score most.
            lines = [v["brief"].get("bottom_line") for v in b["votes"] if v["brief"]]
            b["shared_line"] = (lines[0] if len(b["votes"]) > 1 and len(lines) == len(b["votes"])
                                and lines[0] and len(set(lines)) == 1 else None)
            for v in b["votes"]:
                rows = (v["brief"] or {}).get("rows") or []
                v["drivers"] = ", ".join(f'{r["name"]} {_signed(r["contribution"])}' for r in rows[:3])
            b["split"] = b["compare"]["split"] if b["compare"] else "same"
            b["vdata"] = {v["voter"]["id"]: [v["cls"], v["brief"]["impact"] if v["brief"] else 0, v["agree"]]
                          for v in b["votes"]}

    env = Environment(loader=FileSystemLoader(config.TEMPLATE_DIR),
                      autoescape=select_autoescape(["html"]))
    env.filters["signed"] = _signed
    common = {
        "site_name": config.SITE_NAME, "site_url": config.SITE_URL, "repo_url": config.REPO_URL,
        "author": config.AUTHOR_NAME, "voters": voters, "default_voter": default,
        "vote_class": VOTE_CLASS, "model": config.MODEL, "triage_model": config.TRIAGE_MODEL, "effort": config.EFFORT,
        "curation_rule": house.CURATION_RULE,
        "yes_threshold": scoring.YES_THRESHOLD, "no_threshold": scoring.NO_THRESHOLD,
        "lean_threshold": scoring.LEAN_THRESHOLD,
        "google_verification": config.GOOGLE_SITE_VERIFICATION,
        "bing_verification": config.BING_SITE_VERIFICATION,
    }

    out = config.SITE_DIR
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for asset in ("style.css", "favicon.svg"):
        shutil.copy(config.ROOT / "templates" / asset, out / asset)
    (out / "og").mkdir()
    seo.site_image(out / "og" / "site.png")
    seo.icons(out)

    sitemap_pages: list[tuple[str, str | None]] = []
    site_image = seo.page_url("og/site.png")

    def render(name: str, dest: str, depth: int = 0, lastmod: str | None = None,
               canonical: str | None = None, **ctx):
        ctx.setdefault("description", seo.SITE_DESCRIPTION)
        ctx.setdefault("og_image", site_image)
        root = ctx.pop("root", "../" * depth)
        html = env.get_template(name).render({**common, **ctx, "root": root,
                                              "canonical": canonical or seo.page_url(dest),
                                              "og_url": seo.page_url(dest)})
        if not ctx.get("noindex") and not canonical:
            sitemap_pages.append((dest, lastmod))
        path = out / dest
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(html)

    bills, value_options = bill_list(weeks, voters)
    this_week = current_monday()
    for b in bills:
        b["upcoming"] = b["week"] >= this_week
    # Newest first: a bill added this week goes to the top of "This week in the House".
    upcoming = sorted((b for b in bills if b["week"] >= this_week),
                      key=lambda b: str(b.get("analyzed_at") or ""), reverse=True)
    past = [b for b in bills if b["week"] < this_week]
    not_analyzed = sum(len(w.get("not_analyzed") or []) for w in weeks)
    split_counts = {k: sum(1 for b in past if b["split"] == k) for k in ("same", "differ", "opposite")}
    vote_counts = {v["id"]: {label: sum(1 for b in past if (b["by"].get(v["id"]) or {}).get("vote") == label)
                             for label in VOTE_CLASS} for v in voters}
    disagreements = sorted((b for b in bills if b["split"] != "same"),
                           key=lambda b: (b["split"] != "opposite", -b["compare"]["gap"]))
    newest = max((str(b.get("analyzed_at") or "")[:10] for b in bills), default="") or None
    render("index.html", "index.html", bills=past, upcoming=upcoming, this_week=this_week,
           all_bills=bills, value_options=value_options,
           charts={v["id"]: impact_chart(bills, v["id"]) for v in voters},
           chart_rows=CHART_ROWS, key_votes=KEY_VOTES, split_counts=split_counts, vote_counts=vote_counts,
           disagreements=disagreements, not_analyzed=not_analyzed, page_size=PAGE_SIZE,
           jsonld=seo.site_jsonld(), lastmod=newest)
    cat = identities.catalog()
    weights = []
    for c in cat["values"]:
        ws = [next((x["weight"] for x in v["current"]["criteria"] if x["id"] == c["id"]), 0) for v in voters]
        if any(ws):
            weights.append({"value": c, "weights": ws})
    weights.sort(key=lambda r: -max(r["weights"]))
    render("values.html", "values.html", catalog=cat, weights=weights,
           system_prompt=effects.render_system_prompt(
               cat, identities.scored_value_ids([identities.load(v["id"]) for v in voters])),
           impact_divisor=scoring.IMPACT_DIVISOR, size_points=scoring.SIZE_POINTS,
           description=("The values each Seat 536 AI persona weighs, how much, and where the weights "
                        "come from, plus exactly how a bill's effects become a vote."))
    for v in voters:
        vers = list(v["versions"])
        diffs = [values_diff(v["versions"][a], v["versions"][b]) for a, b in zip(vers, vers[1:])][::-1]
        render("voter.html", f'voters/{v["id"]}.html', depth=1, voter=v, values=v["current"],
               diffs=diffs, versions=vers[::-1], catalog=cat,
               description=seo.clip(f'{v["name"]} is an AI persona on Seat 536. {v["tagline"]} '
                                    f'See its values, weights and how they change.'))
    render("about.html", "about.html", corrections=corrections,
           description=("How Seat 536 picks House bills, analyzes them with AI and turns published "
                        "values into votes, what it doesn't do, and its corrections log."))
    for b in bills:
        dest = f'weeks/{b["week"]}/{b["slug"]}.html'
        img = f'og/{b["week"]}/{b["slug"]}.png'
        (out / img).parent.mkdir(parents=True, exist_ok=True)
        seo.bill_image(b, out / img)
        desc = seo.bill_description(b)
        render("bill.html", dest, depth=2, bill=b, catalog_by_id=cat["by_id"],
               page_title=seo.bill_title(b), description=desc, og_type="article",
               og_image=seo.page_url(img) + "?v=" + seo.card_token(b), og_image_alt=f'How AI personas would vote on {b["legis_num"]}',
               jsonld=seo.bill_jsonld(b, seo.page_url(dest), desc, seo.page_url(img)),
               lastmod=str(b.get("analyzed_at") or b["week"])[:10])
        # One page per persona vote, for that persona's X posts: the same bill page opened on
        # that persona, with a share card of its own. Canonical is the bill page.
        for v in b["votes"]:
            if b.get("status") != "published" or not v.get("vote") or not v.get("brief"):
                continue
            pdest = seo.persona_page(b, v["voter"]["id"])
            pimg = f'og/{b["week"]}/{b["slug"]}-{v["voter"]["id"]}.png'
            seo.persona_image(b, v, out / pimg)
            render("bill.html", pdest, depth=2, bill=b, catalog_by_id=cat["by_id"],
                   page_title=seo.persona_title(b, v),
                   description=seo.persona_description(b, v), og_type="article",
                   og_image=seo.page_url(pimg) + "?v=" + seo.card_token(b, v),
                   og_image_alt=f'How {v["voter"]["name"]} would vote on {b["legis_num"]}, and why',
                   canonical=seo.page_url(dest), force_voter=v["voter"]["id"])
    render("404.html", "404.html", root="/", noindex=True, description="This page doesn't exist on Seat 536.")
    (out / "sitemap.xml").write_text(seo.sitemap(sitemap_pages))
    (out / "robots.txt").write_text(seo.robots())

    # Raw data, so anyone can check the work.
    shutil.copytree(config.DATA_DIR, out / "data")
    shutil.copytree(config.VALUES_DIR, out / "values")
    (out / ".nojekyll").write_text("")
    # Custom domain. With Actions deploys GitHub reads the domain from the Pages
    # setting, not this file; it is kept so the build records where the site lives.
    (out / "CNAME").write_text(urlparse(config.SITE_URL).hostname + "\n")
    print(f"Built site with {len(bills)} bills and {len(voters)} voter(s) in {out}")
    return bills, voters


if __name__ == "__main__":
    build()
