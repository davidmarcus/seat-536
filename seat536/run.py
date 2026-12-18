"""Run the pipeline: schedule -> curation -> bill text -> pass 1 (effects, model) -> checks
-> pass 2 (each voter's verdict, code) -> data files.

Usage:
  python -m seat536.run                  # this week (and next week from Friday on)
  python -m seat536.run --week 2026-12-01  # a specific week, e.g. to backfill
  python -m seat536.run --dry-run        # show which bills would be analyzed; no API calls
  python -m seat536.run --weeks 2026-09-07..2026-11-23 --max-new 30 --run-budget 25
                                         # backfill: newest week first, stop after 30 new
                                         # analyses or $25 spent in this run
  python -m seat536.run --migrate        # one-time: move verdicts from the one-pass method
                                         # to the two-pass method (logged correction)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from . import config, effects, house, identities, outcomes, scoring


def load_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def weeks_to_run(today: date) -> list[date]:
    monday = house.week_monday(today)
    weeks = [monday]
    if today.weekday() == 0:
        # Last week again: a suspension bill voted on after Friday's last run is picked
        # up now. Bills already analyzed cost nothing.
        weeks.insert(0, monday - timedelta(days=7))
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
    rollcalls = outcomes.load_all()
    curated = house.curate(items, voted=lambda i: outcomes.find_vote(i.legis_num, rollcalls) is not None)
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
        run_bill(monday, item, got, identities, client, member_names, usage, limits)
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


def is_two_pass(rec: dict | None) -> bool:
    return bool(rec) and "effects_sha256" in rec


def earlier_verdict(slug: str, identity: str, monday: date, sha: str) -> tuple[str, dict] | None:
    for wdir in reversed(_week_dirs()):
        if wdir.name >= monday.isoformat():
            continue
        rec = load_json(wdir / identity / f"{slug}.json", None)
        if (rec and is_two_pass(rec) and rec.get("text_sha256") == sha
                and rec.get("status") in {"published", "held"}):
            return wdir.name, rec
    return None


def earlier_verdict_same_file(item, identity: str, monday: date) -> tuple[str, dict] | None:
    names = {house.file_name(f["url"]) for f in item.files if f.get("url")}
    for wdir in reversed(_week_dirs()):
        if wdir.name >= monday.isoformat():
            continue
        rec = load_json(wdir / identity / f"{item.slug}.json", None)
        if (rec and is_two_pass(rec) and rec.get("status") in {"published", "held"}
                and house.file_name(rec.get("source_url", "")) in names):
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


# --- pass 1: effects, shared by every voter, cached by bill text ---

def is_giant(text: str) -> bool:
    """Too long for one pass: analyzed in parts (seat536/giant.py)."""
    return len(text) / 4 > config.MAX_BILL_TOKENS


def effects_path(sha: str):
    return config.DATA_DIR / "effects" / f"{sha[:16]}.json"


def get_effects(meta: dict, text: str, sha: str, all_identities: list[dict], client, member_names,
                usage: dict, limits: "RunLimits") -> dict | None:
    """The pass-1 record for this text: from the cache, or a new model call. None if a budget
    stops it. A cached record is never redone, so verdicts built on it stay stable."""
    path = effects_path(sha)
    cached = load_json(path, None)
    if cached and cached.get("text_sha256") == sha and cached.get("status") in {"published", "held"}:
        return cached
    if limits.reached():
        return None
    month = date.today().strftime("%Y-%m")
    if month_spend(usage, month) >= config.MONTHLY_BUDGET_USD:
        print("    monthly budget reached, stopping")
        return None
    cat = identities.catalog()
    value_ids = identities.scored_value_ids(all_identities)
    if is_giant(text):
        from . import giant
        cap = config.GIANT_BILL_CAP_USD
        cap = min(cap, config.MONTHLY_BUDGET_USD - month_spend(usage, month))
        if limits.budget_usd is not None:
            cap = min(cap, limits.budget_usd - limits.spent)
        record = giant.score_giant(client, cat, value_ids, meta["legis_num"], meta["title"], text,
                                   member_names, cap_usd=round(cap, 2),
                                   checkpoint=config.DATA_DIR / "effects" / "parts" / f"{sha[:16]}.json")
    else:
        record = effects.score_bill(client, cat, value_ids, meta["legis_num"], meta["title"], text,
                                    member_names)
    run_cost = record.get("run_cost_usd", record["cost_usd"])
    limits.new += 1
    limits.spent += run_cost
    usage[month] = round(month_spend(usage, month) + run_cost, 4)
    write_json(config.DATA_DIR / "usage.json", usage)
    if record["status"] in ("over_budget", "interrupted"):
        # Nothing to publish and nothing cached: the bill is tried again later. Finished parts
        # of a giant bill are kept in data/effects/parts/ and not paid for again.
        print(f"    pass 1 not finished: {record['reason']} (spent ${record['cost_usd']:.2f})")
        return None
    full = {"legis_num": meta["legis_num"], "title": meta["title"], "text_sha256": sha,
            "text_path": meta.get("text_path"), "source_url": meta.get("source_url"),
            "catalog_version": cat["version"], "values_considered": value_ids,
            "prompt_sha256": effects.prompt_sha256(),
            "analyzed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **record}
    write_json(path, full)
    print(f"    pass 1: {record['status']}, ${record['cost_usd']:.2f}")
    return full


# --- pass 2: one voter's verdict, code only ---

def verdict(base: dict, fx: dict, ident: dict) -> dict:
    values = ident["values"]
    rec = {**base, "identity": ident["id"], "values_version": values["version"],
           "effects_sha256": fx["text_sha256"],
           "effects_file": f"effects/{fx['text_sha256'][:16]}.json",
           "status": fx["status"], "cost_usd": fx.get("cost_usd", 0)}
    if fx["status"] == "published":
        rec["decision"] = scoring.decide(fx["analysis"], values, fx.get("values_considered"))
    return rec


def run_bill(monday: date, item, got, all_identities: list[dict], client, member_names, usage,
             limits: RunLimits | None = None) -> None:
    limits = limits or RunLimits()
    week_dir = config.DATA_DIR / "weeks" / monday.isoformat()
    base = {"legis_num": item.legis_num, "title": item.title, "category": item.category,
            "week_of": monday.isoformat(), "slug": item.slug}
    pending = []
    for ident in all_identities:
        path = week_dir / ident["id"] / f"{item.slug}.json"
        old = load_json(path, None)
        if got is None:
            prior = None if (old and old.get("status") != "skipped") else \
                earlier_verdict_same_file(item, ident["id"], monday)
            if prior:
                # The text couldn't be fetched this time, but an earlier week analyzed the
                # same listed file: show that verdict rather than Skipped.
                write_json(path, {**prior[1], "week_of": monday.isoformat(),
                                  "carried_from_week": prior[0]})
                print(f"    {ident['id']}: text unavailable; same file as week of {prior[0]}, carried over")
                continue
            if not old:
                write_json(path, {**base, "identity": ident["id"],
                                  "values_version": ident["values"]["version"], "status": "skipped",
                                  "reason": "No machine-readable bill text was available."})
            continue
        sha = hashlib.sha256(got[0].encode()).hexdigest()
        # A verdict is never re-decided under newer values or a newer prompt. Only a new
        # version of the bill text gets a fresh analysis (under the current values).
        if old and old.get("text_sha256") == sha and old.get("status") in {"published", "held"}:
            print(f"    {ident['id']}: unchanged, skipping")
            continue
        if not old or old.get("status") == "skipped":
            prior = earlier_verdict(item.slug, ident["id"], monday, sha)
            if prior:
                # Same text, scheduled again in a later week: carry the verdict over as is.
                write_json(path, {**prior[1], "week_of": monday.isoformat(),
                                  "carried_from_week": prior[0]})
                print(f"    {ident['id']}: same text as week of {prior[0]}, carried over")
                continue
        pending.append((ident, path, old))
    if not pending:
        return

    text, source_url = got
    sha = hashlib.sha256(text.encode()).hexdigest()
    text_path = config.DATA_DIR / "texts" / monday.isoformat() / f"{item.slug}.txt"
    text_path.parent.mkdir(parents=True, exist_ok=True)
    text_path.write_text(text)
    base.update({"source_url": source_url, "text_sha256": sha, "text_chars": len(text),
                 "analyzed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "preliminary": True})

    def skip(reason: str):
        for ident, path, _ in pending:
            write_json(path, {**base, "identity": ident["id"],
                              "values_version": ident["values"]["version"],
                              "status": "skipped", "reason": reason})

    meta = {**base, "text_path": str(text_path.relative_to(config.DATA_DIR))}
    fx = get_effects(meta, text, sha, all_identities, client, member_names, usage, limits)
    if fx is None:
        if month_spend(usage, date.today().strftime("%Y-%m")) >= config.MONTHLY_BUDGET_USD:
            skip("The monthly analysis budget was reached.")
        elif is_giant(text):
            skip("This very long bill is analyzed in parts, and the analysis didn't finish in "
                 "this run (budget left this month, or a connection problem). It will be finished "
                 "in a later run.")
        return
    for ident, path, old in pending:
        rec = verdict(base, fx, ident)
        if old and old.get("status") == "published":
            rec["previous"] = {k: old.get(k) for k in ("analyzed_at", "text_sha256", "decision")}
        write_json(path, rec)
        print(f"    {ident['id']}: {rec['status']}"
              + (f", vote {rec['decision']['vote']}" if rec.get("decision") else ""))


def log_correction(bill: str, text: str) -> None:
    log = load_json(config.DATA_DIR / "corrections.json", [])
    log.insert(0, {"date": date.today().isoformat(), "bill": bill, "correction": text})
    write_json(config.DATA_DIR / "corrections.json", log)


def recheck_held(identity_list: list[dict], member_names) -> None:
    """Re-run today's checks on the stored output of held pass-1 records. When a check was
    wrong (say, a quote that is in the bill but was missed), the same analysis is published
    as it was written: no new model call. Verdicts that were held on it are then decided by
    pass 2, and the change is logged as a correction."""
    root = config.DATA_DIR / "effects"
    for path in sorted(root.glob("*.json")) if root.exists() else []:
        fx = load_json(path, None)
        if not fx or fx.get("status") != "held" or not fx.get("text_path"):
            continue
        text_path = config.DATA_DIR / fx["text_path"]
        if not text_path.exists():
            continue
        text = text_path.read_text()
        if hashlib.sha256(text.encode()).hexdigest() != fx.get("text_sha256"):
            continue
        value_ids = fx.get("values_considered") or []
        for i in range(len(fx.get("attempts", [])) - 1, -1, -1):
            att = fx["attempts"][i]
            if att.get("stop_reason") != "end_turn":
                continue
            try:
                analysis = json.loads(att["raw_output"])
            except (json.JSONDecodeError, KeyError):
                continue
            if effects.check(analysis, value_ids, text, member_names, fx["title"]):
                continue
            fx.update({"status": "published", "analysis": analysis,
                       "rechecked": {"date": date.today().isoformat(), "attempt": i + 1,
                                     "old_errors": att.get("errors", [])}})
            att["errors"] = []
            write_json(path, fx)
            by_id = {x["id"]: x for x in identity_list}
            for vpath in sorted((config.DATA_DIR / "weeks").glob("*/*/*.json")):
                rec = load_json(vpath, None)
                if (not rec or rec.get("status") != "held" or rec.get("effects_sha256") != fx["text_sha256"]
                        or rec.get("identity") not in by_id):
                    continue
                values = by_id[rec["identity"]]["versions"].get(rec["values_version"])
                if not values:
                    continue
                rec.update({"status": "published", "rechecked": fx["rechecked"],
                            "decision": scoring.decide(analysis, values, value_ids)})
                write_json(vpath, rec)
                log_correction(f"{rec['legis_num']} (week of {rec['week_of']})",
                               "This analysis was held because an automated check failed. The check "
                               "was wrong, so the same analysis, unchanged and not re-scored, is now "
                               "published.")
                print(f"Re-checked {vpath.relative_to(config.DATA_DIR)}: now published "
                      f"({rec['decision']['vote']})")
            break


def rescore(spec: str, ident: dict, note: str) -> None:
    """Re-decide one published verdict (WEEK/SLUG) under the voter's current values, from its
    stored effects. Pass 2 only: no model call, no cost. Only for a correction the project has
    decided on and logs; never routine."""
    week, slug = spec.strip("/").split("/")
    path = config.DATA_DIR / "weeks" / week / ident["id"] / f"{slug}.json"
    old = load_json(path, None)
    if not old or old.get("status") != "published" or not is_two_pass(old):
        print(f"Re-score {spec}: no published two-pass verdict, skipping")
        return
    fx = load_json(effects_path(old["effects_sha256"]), None)
    if not fx or fx.get("status") != "published":
        print(f"Re-score {spec}: effects missing, skipping")
        return
    values = ident["values"]
    decision = scoring.decide(fx["analysis"], values, fx.get("values_considered"))
    new = {**old, "values_version": values["version"], "decision": decision,
           "rescored": {"date": date.today().isoformat(), "note": note,
                        "previous": {k: old.get(k) for k in ("values_version", "decision")}}}
    write_json(path, new)
    log_correction(f"{old['legis_num']} (week of {week})",
                   f"{note} Before: {old['decision']['vote']} under values v{old['values_version']}. "
                   f"After: {decision['vote']} under v{values['version']}. The earlier record "
                   "remains in the project's Git history.")
    print(f"Re-score {spec}: {old['decision']['vote']} -> {decision['vote']}")


MIGRATION_NOTE = (
    "Seat 536 moved to a two-pass method. Before, the model scored each bill directly against "
    "the Popularist's values. Now the model scores each bill once against a shared catalog of "
    "values, including how big each effect is (pass 1), and code turns those effects into each "
    "voter's verdict and impact (pass 2). Each bill was re-analyzed once, from the same stored "
    "text, under values v{version}, which has the same values and relative weights as before. "
    "Verdicts that changed: {changes}. The earlier records remain in the project's Git history.")


def migrate(all_identities: list[dict], client, member_names, usage, limits: RunLimits) -> None:
    """One-time move of every shown verdict from the one-pass method to two passes. A verdict
    is replaced only when its new analysis passes every check; otherwise the old one stays.
    Logged as one correction listing the verdicts that changed."""
    changes, done = [], 0
    for wdir in reversed(_week_dirs()):
        picked = load_json(wdir / "week.json", {}).get("picked", [])
        for slug in picked:
            for ident in all_identities:
                path = wdir / ident["id"] / f"{slug}.json"
                old = load_json(path, None)
                if not old or is_two_pass(old) or old.get("status") not in {"published", "held"}:
                    continue
                text_path = config.DATA_DIR / "texts" / wdir.name / f"{slug}.txt"
                if not text_path.exists():
                    print(f"Migrate {wdir.name}/{slug}: no stored text, kept as is")
                    continue
                text = text_path.read_text()
                sha = hashlib.sha256(text.encode()).hexdigest()
                if sha != old.get("text_sha256"):
                    print(f"Migrate {wdir.name}/{slug}: stored text doesn't match, kept as is")
                    continue
                print(f"Migrate {wdir.name}/{slug}")
                meta = {"legis_num": old["legis_num"], "title": old["title"],
                        "source_url": old.get("source_url"),
                        "text_path": str(text_path.relative_to(config.DATA_DIR))}
                fx = get_effects(meta, text, sha, all_identities, client, member_names, usage, limits)
                if fx is None:
                    print(f"  stopping: {limits.reached() or 'monthly budget reached'}")
                    _log_migration(changes, done, all_identities)
                    return
                if fx["status"] != "published" and old["status"] == "published":
                    print("  new analysis held by checks; old verdict kept")
                    continue
                keep = {k: old[k] for k in ("legis_num", "title", "category", "week_of", "slug",
                                            "source_url", "text_sha256", "text_chars", "preliminary",
                                            "carried_from_week") if k in old}
                rec = verdict({**keep, "analyzed_at": fx["analyzed_at"]}, fx, ident)
                prev = old.get("decision") or {}
                rec["migrated"] = {"date": date.today().isoformat(),
                                   "previous": {"values_version": old.get("values_version"),
                                                "analyzed_at": old.get("analyzed_at"),
                                                "status": old.get("status"),
                                                "vote": prev.get("vote"), "score": prev.get("score")}}
                write_json(path, rec)
                done += 1
                new_vote = (rec.get("decision") or {}).get("vote", "held")
                if new_vote != prev.get("vote"):
                    changes.append(f"{old['legis_num']} {prev.get('vote') or 'held'} to {new_vote}")
                print(f"  {prev.get('vote')} -> {new_vote}")
    _log_migration(changes, done, all_identities)


def add_horizons(client, usage: dict, limits: RunLimits) -> None:
    """One-time: tag each effect in pass-1 records made before horizons existed. Cheap: it reads
    the stored analysis, not the bill text."""
    from . import horizons
    cat = identities.catalog()
    month = date.today().strftime("%Y-%m")
    root = config.DATA_DIR / "effects"
    for path in sorted(root.glob("*.json")) if root.exists() else []:
        fx = load_json(path, None)
        if not horizons.needs(fx):
            continue
        if limits.reached() or month_spend(usage, month) >= config.MONTHLY_BUDGET_USD:
            print("Horizons: budget reached, stopping")
            return
        cost = horizons.add(client, fx, cat)
        limits.spent += cost
        usage[month] = round(month_spend(usage, month) + cost, 4)
        write_json(config.DATA_DIR / "usage.json", usage)
        ok = not horizons.needs(fx)
        if ok:
            write_json(path, fx)
        print(f"Horizons {fx['legis_num']}: {'added' if ok else 'answer did not fit, unchanged'}, ${cost:.3f}")


def fill_voters(all_identities: list[dict]) -> None:
    """Give every voter a verdict on every shown bill that has published effects. Pass 2 only,
    no model call: a new voter gets verdicts on past bills from the same shared effects. A voter
    that discounts the future waits until the effects have time horizons."""
    from . import horizons
    for wdir in _week_dirs():
        for slug in load_json(wdir / "week.json", {}).get("picked", []):
            recs = [load_json(wdir / i["id"] / f"{slug}.json", None) for i in all_identities]
            src = next((r for r in recs if is_two_pass(r)), None)
            if not src:
                continue
            fx = load_json(effects_path(src["effects_sha256"]), None)
            if not fx or fx.get("status") != "published":
                continue
            for ident, rec in zip(all_identities, recs):
                if rec is not None:
                    continue
                if ident["values"].get("discount_rate") and horizons.needs(fx):
                    continue
                base = {k: src[k] for k in ("legis_num", "title", "category", "week_of", "slug",
                                            "source_url", "text_sha256", "text_chars", "preliminary",
                                            "carried_from_week", "analyzed_at") if k in src}
                new = verdict(base, fx, ident)
                write_json(wdir / ident["id"] / f"{slug}.json", new)
                print(f"Filled {wdir.name}/{slug} for {ident['id']}: {new['decision']['vote']}")


def _log_migration(changes: list[str], done: int, all_identities: list[dict]) -> None:
    if not done:
        return
    version = all_identities[0]["values"]["version"]
    log_correction(f"{done} verdicts (method change)",
                   MIGRATION_NOTE.format(version=version,
                                         changes="; ".join(changes) if changes else "none"))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--week", action="append", help="Monday of a week, YYYY-MM-DD (repeatable)")
    ap.add_argument("--weeks", help="Several weeks: Mondays separated by spaces or commas, "
                    "or a range START..END. Processed newest first.")
    ap.add_argument("--max-new", type=int, help="Stop after this many new analyses")
    ap.add_argument("--run-budget", type=float, help="Stop once this run has spent this many USD")
    ap.add_argument("--rescore", action="append", default=[],
                    help="WEEK/SLUG of a published verdict to re-decide under the current "
                    "values from its stored effects (pass 2 only, no model call; a logged "
                    "correction; repeatable). Runs only these, no weeks.")
    ap.add_argument("--migrate", action="store_true",
                    help="One-time: re-analyze one-pass verdicts with the two-pass method "
                    "(logged correction). Runs only this, no weeks.")
    ap.add_argument("--rescore-note", default="", help="Why, for the corrections log")
    ap.add_argument("--add-horizons", action="store_true",
                    help="One-time: add time horizons to effects made before pass 1 asked for them")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if args.weeks:
        weeks = parse_weeks(args.weeks)
    elif args.week:
        weeks = [house.week_monday(date.fromisoformat(w)) for w in args.week]
    else:
        weeks = weeks_to_run(date.today())
    limits = RunLimits(max_new=args.max_new, budget_usd=args.run_budget)
    if not (args.rescore or args.migrate):
        # Suspension bills are covered once the House holds a recorded vote on them, so
        # look for new roll calls first (plain code, clerk.house.gov, cached).
        for year in outcomes.years_to_check():
            try:
                outcomes.update(year)
            except Exception as e:  # keep going with the cached votes
                print(f"  roll calls {year}: {e}")
    all_identities = [identities.load(i) for i in identities.ids()]
    usage = load_json(config.DATA_DIR / "usage.json", {})
    client = None
    member_names: list[str] = []
    if not args.dry_run:
        from . import auth, checks
        client = auth.make_client()
        member_names = checks.load_member_names()  # fail closed: no list, no run
        recheck_held(all_identities, member_names)
        if args.add_horizons:
            add_horizons(client, usage, limits)
    if args.rescore:
        if args.dry_run or not args.rescore_note:
            raise SystemExit("--rescore needs --rescore-note and can't be a dry run")
        for spec in args.rescore:
            for ident in all_identities:
                rescore(spec, ident, args.rescore_note)
        fill_voters(all_identities)
        return
    if args.migrate:
        if args.dry_run:
            raise SystemExit("--migrate can't be a dry run")
        migrate(all_identities, client, member_names, usage, limits)
        fill_voters(all_identities)
        if limits.new:
            print(f"This run: {limits.new} new analyses, ${limits.spent:.2f}")
        return
    for monday in weeks:
        run_week(monday, client, all_identities, member_names, usage, args.dry_run, limits)
    if not args.dry_run:
        fill_voters(all_identities)
    if limits.new:
        print(f"This run: {limits.new} new analyses, ${limits.spent:.2f}")


if __name__ == "__main__":
    main()
