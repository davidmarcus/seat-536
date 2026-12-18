"""Fetch the House floor schedule, pick bills by the published rule, and get their text."""
from __future__ import annotations

import io
import html.entities
import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import config

USER_AGENT = "seat-536 (open-source civic project; +https://github.com/davidmarcus/seat-536)"

CURATION_RULE = (
    "Each week Seat 536 takes the House floor schedule published at docs.house.gov and keeps "
    "every bill or joint resolution that is not listed under suspension of the rules, up to "
    f"{config.MAX_BILLS_PER_WEEK} a week in schedule order. These are the ones that get "
    "debated, and they are analyzed before the vote. Bills under suspension are usually "
    "uncontroversial and often pass by voice vote, so one is added only once the House holds "
    "a recorded vote on passing it; these are analyzed after that vote, without its result. "
    "Simple House resolutions (H. Res.) are left out, because they are mostly procedural "
    "rules or concern individual members, and so are concurrent resolutions (H. Con. Res., "
    "S. Con. Res.), which don't become law. Items later removed from the schedule are dropped."
)


@dataclass
class FloorItem:
    item_id: str
    legis_num: str
    title: str
    category: str
    files: list[dict] = field(default_factory=list)

    @property
    def slug(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", self.legis_num.lower()).strip("-")


def week_monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def fetch(url: str, timeout: int = 60) -> bytes:
    url = url.replace(" ", "%20")
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_schedule(monday: date) -> tuple[bytes, str] | None:
    """Return (xml, url) for the week's floor schedule, or None (recess, or not posted yet).

    docs.house.gov files a week under the date of its first day in session, so a week
    that starts after a Monday holiday (Labor Day, Columbus Day) sits under Tuesday or
    later. Try Monday through Thursday."""
    last = None
    for offset in range(4):
        d = (monday + timedelta(days=offset)).strftime("%Y%m%d")
        url = config.HOUSE_SCHEDULE_URL.format(d=d)
        try:
            return fetch(url), url
        except Exception as e:
            last = e
    print(f"No schedule for week of {monday}: {last}")
    return None


# The schedule XML sometimes links files on the Clerk's internal staging host
# (docsadmin-clerk.house.gov), which doesn't resolve outside the House network. The same
# files are public on docs.house.gov under the same path.
_INTERNAL_HOSTS = re.compile(r"^(https?://)docsadmin[\w-]*\.house\.gov/", re.I)


def public_url(url: str) -> str:
    return _INTERNAL_HOSTS.sub(r"\1docs.house.gov/", url or "")


def clean(s: str | None) -> str:
    return " ".join((s or "").split())


def parse_schedule(xml_bytes: bytes) -> list[FloorItem]:
    root = ET.fromstring(xml_bytes)
    items = []
    for cat in root.findall("category"):
        ctype = clean(cat.get("type"))
        for it in cat.iter("floor-item"):
            if clean(it.get("remove-date")):
                continue
            files = [
                {"url": public_url(f.get("doc-url", "")), "type": (f.get("doc-type") or "").upper()}
                for f in it.iter("file")
            ]
            items.append(
                FloorItem(
                    item_id=it.get("id", ""),
                    legis_num=clean(it.findtext("legis-num")),
                    title=clean(it.findtext("floor-text")).rstrip(","),
                    category=ctype,
                    files=files,
                )
            )
    return items


def is_suspension(item: FloorItem) -> bool:
    return "suspension" in item.category.lower()


def curate(items: list[FloorItem], voted=None) -> list[FloorItem]:
    """Apply the published curation rule (see CURATION_RULE).

    `voted(item)` says whether the House has held a recorded passage vote on the item; a
    suspension item is kept only then. Those don't count toward the weekly cap."""
    picked, ruled, seen = [], 0, set()
    # A bill listed both under suspension and under a rule is taken as the rule item.
    under_rule = {it.slug for it in items if not is_suspension(it)}
    for it in items:
        if it.slug in seen or (is_suspension(it) and it.slug in under_rule):
            continue
        if is_suspension(it) and not (voted and voted(it)):
            continue
        # Bills and joint resolutions only, as the rule says: no simple (H. Res.) or
        # concurrent (H. Con. Res., S. Con. Res.) resolutions, which don't become law.
        if re.match(r"^(H\.\s*Res|[HS]\.\s*Con\.\s*Res)\.", it.legis_num):
            continue
        if not any(f["url"] for f in it.files):
            continue
        if not is_suspension(it):
            if ruled >= config.MAX_BILLS_PER_WEEK:
                continue
            ruled += 1
        seen.add(it.slug)
        picked.append(it)
    return picked


def choose_text_file(item: FloorItem) -> dict | None:
    """Prefer the Rules Committee Print (the text the House actually votes on), then XML, then PDF."""
    files = [f for f in item.files if f["url"] and "BILL-TO-BILL" not in f["url"].upper()]
    for f in files:
        name = f["url"].rsplit("/", 1)[-1].upper()
        if name.startswith("RCP"):
            return f
    for f in files:
        if f["type"] == "XML" or f["url"].lower().endswith(".xml"):
            return f
    return files[0] if files else None


# Parts of bill XML that name people (sponsors and cosponsors). Removing them keeps
# the analysis blind to who is behind a bill.
_DROP_TAGS = {"action", "sponsor", "cosponsor", "metadata", "attestation", "endorsement"}
_WS = re.compile(r"\s+")
_BLOCK_TAGS = {"section", "subsection", "paragraph", "subparagraph", "clause", "subclause",
               "item", "subitem", "title", "subtitle", "chapter", "part", "division",
               "official-title", "legis-num", "quoted-block", "toc-entry",
               "congress", "session", "current-chamber", "legis-type", "enacting-formula"}


_NAMED_ENTITY = re.compile(rb"&([A-Za-z][A-Za-z0-9]*);")
_XML_ENTITIES = {b"amp", b"lt", b"gt", b"quot", b"apos"}


def _entity_to_ref(m: re.Match) -> bytes:
    name = m.group(1)
    if name in _XML_ENTITIES:
        return m.group(0)
    cp = html.entities.name2codepoint.get(name.decode())
    # An entity nobody knows becomes a space rather than failing the whole bill.
    return f"&#{cp};".encode() if cp else b" "


def xml_to_text(xml_bytes: bytes) -> str:
    # Bill XML declares a DTD; strip it so the parser doesn't try to load it.
    xml_bytes = re.sub(rb"<!DOCTYPE[^>]*>", b"", xml_bytes, count=1)
    # Without the DTD, named entities such as &mdash; are undefined to the parser (the FY2027
    # NDAA's XML failed on one). Turn every non-XML named entity into a character reference.
    xml_bytes = _NAMED_ENTITY.sub(_entity_to_ref, xml_bytes)
    root = ET.fromstring(xml_bytes)
    parent = {c: p for p in root.iter() for c in p}
    for el in list(root.iter()):
        if el.tag in _DROP_TAGS and el in parent:
            parent[el].remove(el)
    parts: list[str] = []

    def walk(el):
        if el.tag in _BLOCK_TAGS:
            parts.append("\n")
        if el.text:
            parts.append(_WS.sub(" ", el.text))
        for child in el:
            walk(child)
            if child.tail:
                parts.append(_WS.sub(" ", child.tail))

    walk(root)
    text = "".join(parts)
    lines = (" ".join(line.split()) for line in text.split("\n"))
    text = "\n".join(line for line in lines if line)
    return text


_LINE_NUMBER = re.compile(r"^\s*\d{1,2}(?:\s+|$)", re.M)


def pdf_to_text(pdf_bytes: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages = [p.extract_text() or "" for p in reader.pages]
    text = "\n".join(pages)
    # Bill PDFs print line numbers 1-25 in the margin; drop them.
    return _LINE_NUMBER.sub("", text)


def _looks_like_html(raw: bytes) -> bool:
    head = raw[:512].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html")) or b"<html" in head


def file_name(url: str) -> str:
    return (url or "").replace("%20", " ").rsplit("/", 1)[-1].lower()


def get_bill_text(item: FloorItem) -> tuple[str, str] | None:
    """Return (text, source_url) or None if no usable text. Tries the preferred file first,
    then every other listed file, so one unreadable file doesn't leave a bill unanalyzed."""
    first = choose_text_file(item)
    if not first:
        return None
    others = [f for f in item.files if f["url"] and f is not first
              and "BILL-TO-BILL" not in f["url"].upper()]
    errors = []
    for f in [first] + others:
        try:
            raw = fetch(f["url"], timeout=120)
            if _looks_like_html(raw):
                # docs.house.gov answers a missing file with an HTML error page (status 200).
                raise ValueError("got an HTML page, not bill text")
            text = (pdf_to_text(raw) if raw[:5] == b"%PDF-" else xml_to_text(raw)).strip()
        except Exception as e:
            errors.append(f"{f['url']}: {e}")
            continue
        if len(text) >= 200:
            return text, f["url"]
    if errors:
        raise RuntimeError("; ".join(errors))
    return None
