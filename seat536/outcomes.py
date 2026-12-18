"""What the House actually did: the recorded final-passage vote on each covered bill.

Plain code, no model. Roll-call votes come from the Clerk of the House
(clerk.house.gov/evs/<year>/roll<NNN>.xml). Each roll call never changes once
recorded, so we keep a cache in data/rollcalls/<year>.json and only fetch new
ones, one at a time and slowly, to be polite to the Clerk's server.

Only whole-House totals are kept. Individual members' votes are never stored or shown.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import xml.etree.ElementTree as ET
from datetime import date, datetime

from . import config, house

ROLL_URL = "https://clerk.house.gov/evs/{year}/roll{num:03d}.xml"
ROLL_PAGE = "https://clerk.house.gov/Votes/{year}{num}"
DELAY_SECONDS = 1.5
MAX_FETCH_PER_RUN = 400   # a full year is ~700; the rest comes on the next run

# Questions that decide whether a bill passes the House.
PASSAGE = re.compile(r"^On (Passage|Motion to Suspend the Rules and (Pass|Agree)|Agreeing to the (Joint )?Resolution)", re.I)
# For a Senate amendment, the House decides by concurring (or agreeing) in it.
CONCUR = re.compile(r"^On (Motion to (Suspend the Rules and )?(Concur|Agree)|Concurring|Agreeing to the Senate Amendment)", re.I)

MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug",
                                      "Sep", "Oct", "Nov", "Dec"], 1)}


def cache_path(year: int):
    return config.DATA_DIR / "rollcalls" / f"{year}.json"


def load_cache(year: int) -> dict:
    p = cache_path(year)
    return json.loads(p.read_text()) if p.exists() else {"year": year, "last": 0, "rolls": {}}


def save_cache(cache: dict) -> None:
    p = cache_path(cache["year"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cache, indent=1, sort_keys=True) + "\n")


def parse_roll(xml: bytes) -> dict | None:
    """Whole-House facts from one roll-call file. Member-level votes are ignored."""
    root = ET.fromstring(xml)
    meta = root.find("vote-metadata")
    if meta is None:
        return None
    text = lambda tag: (meta.findtext(tag) or "").strip()
    totals = meta.find("vote-totals/totals-by-vote")
    count = lambda tag: int((totals.findtext(tag) if totals is not None else None) or 0)
    d, mon, y = text("action-date").split("-")
    return {
        "legis": text("legis-num"),
        "question": text("vote-question"),
        "result": text("vote-result"),
        "date": date(int(y), MONTHS[mon[:3]], int(d)).isoformat(),
        "desc": text("vote-desc"),
        "yea": count("yea-total"),
        "nay": count("nay-total"),
        "present": count("present-total"),
        "not_voting": count("not-voting-total"),
    }


def update(year: int, max_fetch: int = MAX_FETCH_PER_RUN, fetch=house.fetch, sleep=time.sleep) -> dict:
    """Fetch roll calls after the last cached one until the Clerk has no more."""
    cache = load_cache(year)
    fetched = 0
    num = cache["last"] + 1
    while fetched < max_fetch:
        try:
            xml = fetch(ROLL_URL.format(year=year, num=num), timeout=30)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                break   # no such roll call yet
            print(f"  roll {num}: HTTP {e.code}, stopping; will resume next run", file=sys.stderr)
            break
        except Exception as e:  # network trouble: keep what we have
            print(f"  roll {num}: {e}, stopping; will resume next run", file=sys.stderr)
            break
        if b"<rollcall-vote" not in xml:
            break   # an error page, not a roll call
        roll = parse_roll(xml)
        if roll:
            cache["rolls"][str(num)] = roll
        cache["last"] = num
        fetched += 1
        num += 1
        sleep(DELAY_SECONDS)
    cache["checked"] = datetime.now().isoformat(timespec="seconds")
    save_cache(cache)
    print(f"  {year}: {fetched} new roll calls, last is {cache['last']}")
    return cache


def bill_key(legis_num: str) -> tuple[str, bool]:
    """'H.R. 5625' -> ('HR5625', False); 'Senate amendments to H.R. 5334' -> ('HR5334', True)."""
    senate_amendment = legis_num.lower().startswith("senate amendment")
    num = re.sub(r"(?i)^senate amendments? to\s+", "", legis_num)
    return re.sub(r"[^A-Z0-9]", "", num.upper()), senate_amendment


def find_vote(legis_num: str, caches: list[dict]) -> dict | None:
    """The latest recorded vote that decided this bill in the House, or None."""
    key, senate_amendment = bill_key(legis_num)
    want = CONCUR if senate_amendment else PASSAGE
    best = None
    for cache in caches:
        for num, r in cache["rolls"].items():
            if re.sub(r"[^A-Z0-9]", "", r["legis"].upper()) != key:
                continue
            if not want.search(r["question"]):
                continue
            cand = {**r, "roll": int(num), "year": cache["year"],
                    "url": ROLL_PAGE.format(year=cache["year"], num=int(num))}
            if best is None or (cand["date"], cand["roll"]) > (best["date"], best["roll"]):
                best = cand
    return best


def agreement(vote: str, result: str) -> str | None:
    """'agrees', 'disagrees', or None when Seat 536 called it a toss-up."""
    passed = result.lower().startswith(("passed", "agreed"))
    if vote in ("Yes", "Lean Yes"):
        return "agrees" if passed else "disagrees"
    if vote in ("No", "Lean No"):
        return "disagrees" if passed else "agrees"
    return None


def load_all() -> list[dict]:
    root = config.DATA_DIR / "rollcalls"
    if not root.exists():
        return []
    return [json.loads(p.read_text()) for p in sorted(root.glob("*.json"))]


def years_to_check(today: date | None = None) -> list[int]:
    """Covered weeks' years, plus this year."""
    today = today or date.today()
    years = {today.year}
    root = config.DATA_DIR / "weeks"
    if root.exists():
        years |= {int(p.name[:4]) for p in root.iterdir() if p.name[:4].isdigit()}
    return sorted(years)


def main() -> None:
    for year in years_to_check():
        update(year)


if __name__ == "__main__":
    main()
