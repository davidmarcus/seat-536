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


def build() -> None:
    constitution = json.loads(config.CONSTITUTION_PATH.read_text())
    criteria_by_id = {c["id"]: c for c in constitution["criteria"]}
    corrections = json.loads((config.DATA_DIR / "corrections.json").read_text())
    weeks = load_weeks()

    env = Environment(loader=FileSystemLoader(config.TEMPLATE_DIR),
                      autoescape=select_autoescape(["html"]))
    common = {
        "site_name": config.SITE_NAME, "site_url": config.SITE_URL, "repo_url": config.REPO_URL,
        "author": config.AUTHOR_NAME, "constitution": constitution, "vote_class": VOTE_CLASS,
        "model": config.MODEL, "effort": config.EFFORT, "criteria_by_id": criteria_by_id,
        "curation_rule": house.CURATION_RULE,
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

    render("index.html", "index.html", weeks=weeks)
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
