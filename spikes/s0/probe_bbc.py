# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27", "protego>=0.3", "feedparser>=6.0", "lxml>=5.0",
#                 "trafilatura>=1.12", "extruct>=0.17"]
# ///
"""S0 / step 2: can we discover and parse BBC articles deterministically?

Questions this probe answers:
  1. Does the RSS feed give us today's Europe/Ukraine stories?
  2. Does the news sitemap give us a wider, still-recent list?
  3. Does an archive sitemap reach back to 1 October 2026 (needed for backfill)?
  4. Does one real article yield clean text (trafilatura) and reliable
     metadata from JSON-LD (extruct)?
"""

from __future__ import annotations

import re

import extruct
import feedparser
import trafilatura
from lxml import etree

from common import allowed, client, report, save

RSS_FEEDS = [
    "https://feeds.bbci.co.uk/news/world/europe/rss.xml",
    "https://feeds.bbci.co.uk/news/world/rss.xml",
]
NEWS_SITEMAP_INDEX = "https://www.bbc.co.uk/sitemaps/https-index-uk-news.xml"
ARCHIVE_SITEMAP_INDEX = "https://www.bbc.co.uk/sitemaps/https-index-uk-archive.xml"

# Deterministic keyword gate used only to pick a sample article for this spike;
# the real relevance rules live in config/relevance_rules.yaml (S2).
UKRAINE_RE = re.compile(r"\b(ukrain\w*|kyiv|zelensk\w*|kremlin|putin|donbas|crimea)\b", re.I)

SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
              "news": "http://www.google.com/schemas/sitemap-news/0.9"}


def parse_xml(content: bytes) -> etree._Element:
    # resolve_entities/no_network guard against XXE in untrusted XML.
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    return etree.fromstring(content, parser)


def probe_rss(http) -> dict:
    out = {}
    for url in RSS_FEEDS:
        resp = http.get(url)
        feed = feedparser.parse(resp.content)
        hits = [e for e in feed.entries if UKRAINE_RE.search(f"{e.get('title','')} {e.get('summary','')}")]
        out[url] = {
            "status": resp.status_code,
            "entries": len(feed.entries),
            "ukraine_related": len(hits),
            "sample": [{"title": e.title, "link": e.link, "published": e.get("published")} for e in hits[:5]],
        }
    return out


def probe_sitemap_index(http, index_url: str, max_children: int = 3) -> dict:
    """Read a sitemap index and peek into its first few child sitemaps."""
    if not allowed(http, index_url):
        return {"allowed": False}
    resp = http.get(index_url)
    root = parse_xml(resp.content)
    children = [loc.text for loc in root.findall(".//sm:sitemap/sm:loc", SITEMAP_NS)]
    peek = []
    for child in children[:max_children]:
        c = http.get(child)
        croot = parse_xml(c.content)
        urls = croot.findall(".//sm:url", SITEMAP_NS)
        dates = [d.text for d in croot.findall(".//news:publication_date", SITEMAP_NS)] or \
                [d.text for d in croot.findall(".//sm:lastmod", SITEMAP_NS)]
        peek.append({"sitemap": child, "status": c.status_code, "urls": len(urls),
                     "min_date": min(dates) if dates else None,
                     "max_date": max(dates) if dates else None})
    return {"allowed": True, "status": resp.status_code, "child_sitemaps": len(children),
            "first_children": children[:5], "last_children": children[-5:], "peek": peek}


def probe_article(http, url: str) -> dict:
    if not allowed(http, url):
        return {"url": url, "allowed": False}
    resp = http.get(url)
    html = resp.text
    save("bbc_article.html", html)

    meta = extruct.extract(html, base_url=str(resp.url), syntaxes=["json-ld"], uniform=True)
    articles = [m for m in meta.get("json-ld", [])
                if str(m.get("@type", "")).lower() in {"newsarticle", "reportagenewsarticle", "article"}]
    ld = articles[0] if articles else {}

    text = trafilatura.extract(html, include_formatting=True, include_comments=False,
                               favor_precision=True, output_format="markdown") or ""
    save("bbc_article.md", text)
    paragraphs = [p for p in text.split("\n") if p.strip()]
    quote_marks = len(re.findall(r"[“\"][^”\"]{20,}[”\"]", text))

    return {
        "url": url, "final_url": str(resp.url), "status": resp.status_code,
        "jsonld_types": [m.get("@type") for m in meta.get("json-ld", [])],
        "headline": ld.get("headline"), "datePublished": ld.get("datePublished"),
        "dateModified": ld.get("dateModified"), "author": ld.get("author"),
        "text_chars": len(text), "paragraphs": len(paragraphs),
        "direct_quote_spans_found": quote_marks,
        "first_paragraphs": paragraphs[:4],
    }


def main() -> None:
    with client() as http:
        rss = probe_rss(http)
        sample_url = next((s["link"] for f in rss.values() for s in f["sample"]), None)
        result = {
            "rss": rss,
            "news_sitemap": probe_sitemap_index(http, NEWS_SITEMAP_INDEX),
            "archive_sitemap": probe_sitemap_index(http, ARCHIVE_SITEMAP_INDEX, max_children=2),
            "article": probe_article(http, sample_url) if sample_url else None,
        }
    report("bbc", result)


if __name__ == "__main__":
    main()
