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
    xml = house.fetch_schedule(monday)
    if xml is None:
        return
    items = house.parse_schedule(xml)
    picked = house.curate(items)
    week_dir = config.DATA_DIR / "weeks" / monday.isoformat()
    print(f"Week of {monday}: {len(items)} items, {len(picked)} picked")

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

    meta = {
        "week_of": monday.isoformat(),
        "schedule_url": config.HOUSE_SCHEDULE_URL.format(d=monday.strftime("%Y%m%d")),
        "curation_rule": house.CURATION_RULE,
        "considered": [{"legis_num": i.legis_num, "title": i.title, "category": i.category,
                        "picked": i in done} for i in items],
        "picked": [i.slug for i in done],
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if len(done) < len(picked):
        # Only a capped backfill does this; say so rather than imply the rule left them out.
        meta["not_analyzed"] = [i.slug for i in picked if i not in done]
    write_json(week_dir / "week.json", meta)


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


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--week", action="append", help="Monday of a week, YYYY-MM-DD (repeatable)")
    ap.add_argument("--weeks", help="Several weeks: Mondays separated by spaces or commas, "
                    "or a range START..END. Processed newest first.")
    ap.add_argument("--max-new", type=int, help="Stop after this many new analyses")
    ap.add_argument("--run-budget", type=float, help="Stop once this run has spent this many USD")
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
    for monday in weeks:
        run_week(monday, client, all_identities, member_names, usage, args.dry_run, limits)
    if limits.new:
        print(f"This run: {limits.new} new analyses, ${limits.spent:.2f}")


if __name__ == "__main__":
    main()
