"""The source port: what every publisher adapter must provide.

The pipeline only talks to this interface, so adding a publisher means
adding one adapter class (and later, one YAML file) — no pipeline changes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from quotes.fetch.http import Fetcher


@dataclass(frozen=True)
class DiscoveredItem:
    """An article URL found by a discovery channel, before fetching."""

    url: str
    title: str
    discovered_via: str  # "rss", "news_sitemap", "topic:war_in_ukraine", ...
    summary: str = ""
    listed_at: datetime | None = None  # channel's own timestamp; NOT the publication date


@dataclass(frozen=True)
class SourceInfo:
    slug: str
    name: str
    base_url: str
    boilerplate: list[re.Pattern[str]] = field(default_factory=list)


class SourceAdapter(Protocol):
    info: SourceInfo

    def discover_daily(self, fetcher: Fetcher) -> list[DiscoveredItem]:
        """Recent articles for the daily run (deterministic channels only)."""
        ...

    def discover_since(self, fetcher: Fetcher, since: datetime) -> list[DiscoveredItem]:
        """Older articles for a backfill: everything listed at or after `since`."""
        ...

    def is_article_url(self, url: str) -> bool:
        """True for article pages we can parse (filters out video, sport, live...)."""
        ...

    def publication_for(self, url: str, section: str | None) -> str:
        """Human-readable publication name, e.g. 'BBC News - Europe'."""
        ...
