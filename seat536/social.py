"""Post each persona's new votes to its own X account (@popularist536, @pragmatist536).

Runs after the site is deployed, so every link works. It is inert until the X credentials
exist: with no X_API_KEY it prints a note and exits without error.

What gets posted: one post per persona per bill, the first time that persona publishes a
verdict on it, and an "Update" post if a later analysis (e.g. of new bill text) changes the
vote. Every post is recorded in data/social/posted.json, which the workflow commits, so a
bill is never posted twice. Verdicts older than MAX_AGE_DAYS are not posted, and each run
posts at most MAX_PER_RUN per account, so turning posting on can't flood the timeline with
the backlog.

Credentials (GitHub Actions secrets, environment `x-api`):
  X_API_KEY, X_API_SECRET                    the X developer app (consumer key and secret)
  X_<PERSONA>_ACCESS_TOKEN, X_<PERSONA>_ACCESS_SECRET
                                             each account's OAuth 1.0a user token, e.g.
                                             X_POPULARIST_ACCESS_TOKEN (see seat536/x_auth.py)
A persona without its own token is skipped.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from . import config, seo

POST_URL = "https://api.x.com/2/tweets"
LEDGER = config.DATA_DIR / "social" / "posted.json"
MAX_AGE_DAYS = 10
MAX_PER_RUN = 5
LIMIT = 280
URL_CHARS = 23          # X counts every link as 23 characters
HANDLES = {"popularist": "popularist536", "pragmatist": "pragmatist536"}


# ---- Writing the post -------------------------------------------------------------------

BILL_NUM = re.compile(r"\b(H\.?\s?J\.?\s?Res|S\.?\s?J\.?\s?Res|H\.?\s?R|S)\.?\s*(\d+)", re.I)


def hashtag(legis_num: str) -> str:
    """'H.R. 1234' -> '#hr1234', 'S. 56' -> '#s56', 'H.J.Res. 7' -> '#hjres7',
    'Senate amendment to H.R. 2347' -> '#hr2347'."""
    found = BILL_NUM.findall(legis_num)
    if not found:
        return "#" + re.sub(r"[^a-z0-9]", "", legis_num.lower())
    kind, num = found[-1]
    return "#" + re.sub(r"[^a-z]", "", kind.lower()) + num


def bill_url(bill: dict) -> str:
    return seo.page_url(f'weeks/{bill["week"]}/{bill["slug"]}.html')


def _first_person(vote: str) -> str:
    return "I " + seo.verdict_phrase(vote)     # "I would vote Yes", "I would be undecided"


def _x_len(text: str) -> int:
    """Length as X counts it: each link is 23 characters."""
    return len(re.sub(r"https?://\S+", "x" * URL_CHARS, text))


def _clip(text: str, room: int) -> str:
    """Shorten to room characters: whole sentences if any fit, else at a word."""
    if len(text) <= room:
        return text
    kept = ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if len(kept) + len(sentence) + 1 > room:
            break
        kept = f"{kept} {sentence}".strip()
    if kept:
        return kept
    cut = text[: max(0, room - 1)].rsplit(" ", 1)[0].rstrip(",;:—- ")
    return cut + "…" if cut else ""


def compose(bill: dict, vote: dict, update_from: str | None = None) -> str:
    """One persona's post on one bill: its vote, why, the bill hashtag and a link."""
    from .site import short_title
    title = short_title(bill.get("title", ""))
    head = f'{_first_person(vote["vote"])} on {bill["legis_num"]}'
    if update_from:
        head = f'Update: {head} (was {update_from}, after a new analysis)'
    brief = vote.get("brief") or {}
    drivers = [r["name"] for r in (brief.get("rows") or [])[:2]]
    why = (brief.get("bottom_line") or "").strip()
    tail = f'{hashtag(bill["legis_num"])} {bill_url(bill)}'
    moved = f'Weighed most: {", ".join(drivers)}.' if drivers else ""

    def build(t: str, w: str, m: str) -> str:
        first = f"{head}, {t}" if t else head
        first += "" if first.endswith(("…", ".", "?", "!")) else "."
        return "\n\n".join(p for p in (first, w, m, tail) if p)

    # The vote, link and reason matter most; drop the drivers, then shorten or drop the
    # title, and only then clip the reason.
    short = _clip(title, 60)
    for t, m in ((title, moved), (short, moved), (title, ""), (short, ""), ("", "")):
        text = build(t, why, m)
        if _x_len(text) <= LIMIT:
            return text
    for t in (short, ""):
        w = _clip(why, LIMIT - _x_len(build(t, "", "")) - 2)
        if len(w) >= 80 or not t:
            return build(t, w, "")


# ---- Choosing what to post --------------------------------------------------------------

def load_ledger() -> dict:
    return json.loads(LEDGER.read_text()) if LEDGER.exists() else {}


def save_ledger(ledger: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(ledger, indent=1, sort_keys=True) + "\n")


def _key(bill: dict) -> str:
    return f'{bill["week"]}/{bill["slug"]}'


def _analyzed(bill: dict, vote: dict) -> datetime | None:
    raw = str(vote.get("analyzed_at") or bill.get("analyzed_at") or "")
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def pending(bills: list[dict], persona: str, ledger: dict, now: datetime | None = None) -> list[tuple]:
    """(bill, vote, previous vote or None) for every verdict this persona hasn't posted yet,
    oldest first, capped at MAX_PER_RUN."""
    now = now or datetime.now(timezone.utc)
    done = ledger.get(persona, {})
    out = []
    for b in bills:
        v = b["by"].get(persona) if "by" in b else None
        if not v or v.get("status") != "published" or not v.get("vote"):
            continue
        when = _analyzed(b, v)
        if not when or now - when > timedelta(days=MAX_AGE_DAYS):
            continue
        prev = done.get(_key(b))
        if prev and prev.get("vote") == v["vote"]:
            continue
        out.append((when, b, v, prev["vote"] if prev else None))
    out.sort(key=lambda x: x[0])
    return [(b, v, p) for _, b, v, p in out[:MAX_PER_RUN]]


def seed(bills: list[dict], ledger: dict) -> int:
    """Mark every published verdict as already posted, without posting. Used once, so turning
    posting on announces new bills only."""
    n = 0
    for b in bills:
        for v in b["votes"]:
            pid = v["voter"]["id"]
            if v.get("status") == "published" and v.get("vote") and _key(b) not in ledger.get(pid, {}):
                ledger.setdefault(pid, {})[_key(b)] = {"vote": v["vote"], "seeded": True}
                n += 1
    return n


# ---- Talking to X (OAuth 1.0a user context, standard library only) ------------------------

def _pct(s: str) -> str:
    return urllib.parse.quote(s, safe="~-._")


def oauth_header(method: str, url: str, consumer: tuple[str, str], token: tuple[str, str] | None,
                 extra: dict | None = None, nonce: str | None = None, ts: str | None = None) -> str:
    """The Authorization header for one request. A JSON body is not signed (OAuth 1.0a
    signs only form and query parameters)."""
    params = {"oauth_consumer_key": consumer[0], "oauth_nonce": nonce or secrets.token_hex(16),
              "oauth_signature_method": "HMAC-SHA1", "oauth_timestamp": ts or str(int(time.time())),
              "oauth_version": "1.0", **(extra or {})}
    if token:
        params["oauth_token"] = token[0]
    parsed = urllib.parse.urlsplit(url)
    signed = dict(params)
    signed.update(dict(urllib.parse.parse_qsl(parsed.query)))
    base_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    pstr = "&".join(f"{_pct(k)}={_pct(v)}" for k, v in sorted(signed.items()))
    base = "&".join((method.upper(), _pct(base_url), _pct(pstr)))
    key = f"{_pct(consumer[1])}&{_pct(token[1] if token else '')}"
    params["oauth_signature"] = base64.b64encode(
        hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(params.items()))


def post(text: str, consumer: tuple[str, str], token: tuple[str, str]) -> str:
    """Create a post; returns its id."""
    req = urllib.request.Request(
        POST_URL, data=json.dumps({"text": text}).encode(), method="POST",
        headers={"Authorization": oauth_header("POST", POST_URL, consumer, token),
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["data"]["id"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"X API {e.code}: {e.read().decode(errors='replace')[:500]}") from None


def _live(url: str) -> bool:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=20) as r:
            return r.status == 200
    except Exception:
        return False


def credentials(persona: str) -> tuple[str, str] | None:
    tok = os.environ.get(f"X_{persona.upper()}_ACCESS_TOKEN")
    sec = os.environ.get(f"X_{persona.upper()}_ACCESS_SECRET")
    return (tok, sec) if tok and sec else None


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    from . import site
    bills, personas = site.build()
    ledger = load_ledger()

    if "--seed" in argv:
        n = seed(bills, ledger)
        save_ledger(ledger)
        print(f"Marked {n} published verdicts as already posted.")
        return 0

    dry = "--dry-run" in argv
    consumer = (os.environ.get("X_API_KEY"), os.environ.get("X_API_SECRET"))
    if not dry and not all(consumer):
        print("X posting is off: no X_API_KEY / X_API_SECRET. Nothing posted.")
        return 0

    failures = 0
    for p in personas:
        token = credentials(p["id"])
        if not dry and not token:
            print(f'{p["name"]}: no X access token, skipped.')
            continue
        for b, v, prev in pending(bills, p["id"], ledger):
            text = compose(b, v, update_from=prev)
            url = bill_url(b)
            if dry:
                print(f'--- @{HANDLES.get(p["id"], p["id"])} ({_x_len(text)} chars)\n{text}\n')
                continue
            if not _live(url):
                print(f"{url} isn't live yet; will post next run.")
                continue
            try:
                pid = post(text, consumer, token)
            except RuntimeError as e:
                print(f'{p["name"]} on {b["legis_num"]}: {e}', file=sys.stderr)
                failures += 1
                continue
            ledger.setdefault(p["id"], {})[_key(b)] = {
                "vote": v["vote"], "post_id": pid,
                "posted_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            save_ledger(ledger)   # after each post, so a later failure can't cause a repeat
            print(f'Posted {p["name"]} on {b["legis_num"]}: https://x.com/{HANDLES.get(p["id"], "i")}/status/{pid}')
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
