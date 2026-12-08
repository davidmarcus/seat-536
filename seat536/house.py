"""Fetch the House floor schedule, pick bills by the published rule, and get their text."""
from __future__ import annotations

import io
import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import config

USER_AGENT = "seat-536 (open-source civic project; +https://github.com/davidmarcus/seat-536)"

CURATION_RULE = (
    "Each week Seat 536 takes the House floor schedule published at docs.house.gov and keeps "
    "every bill or joint resolution that is not listed under suspension of the rules. Bills "
    "under suspension are usually uncontroversial and often pass by voice vote; the rest are "
    "the ones that get debated and get recorded votes. Simple House resolutions (H. Res.) are "
    "left out, because they are mostly procedural rules or concern individual members, and so "
    "are concurrent resolutions (H. Con. Res., S. Con. Res.), which don't become law. Items "
    f"are taken in schedule order, up to {config.MAX_BILLS_PER_WEEK} a week. Items later "
    "removed from the schedule are dropped."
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
                {"url": f.get("doc-url", ""), "type": (f.get("doc-type") or "").upper()}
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


def curate(items: list[FloorItem]) -> list[FloorItem]:
    """Apply the published curation rule (see CURATION_RULE)."""
    picked = []
    for it in items:
        if "suspension" in it.category.lower():
            continue
        # Bills and joint resolutions only, as the rule says: no simple (H. Res.) or
        # concurrent (H. Con. Res., S. Con. Res.) resolutions, which don't become law.
        if re.match(r"^(H\.\s*Res|[HS]\.\s*Con\.\s*Res)\.", it.legis_num):
            continue
        if not any(f["url"] for f in it.files):
            continue
        picked.append(it)
    return picked[: config.MAX_BILLS_PER_WEEK]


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


def xml_to_text(xml_bytes: bytes) -> str:
    # Bill XML declares a DTD; strip it so the parser doesn't try to load it.
    xml_bytes = re.sub(rb"<!DOCTYPE[^>]*>", b"", xml_bytes, count=1)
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


def get_bill_text(item: FloorItem) -> tuple[str, str] | None:
    """Return (text, source_url) or None if no usable text."""
    f = choose_text_file(item)
    if not f:
        return None
    raw = fetch(f["url"], timeout=120)
    if raw[:5] == b"%PDF-":
        text = pdf_to_text(raw)
    else:
        text = xml_to_text(raw)
    text = text.strip()
    if len(text) < 200:
        return None
    return text, f["url"]
