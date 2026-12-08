"""Build the static site from data/ into _site/."""
from __future__ import annotations

import json
import shutil

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import analyze, config, house

VOTE_CLASS = {"Yes": "yes", "No": "no", "Abstain": "abstain"}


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


# Records written before "constitution" was renamed to "values".
LEGACY_VERSIONS = {"1.0.0": "2026.1"}


def load_all_values() -> dict[str, dict]:
    """Every published values version, oldest first, keyed by version."""
    out = {}
    for path in sorted(config.VALUES_DIR.glob("*.json"), key=lambda p: [int(x) for x in p.stem.split(".")]):
        v = json.loads(path.read_text())
        out[v["version"]] = v
    return out


def values_diff(old: dict, new: dict) -> dict:
    """What changed between two values versions: criteria added, removed, reweighted or reworded."""
    a = {c["id"]: c for c in old["criteria"]}
    b = {c["id"]: c for c in new["criteria"]}
    changed = []
    for cid in a.keys() & b.keys():
        x, y = a[cid], b[cid]
        if x["weight"] != y["weight"] or x["question"] != y["question"] or x["name"] != y["name"]:
            changed.append({"old": x, "new": y,
                            "weight_changed": x["weight"] != y["weight"],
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
    all_values = load_all_values()
    values = all_values[config.VALUES_VERSION]
    criteria_by_id = {c["id"]: c for c in values["criteria"]}
    versions = list(all_values)
    diffs = [values_diff(all_values[a], all_values[b]) for a, b in zip(versions, versions[1:])][::-1]
    corrections = json.loads((config.DATA_DIR / "corrections.json").read_text())
    weeks = load_weeks()

    env = Environment(loader=FileSystemLoader(config.TEMPLATE_DIR),
                      autoescape=select_autoescape(["html"]))
    common = {
        "site_name": config.SITE_NAME, "site_url": config.SITE_URL, "repo_url": config.REPO_URL,
        "author": config.AUTHOR_NAME, "values": values, "vote_class": VOTE_CLASS,
        "model": config.MODEL, "effort": config.EFFORT, "criteria_by_id": criteria_by_id,
        "curation_rule": house.CURATION_RULE,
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

    render("index.html", "index.html", weeks=weeks)
    render("values.html", "values.html", diffs=diffs, versions=versions[::-1],
           system_prompt=analyze.render_system_prompt(values))
    render("about.html", "about.html", corrections=corrections)
    for w in weeks:
        for b in w["bills"]:
            # Show each verdict against the values version it was actually scored with.
            ver = b.get("values_version") or LEGACY_VERSIONS.get(b.get("constitution_version"))
            used = all_values.get(ver, values)
            render("bill.html", f'weeks/{w["week_of"]}/{b["slug"]}.html', depth=2, bill=b, week=w,
                   bill_values=used, criteria_by_id={c["id"]: c for c in used["criteria"]})

    # Raw data, so anyone can check the work.
    shutil.copytree(config.DATA_DIR, out / "data")
    shutil.copytree(config.VALUES_DIR, out / "values")
    (out / ".nojekyll").write_text("")
    print(f"Built site with {sum(len(w['bills']) for w in weeks)} bills in {out}")


if __name__ == "__main__":
    build()
