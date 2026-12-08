"""Run the pipeline: schedule -> curation -> bill text -> analysis -> checks -> data files.

Usage:
  python -m seat536.run                  # this week (and next week from Friday on)
  python -m seat536.run --week 2026-12-01  # a specific week, e.g. to backfill
  python -m seat536.run --dry-run        # show which bills would be analyzed; no API calls
"""
from __future__ import annotations

import argparse
import hashlib
import json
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


def run_week(monday: date, client, identities: list[dict], member_names, usage, dry_run: bool) -> None:
    xml = house.fetch_schedule(monday)
    if xml is None:
        return
    items = house.parse_schedule(xml)
    picked = house.curate(items)
    week_dir = config.DATA_DIR / "weeks" / monday.isoformat()
    write_json(week_dir / "week.json", {
        "week_of": monday.isoformat(),
        "schedule_url": config.HOUSE_SCHEDULE_URL.format(d=monday.strftime("%Y%m%d")),
        "curation_rule": house.CURATION_RULE,
        "considered": [{"legis_num": i.legis_num, "title": i.title, "category": i.category,
                        "picked": i in picked} for i in items],
        "picked": [i.slug for i in picked],
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    print(f"Week of {monday}: {len(items)} items, {len(picked)} picked")

    for item in picked:
        print(f"  {item.legis_num}: {item.title[:70]}")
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
            run_bill(monday, item, got, ident, client, member_names, usage)


def run_bill(monday: date, item, got, ident: dict, client, member_names, usage) -> None:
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
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    weeks = [house.week_monday(date.fromisoformat(w)) for w in args.week] if args.week \
        else weeks_to_run(date.today())
    all_identities = [identities.load(i) for i in identities.ids()]
    usage = load_json(config.DATA_DIR / "usage.json", {})
    client = None
    member_names: list[str] = []
    if not args.dry_run:
        from . import auth, checks
        client = auth.make_client()
        member_names = checks.load_member_names()  # fail closed: no list, no run
    for monday in weeks:
        run_week(monday, client, all_identities, member_names, usage, args.dry_run)


if __name__ == "__main__":
    main()
