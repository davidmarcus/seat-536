"""Post each persona's new votes to its own X account (@popularist536, @pragmatist536).

Runs after the site is deployed, so every link works. It is inert until the X credentials
exist: with no X_API_KEY it prints a note and exits without error.

What gets posted: one post per persona per bill, the first time that persona publishes a
verdict on it, and an "Update" post if a later analysis (e.g. of new bill text) changes the
vote. Every post is recorded in data/social/posted.json, which the workflow commits, so a
bill is never posted twice. Verdicts older than MAX_AGE_DAYS are not posted, and each run
posts at most MAX_PER_RUN per account, so turning posting on can't flood the timeline with
the backlog.

Posting goes through a small Cloudflare Worker (worker/x-poster.js) that holds each account's
X login. This job proves who it is with a GitHub OIDC token, so no X key or token is stored
in GitHub. It is off until the repository variable X_POSTER_URL (the Worker's address) is
set, and a persona is skipped until its account is connected at <X_POSTER_URL>/connect/<id>.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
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


def bill_url(bill: dict, persona: str | None = None) -> str:
    """The bill page, or with a persona, that persona's page: same content, its own share card."""
    if persona:
        return seo.page_url(seo.persona_page(bill, persona))
    return seo.page_url(f'weeks/{bill["week"]}/{bill["slug"]}.html')


def post_url(bill: dict, vote: dict) -> str:
    """The link a post carries: the persona's page, tagged with its card's fingerprint. X caches
    a card by link, so a post about a changed verdict must not reuse an old link."""
    return bill_url(bill, (vote.get("voter") or {}).get("id")) + "?v=" + seo.card_token(bill, vote)


# X has no bold, so the vote stands out with a marker and capitals instead. (Unicode "bold"
# letters would be read out letter by letter by screen readers and miss X search.)
MARKS = {"Yes": "✅", "Lean Yes": "✅", "No": "❌", "Lean No": "❌", "Toss-up": "⚖️", "Abstain": "⚖️"}


def _first_person(vote: str) -> str:
    """ "✅ I would vote YES", "❌ I would lean NO", "⚖️ I would be undecided"."""
    phrase = seo.verdict_phrase(vote)
    for word in ("Yes", "No"):
        if phrase.endswith(" " + word):
            phrase = phrase[: -len(word)] + word.upper()
    mark = MARKS.get(vote)
    return f"{mark} I {phrase}" if mark else f"I {phrase}"


def _x_len(text: str) -> int:
    """Length as X counts it: each link is 23 characters, and emoji and most non-Latin
    characters count double (X's weighted length; slightly over-counts, never under)."""
    text = re.sub(r"https?://\S+", "x" * URL_CHARS, text)
    return sum(1 if ord(c) <= 4351 or 8192 <= ord(c) <= 8247 else 2 for c in text)


def _clip(text: str, room: int, sentences: bool = True) -> str:
    """Shorten to room characters: whole sentences if any fit, else at a word. Titles use
    sentences=False: a name like "Michael D. Rogers ..." is not two sentences."""
    if len(text) <= room:
        return text
    kept = ""
    if not sentences:
        cut = text[: max(0, room - 1)].rsplit(" ", 1)[0].rstrip(",;:—- ")
        # Don't end on a dangling "for", "of", "the": "...Authorization Act…", not "...Act for…".
        cut = re.sub(r"(?:\s+(?:for|of|the|and|to|on|in|a|an))+$", "", cut, flags=re.I)
        return cut + "…" if cut else ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if len(kept) + len(sentence) + 1 > room:
            break
        kept = f"{kept} {sentence}".strip()
    if kept:
        return kept
    cut = text[: max(0, room - 1)].rsplit(" ", 1)[0].rstrip(",;:—- ")
    return cut + "…" if cut else ""


def compose(bill: dict, vote: dict, update_from: str | None = None,
            correction: bool = False) -> str:
    """One persona's post on one bill: its vote, why, the bill hashtag and a link."""
    from .site import short_title
    title = short_title(bill.get("title", ""))
    head = f'{_first_person(vote["vote"])} on {bill["legis_num"]}'
    if update_from:
        mark, _, rest = head.partition(" I ")
        head = (f'{mark} Update: I {rest}' if rest else f'Update: {head}') + \
            (f' (corrects my earlier post, which said {update_from} in error)' if correction
             else f' (was {update_from}, after analyzing new bill text)')
    brief = vote.get("brief") or {}
    drivers = [r["name"] for r in (brief.get("rows") or [])[:2]]
    why = (brief.get("bottom_line") or "").strip()
    tail = f'{hashtag(bill["legis_num"])} {post_url(bill, vote)}'
    moved = f'Weighed most: {", ".join(drivers)}.' if drivers else ""

    impact = f' Impact {brief["impact_label"]}.' if brief.get("impact_label") else ""

    def build(t: str, w: str, m: str) -> str:
        first = f"{head}, {t}" if t else head
        first += ("" if first.endswith(("…", ".", "?", "!")) else ".") + impact
        return "\n\n".join(p for p in (first, w, m, tail) if p)

    # The vote, link and reason matter most; drop the drivers, then shorten or drop the
    # title, and only then clip the reason.
    short = _clip(title, 60, sentences=False)
    for t, m in ((title, moved), (title, ""), (short, moved), (short, ""), ("", "")):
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


def is_correction(bill: dict, vote: dict, done: dict) -> bool:
    """A changed verdict whose analysis is older than the post it replaces: the earlier post
    was wrong (say, an error page analyzed as the bill), not overtaken by new bill text."""
    posted = (done.get(_key(bill)) or {}).get("posted_at")
    when = _analyzed(bill, vote)
    if not posted or not when:
        return False
    return when < datetime.fromisoformat(posted)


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


# ---- Talking to X (through the Worker) ---------------------------------------------------

AUDIENCE = "seat536-x-poster"   # must match AUDIENCE in worker/x-poster.js


def _request(url: str, data: dict | None = None, token: str | None = None, timeout: int = 30) -> dict:
    headers = {"Content-Type": "application/json", "User-Agent": "seat536-pipeline"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 method="POST" if data is not None else "GET", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{url} {e.code}: {e.read().decode(errors='replace')[:500]}") from None


def github_oidc_token() -> str:
    """A short-lived token from GitHub that proves this is the social job on main."""
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    req_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not req_token:
        raise RuntimeError("No GitHub OIDC token available (needs id-token: write in the workflow).")
    sep = "&" if "?" in url else "?"
    return _request(f"{url}{sep}audience={AUDIENCE}", token=req_token)["value"]


def connected(poster: str) -> dict:
    return _request(poster.rstrip("/") + "/status")


def post(poster: str, persona: str, text: str, oidc: str) -> str:
    """Create a post from the persona's account; returns its id."""
    return _request(poster.rstrip("/") + "/post", {"persona": persona, "text": text}, token=oidc)["id"]


def _live(url: str) -> bool:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=20) as r:
            return r.status == 200
    except Exception:
        return False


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
    poster = os.environ.get("X_POSTER_URL", "").strip()
    if not dry and not poster:
        print("X posting is off: no X_POSTER_URL. Nothing posted.")
        return 0
    ready = {} if dry else connected(poster)
    oidc = None

    failures = 0
    for p in personas:
        if not dry and not ready.get(p["id"]):
            print(f'{p["name"]}: X account not connected yet, skipped.')
            continue
        for b, v, prev in pending(bills, p["id"], ledger):
            text = compose(b, v, update_from=prev, correction=is_correction(b, v, ledger.get(p["id"], {})))
            if dry:
                print(f'--- @{HANDLES.get(p["id"], p["id"])} ({_x_len(text)} chars)\n{text}\n')
                continue
            url = post_url(b, v)
            if not _live(url):
                print(f"{url} isn't live yet; will post next run.")
                continue
            try:
                oidc = oidc or github_oidc_token()
                pid = post(poster, p["id"], text, oidc)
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
