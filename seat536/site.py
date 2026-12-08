"""Build the static site from data/ into _site/."""
from __future__ import annotations

import json
import shutil

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import analyze, config, house, scoring

VOTE_CLASS = {"Yes": "yes", "No": "no", "Abstain": "abstain"}


def _names(rows: list[dict]) -> str:
    names = [r["name"] for r in rows]
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def brief(bill: dict, criteria_by_id: dict) -> dict:
    """A short, code-generated account of how the verdict was reached.

    Built only from the published scores and weights, so it can never disagree with the vote.
    """
    decision = bill["decision"]
    rows = []
    for r in decision["rows"]:
        if not r["affected"]:
            continue
        crit = criteria_by_id.get(r["id"], {"name": r["id"]})
        rows.append({**r, "name": crit["name"], "pull": r["weight"] * r["score"]})
    # Strongest pull first, so the chips read in order of influence.
    rows.sort(key=lambda r: (-abs(r["pull"]), -r["weight"]))
    helps = [r for r in rows if r["score"] > 0]
    hurts = [r for r in rows if r["score"] < 0]
    mixed = [r for r in rows if r["score"] == 0]

    parts = []
    if not rows:
        parts.append("The bill doesn't materially affect any value in the constitution.")
    else:
        if helps:
            parts.append(f"Helps {_names(helps)}.")
        if hurts:
            parts.append(f"Hurts {_names(hurts)}.")
        if mixed:
            parts.append(f"Mixed effect on {_names(mixed)}.")
    score = decision.get("score")
    vote = decision["vote"]
    if score is None:
        why = "With nothing to weigh, Seat 536 abstains."
    elif vote == "Yes":
        why = f"Weighted together, the score is {score:+.2f}, above the +{scoring.YES_THRESHOLD} bar for Yes."
    elif vote == "No" and score <= scoring.NO_THRESHOLD:
        why = f"Weighted together, the score is {score:+.2f}, below the {scoring.NO_THRESHOLD} bar for No."
    else:
        why = (f"Weighted together, the score is {score:+.2f}, between {scoring.NO_THRESHOLD} and "
               f"+{scoring.YES_THRESHOLD}: too close to call.")
    rights = (bill.get("analysis") or {}).get("rights_floor", {}).get("concern", "none")
    if decision.get("rights_override"):
        why += (" A serious constitutional rights concern makes it a No regardless."
                if rights == "serious" else
                " A possible constitutional rights concern lowers it to Abstain.")
    if score is None:
        short = "Nothing to weigh."
    else:
        short = f"Score {score:+.2f}" + {"Yes": f", above the +{scoring.YES_THRESHOLD} bar for Yes.",
                                         "No": f", below the {scoring.NO_THRESHOLD} bar for No.",
                                         "Abstain": ": too close to call."}[vote]
    if decision.get("rights_override"):
        short += " Rights floor applied."
    gauge = None if score is None else max(0.0, min(100.0, (score + 2) / 4 * 100))
    return {"effects": " ".join(parts), "why": why, "short": short, "helps": helps, "hurts": hurts,
            "mixed": mixed, "gauge": gauge,
            "bottom_line": (bill.get("analysis") or {}).get("verdict_brief")}


def load_weeks() -> list[dict]:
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
            p = wdir / f"{slug}.json"
            if p.exists():
                bills.append(json.loads(p.read_text()))
        meta["bills"] = bills
        weeks.append(meta)
    return weeks


def tally(weeks: list[dict]) -> dict:
    t = {"Yes": 0, "No": 0, "Abstain": 0}
    for w in weeks:
        for b in w["bills"]:
            if b.get("status") == "published":
                t[b["decision"]["vote"]] += 1
    return t


def build() -> None:
    constitution = json.loads(config.CONSTITUTION_PATH.read_text())
    criteria_by_id = {c["id"]: c for c in constitution["criteria"]}
    corrections = json.loads((config.DATA_DIR / "corrections.json").read_text())
    weeks = load_weeks()
    for w in weeks:
        for b in w["bills"]:
            if b.get("status") == "published":
                b["brief"] = brief(b, criteria_by_id)

    env = Environment(loader=FileSystemLoader(config.TEMPLATE_DIR),
                      autoescape=select_autoescape(["html"]))
    common = {
        "site_name": config.SITE_NAME, "site_url": config.SITE_URL, "repo_url": config.REPO_URL,
        "author": config.AUTHOR_NAME, "constitution": constitution, "vote_class": VOTE_CLASS,
        "model": config.MODEL, "effort": config.EFFORT, "criteria_by_id": criteria_by_id,
        "curation_rule": house.CURATION_RULE, "identity": config.IDENTITY,
        "yes_threshold": scoring.YES_THRESHOLD, "no_threshold": scoring.NO_THRESHOLD,
    }

    out = config.SITE_DIR
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copy(config.ROOT / "templates" / "style.css", out / "style.css")

    def render(name: str, dest: str, depth: int = 0, **ctx):
        html = env.get_template(name).render(**common, **ctx, root="../" * depth)
        path = out / dest
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(html)

    render("index.html", "index.html", weeks=weeks, tally=tally(weeks))
    render("constitution.html", "constitution.html",
           system_prompt=analyze.render_system_prompt(constitution))
    render("about.html", "about.html", corrections=corrections)
    for w in weeks:
        for b in w["bills"]:
            render("bill.html", f'weeks/{w["week_of"]}/{b["slug"]}.html', depth=2, bill=b, week=w)

    # Raw data, so anyone can check the work.
    shutil.copytree(config.DATA_DIR, out / "data")
    shutil.copytree(config.ROOT / "constitution", out / "constitution")
    (out / ".nojekyll").write_text("")
    print(f"Built site with {sum(len(w['bills']) for w in weeks)} bills in {out}")


if __name__ == "__main__":
    build()
