"""BBC News adapter.

Discovery channels (validated in spike S0, see docs/spikes/S0-source-access.md):
- RSS (Europe feed): newest stories, shallow.
- News sitemap: ~48 hours of URLs with titles and publication dates.
- Editor-curated topic pages ("War in Ukraine", "Ukraine"): titled, dated,
  paginated back to 2025 — also used for backfill.
All three are deterministic; their union is de-duplicated by canonical URL.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import feedparser
from lxml import etree

from quotes.discovery.urls import canonicalize
from quotes.fetch.http import Fetcher, FetchError
from quotes.logging import get_logger
from quotes.sources.base import DiscoveredItem, SourceInfo

log = get_logger(__name__)

RSS_FEEDS = ["https://feeds.bbci.co.uk/news/world/europe/rss.xml"]
NEWS_SITEMAP_INDEX = "https://www.bbc.co.uk/sitemaps/https-index-uk-news.xml"
TOPICS = {
    "topic:war_in_ukraine": "https://www.bbc.co.uk/news/topics/c1vw6q14rzqt",
    "topic:ukraine": "https://www.bbc.co.uk/news/topics/cx1m7zg0gzdt",
}

# BBC serves at most 42 topic pages (24 items each); "War in Ukraine" page 42
# reaches October 2025 (spike S0). The cap also bounds a runaway loop.
MAX_TOPIC_PAGES = 42

SITEMAP_NS = {
    "sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
    "news": "http://www.google.com/schemas/sitemap-news/0.9",
}
# Text articles only for now; live pages and videos get dedicated parsers later.
ARTICLE_PATH = re.compile(r"^https://www\.bbc\.co\.uk/news/articles/[a-z0-9]+$")
INITIAL_DATA = re.compile(r'window\.__INITIAL_DATA__\s*=\s*("(?:[^"\\]|\\.)*")')

# Lines BBC pages leave in the extracted body (found in S0).
BOILERPLATE = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"-?\s*Published",
        r"-?\s*Updated",
        r"-?\s*\d+ (minutes?|hours?|days?) ago",
        r"Getty Images",
        r"Reuters|EPA|AFP|PA Media|BBC",  # bare photo credits
        r"(Watch|Listen|Related): .*",
        r"Sign up for .*",
    )
]


def _xml(content: bytes) -> etree._Element:
    # Untrusted XML: no entity expansion, no network access (XXE protection).
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.fromstring(content, parser)


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class BBCAdapter:
    info = SourceInfo(
        slug="bbc", name="BBC News", base_url="https://www.bbc.co.uk/news", boilerplate=BOILERPLATE
    )

    # ------------------------------------------------------------ discovery ---

    def discover_daily(self, fetcher: Fetcher) -> list[DiscoveredItem]:
        items: list[DiscoveredItem] = []
        for name, channel in (
            ("rss", self._from_rss),
            ("news_sitemap", self._from_news_sitemap),
            ("topics", self._from_topics_first_page),
        ):
            try:
                found = channel(fetcher)
                log.info("discovery.channel", source="bbc", channel=name, items=len(found))
                items.extend(found)
            except (FetchError, etree.XMLSyntaxError, ValueError) as exc:
                # One broken channel must not stop the others (graceful degradation).
                log.warning("discovery.channel_failed", source="bbc", channel=name, error=str(exc))
        return items

    def _from_rss(self, fetcher: Fetcher) -> list[DiscoveredItem]:
        out = []
        for feed_url in RSS_FEEDS:
            feed = feedparser.parse(fetcher.get(feed_url, snapshot=False).content)
            for e in feed.entries:
                out.append(
                    DiscoveredItem(
                        url=canonicalize(e.get("link", "")),
                        title=e.get("title", ""),
                        summary=e.get("summary", ""),
                        discovered_via="rss",
                    )
                )
        return out

    def _from_news_sitemap(self, fetcher: Fetcher) -> list[DiscoveredItem]:
        index = _xml(fetcher.get(NEWS_SITEMAP_INDEX, snapshot=False).content)
        out = []
        for loc in index.findall(".//sm:sitemap/sm:loc", SITEMAP_NS):
            child = _xml(fetcher.get(str(loc.text), snapshot=False).content)
            for url in child.findall(".//sm:url", SITEMAP_NS):
                out.append(
                    DiscoveredItem(
                        url=canonicalize(url.findtext("sm:loc", "", SITEMAP_NS)),
                        title=url.findtext(".//news:title", "", SITEMAP_NS),
                        discovered_via="news_sitemap",
                        listed_at=_dt(url.findtext(".//news:publication_date", None, SITEMAP_NS)),
                    )
                )
        return out

    def _from_topics_first_page(self, fetcher: Fetcher) -> list[DiscoveredItem]:
        out = []
        for via, base in TOPICS.items():
            out.extend(self.topic_page(fetcher, via, base, page=1))
        return out

    def topic_page(self, fetcher: Fetcher, via: str, base: str, page: int) -> list[DiscoveredItem]:
        """One page of an editor-curated topic (used daily for page 1, and for backfill)."""
        html = fetcher.get(f"{base}?page={page}", snapshot=False).text
        return parse_topic_page(html, via)

    def discover_since(self, fetcher: Fetcher, since: datetime) -> list[DiscoveredItem]:
        """Backfill: walk each topic's pages back until nothing is newer than `since`.

        Topic pages list stories by `lastPublished`, newest first. A story is
        never last published before it was first published, so a page whose
        every dated item is older than `since` holds nothing from the window,
        and neither do the pages after it. Items whose date cannot be read are
        kept: the article's own JSON-LD date decides later.
        """
        items: list[DiscoveredItem] = []
        for via, base in TOPICS.items():
            pages = 0
            try:
                for page in range(1, MAX_TOPIC_PAGES + 1):
                    pages = page
                    found = self.topic_page(fetcher, via, base, page=page)
                    fresh = [i for i in found if i.listed_at is None or i.listed_at >= since]
                    items.extend(fresh)
                    if not fresh:
                        break
            except (FetchError, ValueError) as exc:
                log.warning("discovery.topic_failed", source="bbc", topic=via, error=str(exc))
            log.info("discovery.topic_walked", source="bbc", topic=via, pages=pages)
        return items

    # -------------------------------------------------------------- helpers ---

    def is_article_url(self, url: str) -> bool:
        return bool(ARTICLE_PATH.match(url))

    def publication_for(self, url: str, section: str | None) -> str:
        if not section:
            return "BBC News"
        # Sections such as "BBC Verify" are BBC brands in their own right.
        return section if section.startswith("BBC ") else f"BBC News - {section}"


def parse_topic_page(html: str, via: str) -> list[DiscoveredItem]:
    """Read items from the JSON state BBC embeds in server-rendered topic pages.

    Reading window.__INITIAL_DATA__ is sturdier than CSS selectors, which
    change with every redesign. Items are recognised by shape (a title, an
    href and a lastPublished timestamp), wherever they sit in the tree.
    """
    m = INITIAL_DATA.search(html)
    if not m:
        raise ValueError("topic page has no __INITIAL_DATA__ block")
    data = json.loads(json.loads(m.group(1)))  # a JSON string that contains JSON
    found: dict[str, DiscoveredItem] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            title = node.get("contentTitle") or node.get("title")
            # Live BBC data uses "url"; older/other payloads use "href".
            href = node.get("href") or node.get("url")
            ts = node.get("lastPublished")
            if isinstance(title, str) and isinstance(href, str) and isinstance(ts, str):
                url = canonicalize(
                    href if href.startswith("http") else f"https://www.bbc.co.uk{href}"
                )
                found.setdefault(
                    url,
                    DiscoveredItem(
                        url=url,
                        title=title,
                        summary=str(node.get("description") or ""),
                        discovered_via=via,
                        listed_at=_dt(ts),
                    ),
                )
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return list(found.values())
