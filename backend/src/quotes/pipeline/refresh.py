"""Maintenance: re-derive metadata from the stored raw HTML snapshots.

When the parser learns something new (S2: BBC's section is in the Open Graph
article:section tag, not in JSON-LD), stored articles are corrected from the
exact bytes captured at collection time, never from a fresh download, which
could differ. Quotes copy the publication from their article, so they follow.
Idempotent: a second run changes nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from quotes.db.models import Article, Quote, Source
from quotes.logging import get_logger
from quotes.parse.article import ParseError, parse_section
from quotes.sources.base import SourceAdapter

log = get_logger(__name__)


@dataclass
class RefreshStats:
    checked: int = 0
    articles_updated: int = 0
    quotes_updated: int = 0
    missing_snapshot: int = 0

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def refresh_publications(
    session: Session, *, adapter: SourceAdapter, snapshots_dir: Path
) -> RefreshStats:
    stats = RefreshStats()
    articles = session.scalars(
        select(Article)
        .join(Source, Source.id == Article.source_id)
        .where(Source.slug == adapter.info.slug)
        .order_by(Article.id)
    )
    for article in articles:
        stats.checked += 1
        path = snapshots_dir / article.raw_html_path
        if not path.is_file():
            stats.missing_snapshot += 1
            log.warning("refresh.missing_snapshot", article_id=article.id)
            continue
        try:
            section = parse_section(path.read_text(encoding="utf-8"), article.fetched_url)
        except ParseError as exc:
            log.warning("refresh.parse_failed", article_id=article.id, error=str(exc))
            continue
        publication = adapter.publication_for(article.fetched_url, section)
        if publication != article.publication:
            log.info(
                "refresh.publication",
                article_id=article.id,
                old=article.publication,
                new=publication,
            )
            article.publication = publication
            stats.articles_updated += 1
        result = session.execute(
            update(Quote)
            .where(Quote.article_id == article.id, Quote.publication.is_distinct_from(publication))
            .values(publication=publication)
        )
        stats.quotes_updated += getattr(result, "rowcount", 0) or 0
    session.flush()
    return stats
