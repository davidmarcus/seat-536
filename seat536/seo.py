"""Search and sharing: page descriptions, share images, sitemap.xml and robots.txt.

Everything here is built from published data only, like the rest of the site, so a share
card can never say something the bill page doesn't.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from xml.sax.saxutils import escape

from . import config

FONT_DIR = Path(__file__).resolve().parent / "fonts"
OG_SIZE = (1200, 630)

# Dark theme colors from templates/style.css, so a share card looks like the site.
BG = "#0b1020"
SURFACE = "#121a2e"
LINE = "#24304a"
INK = "#e7ecf5"
INK_2 = "#c3cbdb"
MUTED = "#8b97ad"
ACCENT = "#8fb0ff"
VOTER_COLORS = ["#3b82f6", "#d97706"]
VERDICT_COLORS = {"yes": ("#34d399", "#0f3a2c"), "lean-yes": ("#a3e635", "#25330f"),
                  "tossup": ("#fbbf24", "#3d2f0d"), "lean-no": ("#fb923c", "#3f2210"),
                  "no": ("#f87171", "#45191b"), "held": ("#94a3b8", "#243047")}

SITE_DESCRIPTION = ("See how AI personas, each following a published set of values, would vote on "
                    "bills before the U.S. House, with the evidence and arithmetic behind every vote.")


def page_url(dest: str) -> str:
    """The canonical address of a built page. The home page is the bare domain."""
    dest = "" if dest == "index.html" else dest
    return config.SITE_URL.rstrip("/") + "/" + dest


def clip(text: str, limit: int = 158) -> str:
    """Shorten text to a search-snippet length at a word boundary."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit - 1].rsplit(" ", 1)[0].rstrip(",;:.—-")
    return cut + "…"


def verdict_phrase(vote: str | None) -> str:
    if not vote:
        return "not yet decided"
    if vote in ("Toss-up", "Abstain"):
        return "would be undecided"
    if vote.startswith("Lean"):
        return f"would lean {vote[5:]}"
    return f"would vote {vote}"


def bill_title(bill: dict) -> str:
    """Page title for a bill: its popular name and number, then what the page answers."""
    name = bill["short_title"]
    if bill["legis_num"] not in name:
        name = f'{name} ({bill["legis_num"]})'
    return f"{name}: how would an AI vote?"


def bill_description(bill: dict) -> str:
    votes = [v for v in bill["votes"] if v.get("vote")]
    if bill.get("status") != "published" or not votes:
        return clip(f'{bill["legis_num"]}, {bill["short_title"]}: how AI personas following published '
                    f'values would vote on this bill before the U.S. House.')
    who = "; ".join(f'{v["voter"]["name"]} {verdict_phrase(v["vote"])}' for v in votes)
    line = bill.get("shared_line") or next(
        (v["brief"]["bottom_line"] for v in votes if v.get("brief") and v["brief"].get("bottom_line")), "")
    return clip(f'{bill["legis_num"]}: {who}. {line}', 200)


def bill_jsonld(bill: dict, url: str, description: str, image: str) -> str:
    published = str(bill.get("analyzed_at") or bill["week"])[:10]
    data = [
        {"@context": "https://schema.org", "@type": "Article",
         "headline": clip(bill_title(bill), 110), "description": description,
         "url": url, "mainEntityOfPage": url, "image": image, "inLanguage": "en-US",
         "datePublished": published, "dateModified": published,
         "about": {"@type": "Legislation", "name": bill["short_title"],
                   "legislationIdentifier": bill["legis_num"],
                   "legislationJurisdiction": "US", "url": bill.get("source_url") or None},
         "author": {"@type": "Organization", "name": config.SITE_NAME, "url": config.SITE_URL},
         "publisher": {"@type": "Organization", "name": config.SITE_NAME, "url": config.SITE_URL,
                       "logo": {"@type": "ImageObject", "url": page_url("apple-touch-icon.png")}},
         "isAccessibleForFree": True,
         "license": "https://creativecommons.org/licenses/by/4.0/"},
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Votes", "item": page_url("index.html")},
            {"@type": "ListItem", "position": 2, "name": bill["legis_num"], "item": url}]},
    ]
    data[0]["about"] = {k: v for k, v in data[0]["about"].items() if v is not None}
    return _ld(data)


def site_jsonld() -> str:
    return _ld([
        {"@context": "https://schema.org", "@type": "WebSite", "name": config.SITE_NAME,
         "url": config.SITE_URL, "description": SITE_DESCRIPTION, "inLanguage": "en-US"},
        {"@context": "https://schema.org", "@type": "Organization", "name": config.SITE_NAME,
         "url": config.SITE_URL, "logo": page_url("apple-touch-icon.png"),
         "sameAs": [config.REPO_URL]},
    ])


def _ld(data) -> str:
    # "</" can't appear inside a script element.
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


# --- Sitemap and robots.txt ---------------------------------------------------------------

def sitemap(pages: list[tuple[str, str | None]]) -> str:
    """pages: (dest, lastmod date or None)."""
    rows = []
    for dest, lastmod in pages:
        rows.append(f"  <url><loc>{escape(page_url(dest))}</loc>"
                    + (f"<lastmod>{lastmod}</lastmod>" if lastmod else "") + "</url>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(rows) + "\n</urlset>\n")


def robots() -> str:
    # The raw data and values files stay public for anyone checking the work, but they aren't
    # pages people search for; keep crawlers on the readable pages.
    return ("User-agent: *\nAllow: /\nDisallow: /data/\nDisallow: /values/\n\n"
            f"Sitemap: {page_url('sitemap.xml')}\n")


# --- Share images -------------------------------------------------------------------------

def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    return ImageFont.truetype(str(FONT_DIR / ("Inter-Bold.otf" if bold else "Inter-Regular.otf")), size)


def _wrap(draw, text: str, font, width: int, max_lines: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if draw.textlength(trial, font=font) <= width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
        cur = w
        if len(lines) == max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if len(lines) == max_lines and " ".join(lines) != " ".join(words):
        last = lines[-1]
        while last and draw.textlength(last + "…", font=font) > width:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        lines[-1] = last.rstrip(",;:") + "…"
    return lines


def _brand(draw, x: int, y: int, size: int = 56) -> None:
    draw.rounded_rectangle((x, y, x + size, y + size), radius=size // 4, fill=INK)
    f = _font(int(size * 0.38), True)
    draw.text((x + size / 2, y + size / 2), "536", font=f, fill=BG, anchor="mm")
    draw.text((x + size + 18, y + size / 2), config.SITE_NAME, font=_font(int(size * 0.55), True),
              fill=INK, anchor="lm")


def _canvas():
    from PIL import Image, ImageDraw
    img = Image.new("RGB", OG_SIZE, BG)
    return img, ImageDraw.Draw(img)


def site_image(path: Path) -> None:
    img, d = _canvas()
    _brand(d, 72, 64)
    d.text((72, 200), "THE 536TH SEAT IN CONGRESS", font=_font(26, True), fill=ACCENT)
    y = 250
    for line in _wrap(d, "How would an AI vote?", _font(88, True), 1056, 2):
        d.text((72, y), line, font=_font(88, True), fill=INK)
        y += 104
    for line in _wrap(d, "AI personas vote on bills before the U.S. House, each following a published "
                         "set of values. Every vote shows its evidence and arithmetic.",
                      _font(34), 1000, 3):
        d.text((72, y + 16), line, font=_font(34), fill=INK_2)
        y += 48
    d.text((72, 566), config.SITE_URL.split("//", 1)[-1].rstrip("/"), font=_font(28, True), fill=MUTED)
    img.save(path, optimize=True)


def bill_image(bill: dict, path: Path) -> None:
    img, d = _canvas()
    _brand(d, 72, 56, 48)
    d.text((1128, 80), bill["legis_num"], font=_font(30, True), fill=ACCENT, anchor="rm")
    votes = [v for v in bill["votes"] if v.get("vote")][:3]
    title_font = _font(58 if len(votes) < 3 else 50, True)
    lines = _wrap(d, bill["short_title"], title_font, 1056, 2 if len(votes) >= 2 else 3)
    y = 150
    for line in lines:
        d.text((72, y), line, font=title_font, fill=INK)
        y += int(title_font.size * 1.18)
    y = max(y + 28, 330 if len(votes) >= 2 else 380)
    row_h = 92
    for i, v in enumerate(votes):
        top = y + i * (row_h + 14)
        d.rounded_rectangle((72, top, 1128, top + row_h), radius=18, fill=SURFACE, outline=LINE, width=2)
        cx, cy = 118, top + row_h // 2
        d.ellipse((cx - 26, cy - 26, cx + 26, cy + 26), fill=VOTER_COLORS[v["voter"]["idx"] % 2])
        d.text((cx, cy), v["voter"]["avatar"], font=_font(24, True), fill="#ffffff", anchor="mm")
        d.text((164, cy), v["voter"]["name"], font=_font(36, True), fill=INK, anchor="lm")
        fg, bg = VERDICT_COLORS.get(v["cls"], VERDICT_COLORS["held"])
        label = verdict_phrase(v["vote"])
        label = label[0].upper() + label[1:]
        f = _font(32, True)
        w = d.textlength(label, font=f)
        d.rounded_rectangle((1104 - w - 44, cy - 28, 1104, cy + 28), radius=28, fill=bg)
        d.text((1104 - 22 - w / 2, cy), label, font=f, fill=fg, anchor="mm")
    if not votes:
        d.text((72, 420), "How AI personas would vote, and why", font=_font(36), fill=INK_2)
    d.text((72, 586), "AI-generated analysis, not human-reviewed · "
           + config.SITE_URL.split("//", 1)[-1].rstrip("/"), font=_font(24), fill=MUTED, anchor="ls")
    img.save(path, optimize=True)


def card_token(bill: dict, vote: dict | None = None) -> str:
    """A short fingerprint of what a share card shows. It goes in the card's image URL and in
    the link an X post uses, so X (which caches cards by URL) fetches a fresh card whenever
    the verdict on it changes."""
    import hashlib, json
    votes = [vote] if vote else bill.get("votes", [])
    shown = [bill.get("legis_num"), bill.get("title")] + [
        [(v.get("voter") or {}).get("id"), v.get("vote"), (v.get("brief") or {}).get("impact_label"),
         (v.get("brief") or {}).get("bottom_line")] for v in votes]
    return hashlib.sha256(json.dumps(shown, sort_keys=True, default=str).encode()).hexdigest()[:10]


def persona_page(bill: dict, voter_id: str) -> str:
    """One persona's view of a bill: the page its X posts link to, with its own share card."""
    return f'weeks/{bill["week"]}/{bill["slug"]}-{voter_id}.html'


def persona_image(bill: dict, vote: dict, path: Path) -> None:
    """Share card for one persona's vote: the verdict, its net direction, and the values that
    moved it most, each with its weight and what it added. Same numbers as the bill page."""
    img, d = _canvas()
    voter = vote["voter"]
    color = VOTER_COLORS[voter["idx"] % 2]
    cx, cy = 96, 84
    d.ellipse((cx - 28, cy - 28, cx + 28, cy + 28), fill=color)
    d.text((cx, cy), voter["avatar"], font=_font(26, True), fill="#ffffff", anchor="mm")
    d.text((142, cy), voter["name"], font=_font(34, True), fill=INK, anchor="lm")
    d.text((1128, cy), bill["legis_num"], font=_font(30, True), fill=ACCENT, anchor="rm")

    title_font = _font(46, True)
    y = 140
    for line in _wrap(d, bill["short_title"], title_font, 1056, 2):
        d.text((72, y), line, font=title_font, fill=INK)
        y += 56

    brief = vote.get("brief") or {}
    fg, bg = VERDICT_COLORS.get(vote["cls"], VERDICT_COLORS["held"])
    label = verdict_phrase(vote["vote"])
    label = label[0].upper() + label[1:]
    f = _font(36, True)
    y += 20
    w = d.textlength(label, font=f)
    d.rounded_rectangle((72, y, 72 + w + 48, y + 64), radius=32, fill=bg)
    d.text((96, y + 32), label, font=f, fill=fg, anchor="lm")
    score = brief.get("score")
    impact = brief.get("impact")
    if impact is not None and brief.get("impact_label"):
        tone = "#34d399" if impact > 0 else ("#f87171" if impact < 0 else INK_2)
        d.text((72 + w + 76, y + 32), f'Impact {brief["impact_label"]}', font=_font(44, True),
               fill=tone, anchor="lm")
    if score is not None:
        d.text((1128, y + 32), f"Net direction {score:+.2f}", font=_font(26, True),
               fill=MUTED, anchor="rm")
    y += 84

    rows = [r for r in (brief.get("rows") or []) if r.get("contribution")][:4]
    if rows:
        d.text((72, y), "WHAT MOVED THE VOTE", font=_font(22, True), fill=MUTED)
        y += 34
        top = max(abs(r["contribution"]) for r in brief["rows"] if r.get("contribution"))
        rest_sum = abs((score or 0) - sum(r["contribution"] for r in rows))
        top = max(top, rest_sum)
        name_font, num_font = _font(28, True), _font(26, True)
        for r in rows:
            c = r["contribution"]
            up = c > 0
            name = _wrap(d, r["name"], name_font, 470, 1)[0]
            d.text((72, y + 20), name, font=name_font, fill=INK, anchor="lm")
            d.text((560, y + 20), f'weight {r["weight"]}', font=_font(22), fill=MUTED, anchor="lm")
            bar_x, bar_w = 700, 300
            length = max(6, int(bar_w * abs(c) / top))
            d.rounded_rectangle((bar_x, y + 8, bar_x + length, y + 32), radius=8,
                                fill="#34d399" if up else "#f87171")
            d.text((1128, y + 20), f"{c:+.2f}", font=num_font,
                   fill="#34d399" if up else "#f87171", anchor="rm")
            y += 46
        rest = [r for r in (brief.get("rows") or []) if r.get("contribution")][len(rows):]
        if rest and score is not None:
            c = score - sum(r["contribution"] for r in rows)
            d.text((72, y + 20), f'{len(rest)} other value{"s" if len(rest) > 1 else ""}',
                   font=_font(26), fill=MUTED, anchor="lm")
            d.rounded_rectangle((700, y + 8, 700 + max(6, int(300 * abs(c) / top)), y + 32),
                                radius=8, fill=LINE)
            d.text((1128, y + 20), f"{c:+.2f}", font=_font(26, True), fill=MUTED, anchor="rm")
    d.text((72, 608), "AI-generated analysis, not human-reviewed · "
           + config.SITE_URL.split("//", 1)[-1].rstrip("/"), font=_font(22), fill=MUTED, anchor="ls")
    img.save(path, optimize=True)


def persona_title(bill: dict, vote: dict) -> str:
    name = bill["short_title"]
    if bill["legis_num"] not in name:
        name = f'{name} ({bill["legis_num"]})'
    return f'{name}: {vote["voter"]["name"]} {verdict_phrase(vote["vote"])}'


def persona_description(bill: dict, vote: dict) -> str:
    line = (vote.get("brief") or {}).get("bottom_line") or ""
    return clip(f'{vote["voter"]["name"]} {verdict_phrase(vote["vote"])} on {bill["legis_num"]}. {line}', 200)


def icons(out: Path) -> None:
    """PNG icons for platforms that don't take the SVG favicon (iOS home screen, some crawlers)."""
    from PIL import Image, ImageDraw
    for name, size in (("apple-touch-icon.png", 180), ("icon-512.png", 512)):
        img = Image.new("RGB", (size, size), "#0f172a")
        d = ImageDraw.Draw(img)
        d.text((size / 2, size / 2), "536", font=_font(int(size * 0.375), True), fill="#ffffff", anchor="mm")
        img.save(out / name, optimize=True)
