"""Collect step: discover -> score -> fetch -> parse -> store articles.

Fully deterministic (no LLM). Each article that fails is logged with its
reason and counted; it never aborts the run (one bad page must not cost
us the rest of the day's coverage).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from quotes.db.models import Article, Run, RunStatus, RunType, Source
from quotes.discovery.relevance import RelevanceResult, RelevanceScorer
from quotes.discovery.urls import canonicalize
from quotes.fetch.http import DisallowedByRobots, Fetcher, FetchError
from quotes.logging import get_logger
from quotes.parse.article import ParseError, parse_article
from quotes.sources.base import DiscoveredItem, SourceAdapter, SourceInfo

log = get_logger(__name__)


@dataclass
class CollectStats:
    discovered: int = 0
    unique_articles: int = 0
    relevant: int = 0
    already_stored: int = 0
    fetched: int = 0
    stored: int = 0
    outside_window: int = 0  # backfill only: published outside the requested dates
    failed: dict[str, int] = field(default_factory=dict)

    def fail(self, reason: str) -> None:
        self.failed[reason] = self.failed.get(reason, 0) + 1

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def ensure_source(session: Session, info: SourceInfo) -> Source:
    source = session.scalar(select(Source).where(Source.slug == info.slug))
    if source is None:
        source = Source(slug=info.slug, name=info.name, base_url=info.base_url)
        session.add(source)
        session.flush()
    return source


def start_run(session: Session, run_type: RunType, params: dict[str, Any]) -> Run:
    run = Run(type=run_type, status=RunStatus.running, params=params, stats={})
    session.add(run)
    session.flush()
    return run


def select_relevant(
    items: list[DiscoveredItem], adapter: SourceAdapter, scorer: RelevanceScorer
) -> list[tuple[DiscoveredItem, RelevanceResult]]:
    """De-duplicate by canonical URL, keep the best-scoring sighting of each article."""
    best: dict[str, tuple[DiscoveredItem, RelevanceResult]] = {}
    for item in items:
        if not adapter.is_article_url(item.url):
            continue
        result = scorer.score(
            title=item.title, url=item.url, summary=item.summary, discovered_via=item.discovered_via
        )
        current = best.get(item.url)
        if current is None or result.score > current[1].score:
            best[item.url] = (item, result)
    ranked = sorted(
        best.values(),
        key=lambda pair: pair[0].listed_at or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )
    return ranked


def collect(
    session: Session,
    *,
    adapter: SourceAdapter,
    fetcher: Fetcher,
    scorer: RelevanceScorer,
    run: Run,
    limit: int | None = None,
    discovered: list[DiscoveredItem] | None = None,
    window: tuple[datetime, datetime] | None = None,
) -> CollectStats:
    """Store relevant new articles.

    `discovered` defaults to the adapter's daily channels. A backfill passes
    its own items and a [start, end) `window`: only articles whose JSON-LD
    publication date falls inside it are stored.
    """
    stats = CollectStats()
    source = ensure_source(session, adapter.info)

    if discovered is None:
        discovered = adapter.discover_daily(fetcher)
    stats.discovered = len(discovered)
    candidates = select_relevant(discovered, adapter, scorer)
    stats.unique_articles = len(candidates)
    relevant = [(i, r) for i, r in candidates if r.relevant]
    stats.relevant = len(relevant)

    known = set(
        session.scalars(select(Article.canonical_url).where(Article.source_id == source.id))
    )
    todo = [(i, r) for i, r in relevant if i.url not in known]
    stats.already_stored = len(relevant) - len(todo)
    if window is not None:
        # Listed before the window means published before it: no fetch needed.
        listed_early = [(i, r) for i, r in todo if i.listed_at and i.listed_at < window[0]]
        stats.outside_window += len(listed_early)
        todo = [pair for pair in todo if pair not in listed_early]
    if limit is not None:
        todo = todo[:limit]

    for item, relevance in todo:
        bound = log.bind(run_id=run.id, url=item.url)
        try:
            page = fetcher.get(item.url)
            stats.fetched += 1
            parsed = parse_article(page.text, page.final_url, boilerplate=adapter.info.boilerplate)
        except DisallowedByRobots:
            stats.fail("robots_disallowed")
            bound.info("collect.skip", reason="robots_disallowed")
            continue
        except FetchError as exc:
            stats.fail("fetch_error")
            bound.warning("collect.fetch_failed", error=str(exc))
            continue
        except ParseError as exc:
            stats.fail("parse_error")
            bound.warning("collect.parse_failed", error=str(exc))
            continue

        if window is not None and not window[0] <= parsed.published_at < window[1]:
            stats.outside_window += 1
            bound.info("collect.skip", reason="outside_window", published=str(parsed.published_at))
            continue

        article = Article(
            source_id=source.id,
            canonical_url=canonicalize(parsed.canonical_url or page.final_url),
            fetched_url=page.final_url,
            title=parsed.title,
            publication=adapter.publication_for(page.final_url, parsed.section),
            authors=parsed.authors,
            published_at=parsed.published_at,
            modified_at=parsed.modified_at,
            discovered_via=item.discovered_via,
            relevance_score=relevance.score,
            matched_rules=list(relevance.matched_rules),
            http_status=page.status,
            content_sha256=page.sha256,
            # Relative to the snapshots directory, so the database is portable.
            raw_html_path=str(page.snapshot_path.relative_to(fetcher.snapshots_dir)),
            text=parsed.text,
            paragraphs=parsed.paragraphs,
            run_id=run.id,
        )
        session.add(article)
        session.flush()
        stats.stored += 1
        bound.info(
            "collect.stored",
            article_id=article.id,
            paragraphs=len(parsed.paragraphs),
            score=relevance.score,
            rules=relevance.matched_rules,
        )
    return stats
