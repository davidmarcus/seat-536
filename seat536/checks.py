"""Automated checks. If any fails, the analysis is not published.

1. Every quote must appear in the bill text (ignoring spacing, punctuation and case).
2. No generated text may name a current member of Congress, or use a title such as
   "Rep." or "Senator" with a name, unless the name is part of the bill's official title.
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.request

from . import config

MIN_QUOTE_WORDS = 8


def normalize(s: str) -> str:
    """Lowercase letters and digits only, so line breaks, hyphenation and smart quotes don't matter."""
    s = unicodedata.normalize("NFKD", s)
    s = s.replace("­", "")  # soft hyphen
    return re.sub(r"[^a-z0-9]", "", s.lower())


def concerns(analysis: dict) -> dict:
    """The constitutional-concern block: "constitutional_concerns" from values 2026.4 on,
    "rights_floor" before."""
    return analysis.get("constitutional_concerns") or analysis.get("rights_floor") or {}


def iter_quotes(analysis: dict):
    for p in analysis.get("key_provisions", []):
        yield p.get("quote", "")
    for c in analysis.get("criteria", []) + analysis.get("effects", []):
        yield from c.get("quotes", [])
    yield from concerns(analysis).get("quotes", [])


def iter_prose(analysis: dict):
    """Every piece of text the model wrote itself (quotes excluded)."""
    yield analysis.get("summary", "")
    for p in analysis.get("key_provisions", []):
        yield p.get("description", "")
    for c in analysis.get("criteria", []) + analysis.get("effects", []):
        yield c.get("reasoning", "")
        yield c.get("evidence", "")
        yield c.get("headline", "")
    rf = concerns(analysis)
    yield rf.get("reasoning", "")
    yield from rf.get("rights_involved", [])
    yield analysis.get("verdict_brief", "")
    yield analysis.get("case_for", "")
    yield analysis.get("case_against", "")
    yield from analysis.get("uncertainties", [])


# Bill PDFs print line numbers 1-25 in the margin. Depending on the PDF, the extracted
# text has them at the start or the end of a line ("shall 17\nbe treated"), which glues
# a stray number into a real quote. Matching also tries the text without them.
_MARGIN_NUMBER = re.compile(r"(?m)(?:^\s*\d{1,2}(?=\s)|(?<=[\s-])\d{1,2}\s*$)")


def check_quotes(analysis: dict, bill_text: str) -> list[str]:
    sources = (normalize(bill_text), normalize(_MARGIN_NUMBER.sub(" ", bill_text)))
    errors = []
    for q in iter_quotes(analysis):
        if len(q.split()) < MIN_QUOTE_WORDS:
            errors.append(f"Quote is shorter than {MIN_QUOTE_WORDS} words: {q!r}")
        elif not any(normalize(q) in src for src in sources):
            errors.append(f"Quote not found in the bill text: {q!r}")
    return errors


def load_member_names(path: str | None = None) -> list[str]:
    """Full names of current members of Congress, from the public unitedstates project."""
    if path:
        with open(path) as f:
            data = json.load(f)
    else:
        req = urllib.request.Request(config.LEGISLATORS_URL, headers={"User-Agent": "seat-536"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
    names = set()
    for m in data:
        n = m["name"]
        names.add(n.get("official_full") or "")
        names.add(f'{n.get("first", "")} {n.get("last", "")}')
        if n.get("nickname"):
            names.add(f'{n["nickname"]} {n.get("last", "")}')
    return sorted(x.strip() for x in names if len(x.strip()) > 4)


_TITLE_WITH_NAME = re.compile(
    r"\b(Rep\.|Reps\.|Sen\.|Sens\.|Representative|Senator|Congressman|Congresswoman|"
    r"Congressmember|Speaker|Leader|Whip|Chairman|Chairwoman|Mr\.|Mrs\.|Ms\.)\s+[A-Z][a-z]"
)
_PARTY = re.compile(
    r"\b(Democrats?|Democratic(?! Republic)|Republicans?|GOP)\b"
)


def _mentions(name: str, text: str) -> bool:
    return re.search(r"\b" + re.escape(name) + r"\b", text, re.I) is not None


def check_people(analysis: dict, member_names: list[str], official_title: str) -> list[str]:
    errors = []
    allowed = [n for n in member_names if _mentions(n, official_title)]
    # Member names: checked in everything, quotes too.
    for text in list(iter_prose(analysis)) + list(iter_quotes(analysis)):
        for name in member_names:
            if name not in allowed and _mentions(name, text):
                errors.append(f"Names a member of Congress ({name}): {text[:120]!r}")
    # Titles and parties: checked in the model's own words only.
    for text in iter_prose(analysis):
        if not text:
            continue
        m = _TITLE_WITH_NAME.search(text)
        if m:
            errors.append(f"Refers to a person by title ({m.group(0)}...): {text[:120]!r}")
        p = _PARTY.search(text)
        if p:
            errors.append(f"Mentions a political party ({p.group(0)}): {text[:120]!r}")
    return errors
