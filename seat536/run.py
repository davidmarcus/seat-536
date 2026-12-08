"""Run the pipeline: schedule -> curation -> bill text -> analysis -> checks -> data files.

Usage:
  python -m seat536.run                  # this week (and next week from Friday on)
  python -m seat536.run --week 2026-12-01  # a specific week, e.g. to backfill
  python -m seat536.run --dry-run        # show which bills would be analyzed; no API calls
  python -m seat536.run --weeks 2026-09-07..2026-11-23 --max-new 30 --run-budget 25
                                         # backfill: newest week first, stop after 30 new
                                         # analyses or $25 spent in this run
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from . import config, house, identities, scoring


def load_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def weeks_to_run(today: date) -> list[date]:
    monday = house.week_monday(today)
    weeks = [monday]
    if today.weekday() >= 4:  # Friday to Sunday: next week's schedule is usually posted
        weeks.append(monday + timedelta(days=7))
    return weeks


def month_spend(usage: dict, month: str) -> float:
    return usage.get(month, 0.0)


@dataclass
class RunLimits:
    """Caps for one run, used by backfills. Cached (unchanged) verdicts don't count."""
    max_new: int | None = None        # most new analyses (API calls) in this run
    budget_usd: float | None = None   # most spend in this run
    new: int = 0
    spent: float = 0.0

    def reached(self) -> str | None:
        if self.max_new is not None and self.new >= self.max_new:
            return f"run cap of {self.max_new} new analyses reached"
        if self.budget_usd is not None and self.spent >= self.budget_usd:
            return f"run budget of ${self.budget_usd:.2f} reached (spent ${self.spent:.2f})"
        return None


def parse_weeks(spec: str) -> list[date]:
    """'2026-09-07 2026-09-14', '2026-09-07,2026-09-14' or a range '2026-09-07..2026-11-23'.
    Returns Mondays, newest first, so a capped backfill keeps the most recent bills."""
    mondays: set[date] = set()
    for part in re.split(r"[\s,]+", spec.strip()):
        if not part:
            continue
        if ".." in part:
            a, b = (house.week_monday(date.fromisoformat(x)) for x in part.split(".."))
            if a > b:
                a, b = b, a
            while a <= b:
                mondays.add(a)
                a += timedelta(days=7)
        else:
            mondays.add(house.week_monday(date.fromisoformat(part)))
    return sorted(mondays, reverse=True)


def run_week(monday: date, client, identities: list[dict], member_names, usage, dry_run: bool,
             limits: RunLimits | None = None) -> None:
    limits = limits or RunLimits()
    if limits.reached():
        return
    got_schedule = house.fetch_schedule(monday)
    if got_schedule is None:
        return
    xml, schedule_url = got_schedule
    items = house.parse_schedule(xml)
    curated = house.curate(items)
    week_dir = config.DATA_DIR / "weeks" / monday.isoformat()
    # A bill listed in several weeks' schedules belongs to the latest one: earlier
    # listings were postponed. Skip it here if a later week already has it.
    later = {i.slug: w for i in curated if (w := later_week_with(i.slug, monday))}
    picked = [i for i in curated if i.slug not in later]
    print(f"Week of {monday}: {len(items)} items, {len(picked)} picked"
          + (f" ({len(later)} more belong to a later week)" if later else ""))

    done = []
    for item in picked:
        if limits.reached():
            print(f"  stopping: {limits.reached()}")
            break
        print(f"  {item.legis_num}: {item.title[:70]}")
        done.append(item)
        if dry_run:
            print(f"    text: {(house.choose_text_file(item) or {}).get('url')}")
            continue
        try:
            got = house.get_bill_text(item)
        except Exception as e:
            print(f"    could not fetch text: {e}")
            got = None
        if got is not None:
            (config.DATA_DIR / "texts" / monday.isoformat()).mkdir(parents=True, exist_ok=True)
        for ident in identities:
            run_bill(monday, item, got, ident, client, member_names, usage, limits)
        if not dry_run:
            move_from_earlier_weeks(item.slug, monday)

    meta = {
        "week_of": monday.isoformat(),
        "schedule_url": schedule_url,
        "curation_rule": house.CURATION_RULE,
        "considered": [{"legis_num": i.legis_num, "title": i.title, "category": i.category,
                        "picked": i in done} for i in items],
        "picked": [i.slug for i in done],
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if later:
        meta["moved_to_later_week"] = {slug: w.isoformat() for slug, w in later.items()}
    if len(done) < len(picked):
        # Only a capped backfill does this; say so rather than imply the rule left them out.
        meta["not_analyzed"] = [i.slug for i in picked if i not in done]
    write_json(week_dir / "week.json", meta)


def _week_dirs():
    root = config.DATA_DIR / "weeks"
    return sorted(p for p in root.iterdir() if (p / "week.json").exists()) if root.exists() else []


def later_week_with(slug: str, monday: date) -> date | None:
    """The latest week after `monday` whose published list already includes this bill."""
    for wdir in reversed(_week_dirs()):
        w = date.fromisoformat(wdir.name)
        if w > monday and slug in load_json(wdir / "week.json", {}).get("picked", []):
            return w
    return None


def earlier_verdict(slug: str, identity: str, monday: date, sha: str) -> tuple[str, dict] | None:
    for wdir in reversed(_week_dirs()):
        if wdir.name >= monday.isoformat():
            continue
        rec = load_json(wdir / identity / f"{slug}.json", None)
        if rec and rec.get("text_sha256") == sha and rec.get("status") in {"published", "held"}:
            return wdir.name, rec
    return None


def move_from_earlier_weeks(slug: str, monday: date) -> None:
    """Once this week has the bill, take it off earlier weeks' lists. Their verdict files
    stay on disk as history; the bill just shows once, in the week it came up."""
    for wdir in _week_dirs():
        w = date.fromisoformat(wdir.name)
        if w >= monday:
            continue
        meta = load_json(wdir / "week.json", {})
        if slug in meta.get("picked", []):
            meta["picked"].remove(slug)
            meta.setdefault("moved_to_later_week", {})[slug] = monday.isoformat()
            write_json(wdir / "week.json", meta)


def run_bill(monday: date, item, got, ident: dict, client, member_names, usage,
             limits: RunLimits | None = None) -> None:
    limits = limits or RunLimits()
    values = ident["values"]
    path = config.DATA_DIR / "weeks" / monday.isoformat() / ident["id"] / f"{item.slug}.json"
    old = load_json(path, None)
    base = {
        "legis_num": item.legis_num, "title": item.title, "category": item.category,
        "week_of": monday.isoformat(), "slug": item.slug,
        "identity": ident["id"],
        "values_version": values["version"],
        "prompt_sha256": hashlib.sha256(config.PROMPT_PATH.read_bytes()).hexdigest(),
    }
    if got is None:
        if not old:
            write_json(path, {**base, "status": "skipped",
                              "reason": "No machine-readable bill text was available."})
        return
    text, source_url = got
    sha = hashlib.sha256(text.encode()).hexdigest()
    # A verdict is never re-scored under newer values or a newer prompt. Only a new
    # version of the bill text gets a fresh analysis (under the current values).
    if old and old.get("text_sha256") == sha and old.get("status") in {"published", "held"}:
        print(f"    {ident['id']}: unchanged, skipping")
        return
    if not old:
        prior = earlier_verdict(item.slug, ident["id"], monday, sha)
        if prior:
            # Same text, scheduled again in a later week: carry the verdict over as is.
            write_json(path, {**prior[1], "week_of": monday.isoformat(),
                              "carried_from_week": prior[0]})
            print(f"    {ident['id']}: same text as week of {prior[0]}, carried over")
            return
    (config.DATA_DIR / "texts" / monday.isoformat() / f"{item.slug}.txt").write_text(text)
    base.update({"source_url": source_url, "text_sha256": sha, "text_chars": len(text),
                 "analyzed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "preliminary": True})
    if old and old.get("status") == "published":
        base["previous"] = {k: old.get(k) for k in ("analyzed_at", "text_sha256", "decision")}

    if len(text) / 4 > config.MAX_BILL_TOKENS:
        write_json(path, {**base, "status": "skipped",
                          "reason": "The bill is too long for this proof of concept to analyze in one pass."})
        return
    month = date.today().strftime("%Y-%m")
    if month_spend(usage, month) >= config.MONTHLY_BUDGET_USD:
        print("    monthly budget reached, stopping")
        write_json(path, {**base, "status": "skipped",
                          "reason": "The monthly analysis budget was reached."})
        return

    from .analyze import analyze_bill
    record = analyze_bill(client, values, item.legis_num, item.title, text, member_names)
    limits.new += 1
    limits.spent += record["cost_usd"]
    usage[month] = round(month_spend(usage, month) + record["cost_usd"], 4)
    write_json(config.DATA_DIR / "usage.json", usage)
    if record["status"] == "published":
        record["decision"] = scoring.decide(record["analysis"], values)
    write_json(path, {**base, **record})
    print(f"    {ident['id']}: {record['status']}, ${record['cost_usd']:.2f}"
          + (f", vote {record['decision']['vote']}" if record.get("decision") else ""))


def recheck_held(identity_list: list[dict], member_names) -> None:
    """Re-run today's checks on the stored output of held verdicts. When a check was
    wrong (say, a quote that is in the bill but was missed), the same analysis is
    published as it was written: no new model call, no re-scoring. Logged as a correction."""
    from . import checks
    from .analyze import structural_errors
    by_id = {i["id"]: i for i in identity_list}
    for path in sorted((config.DATA_DIR / "weeks").glob("*/*/*.json")):
        rec = load_json(path, None)
        if not rec or rec.get("status") != "held" or rec.get("identity") not in by_id:
            continue
        text_path = config.DATA_DIR / "texts" / rec["week_of"] / f"{rec['slug']}.txt"
        if not text_path.exists():
            continue
        text = text_path.read_text()
        if hashlib.sha256(text.encode()).hexdigest() != rec.get("text_sha256"):
            continue
        values = by_id[rec["identity"]]["versions"].get(rec["values_version"])
        if not values:
            continue
        for i in range(len(rec.get("attempts", [])) - 1, -1, -1):
            att = rec["attempts"][i]
            if att.get("stop_reason") != "end_turn":
                continue
            try:
                analysis = json.loads(att["raw_output"])
            except (json.JSONDecodeError, KeyError):
                continue
            errors = (structural_errors(analysis, values) + checks.check_quotes(analysis, text)
                      + checks.check_people(analysis, member_names, rec["title"]))
            if errors:
                continue
            rec.update({"status": "published", "analysis": analysis,
                        "decision": scoring.decide(analysis, values),
                        "rechecked": {"date": date.today().isoformat(), "attempt": i + 1,
                                      "old_errors": att.get("errors", [])}})
            att["errors"] = []
            write_json(path, rec)
            log = load_json(config.DATA_DIR / "corrections.json", [])
            log.insert(0, {"date": date.today().isoformat(),
                           "bill": f"{rec['legis_num']} (week of {rec['week_of']})",
                           "correction": "This analysis was held because an automated check said "
                           "a quote was not in the bill. The check was wrong: the quote is in the "
                           "bill, split by a printed line number. With the check fixed, the same "
                           "analysis, unchanged and not re-scored, is now published."})
            write_json(config.DATA_DIR / "corrections.json", log)
            print(f"Re-checked {path.relative_to(config.DATA_DIR)}: now published "
                  f"({rec['decision']['vote']})")
            break


def rescore(spec: str, ident: dict, client, member_names, usage, note: str) -> None:
    """Re-analyze one published bill (WEEK/SLUG) under the current values, from the stored
    text. Only for a correction the project has decided on and logs; never routine. The
    old verdict stays in place unless the new analysis passes every check."""
    week, slug = spec.strip("/").split("/")
    path = config.DATA_DIR / "weeks" / week / ident["id"] / f"{slug}.json"
    old = load_json(path, None)
    text_path = config.DATA_DIR / "texts" / week / f"{slug}.txt"
    if not old or old.get("status") != "published" or not text_path.exists():
        print(f"Re-score {spec}: no published verdict with stored text, skipping")
        return
    text = text_path.read_text()
    if hashlib.sha256(text.encode()).hexdigest() != old.get("text_sha256"):
        print(f"Re-score {spec}: stored text doesn't match the verdict, skipping")
        return
    values = ident["values"]
    if old.get("values_version") == values["version"]:
        print(f"Re-score {spec}: already under values {values['version']}, skipping")
        return
    month = date.today().strftime("%Y-%m")
    if month_spend(usage, month) >= config.MONTHLY_BUDGET_USD:
        print(f"Re-score {spec}: monthly budget reached, skipping")
        return
    from .analyze import analyze_bill
    record = analyze_bill(client, values, old["legis_num"], old["title"], text, member_names)
    usage[month] = round(month_spend(usage, month) + record["cost_usd"], 4)
    write_json(config.DATA_DIR / "usage.json", usage)
    if record["status"] != "published":
        print(f"Re-score {spec}: new analysis held by checks (${record['cost_usd']:.2f}); old verdict kept")
        return
    record["decision"] = scoring.decide(record["analysis"], values)
    keep = {k: old[k] for k in ("legis_num", "title", "category", "week_of", "slug", "identity",
                                "source_url", "text_sha256", "text_chars", "preliminary") if k in old}
    new = {**keep, "values_version": values["version"],
           "prompt_sha256": hashlib.sha256(config.PROMPT_PATH.read_bytes()).hexdigest(),
           "analyzed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "rescored": {"note": note, "previous": {k: old.get(k) for k in
                        ("analyzed_at", "values_version", "decision")}},
           **record}
    write_json(path, new)
    log = load_json(config.DATA_DIR / "corrections.json", [])
    log.insert(0, {"date": date.today().isoformat(),
                   "bill": f"{old['legis_num']} (week of {week})",
                   "correction": f"{note} Before: {old['decision']['vote']} under values "
                                 f"v{old['values_version']}. After: {record['decision']['vote']} "
                                 f"under v{values['version']}. The earlier record remains in the "
                                 "project's Git history."})
    write_json(config.DATA_DIR / "corrections.json", log)
    print(f"Re-score {spec}: {old['decision']['vote']} -> {record['decision']['vote']}, "
          f"${record['cost_usd']:.2f}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--week", action="append", help="Monday of a week, YYYY-MM-DD (repeatable)")
    ap.add_argument("--weeks", help="Several weeks: Mondays separated by spaces or commas, "
                    "or a range START..END. Processed newest first.")
    ap.add_argument("--max-new", type=int, help="Stop after this many new analyses")
    ap.add_argument("--run-budget", type=float, help="Stop once this run has spent this many USD")
    ap.add_argument("--rescore", action="append", default=[],
                    help="WEEK/SLUG of a published verdict to re-analyze under the current "
                    "values (a logged correction; repeatable). Runs only these, no weeks.")
    ap.add_argument("--rescore-note", default="", help="Why, for the corrections log")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if args.weeks:
        weeks = parse_weeks(args.weeks)
    elif args.week:
        weeks = [house.week_monday(date.fromisoformat(w)) for w in args.week]
    else:
        weeks = weeks_to_run(date.today())
    limits = RunLimits(max_new=args.max_new, budget_usd=args.run_budget)
    all_identities = [identities.load(i) for i in identities.ids()]
    usage = load_json(config.DATA_DIR / "usage.json", {})
    client = None
    member_names: list[str] = []
    if not args.dry_run:
        from . import auth, checks
        client = auth.make_client()
        member_names = checks.load_member_names()  # fail closed: no list, no run
        recheck_held(all_identities, member_names)
    if args.rescore:
        if args.dry_run or not args.rescore_note:
            raise SystemExit("--rescore needs --rescore-note and can't be a dry run")
        for spec in args.rescore:
            for ident in all_identities:
                rescore(spec, ident, client, member_names, usage, args.rescore_note)
        return
    for monday in weeks:
        run_week(monday, client, all_identities, member_names, usage, args.dry_run, limits)
    if limits.new:
        print(f"This run: {limits.new} new analyses, ${limits.spent:.2f}")


if __name__ == "__main__":
    main()
