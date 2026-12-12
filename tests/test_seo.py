import json
import re
import xml.etree.ElementTree as ET

from seat536 import config, seo


def test_page_url_home_is_bare_domain():
    assert seo.page_url("index.html") == config.SITE_URL.rstrip("/") + "/"
    assert seo.page_url("weeks/2026-12-07/h-r-1.html").endswith("/weeks/2026-12-07/h-r-1.html")


def test_clip_breaks_at_word():
    out = seo.clip("word " * 60, 50)
    assert len(out) <= 50 and out.endswith("…") and "  " not in out


def test_verdict_phrase_matches_site_wording():
    assert seo.verdict_phrase("Toss-up") == "would be undecided"
    assert seo.verdict_phrase("Lean No") == "would lean No"
    assert seo.verdict_phrase("Yes") == "would vote Yes"


def test_built_site_has_seo_basics():
    from seat536 import site
    site.build()
    out = config.SITE_DIR
    robots = (out / "robots.txt").read_text()
    assert "Sitemap: " + seo.page_url("sitemap.xml") in robots
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [e.text for e in ET.parse(out / "sitemap.xml").getroot().findall("s:url/s:loc", ns)]
    assert seo.page_url("index.html") in locs
    assert not any("404" in u for u in locs)
    bills = [u for u in locs if "/weeks/" in u]
    assert bills
    for u in bills:
        rel = u[len(config.SITE_URL):]
        html = (out / rel).read_text()
        assert f'<link rel="canonical" href="{u}">' in html
        img = re.search(r'<meta property="og:image" content="([^"]+)"', html).group(1)
        assert "?v=" in img and (out / img[len(config.SITE_URL):].split("?")[0]).exists()
        ld = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S).group(1)
        assert json.loads(ld)[0]["@type"] == "Article"
        assert "github.io" not in html
