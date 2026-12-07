"""Re-verification: is every shown quote still in its article today?

A publisher can correct or remove a quote after publication. Each article
with verified quotes in the report window is downloaded again and every one
of its quotes is checked, by code, against the page as it is now: the same
exact-text test as V1 at collection time. No LLM is involved.

- Still there: `last_verified_at` moves forward.
- Gone: the quote becomes `withdrawn` and leaves the report. It is never
  deleted, and the page that no longer contains it is kept as evidence.
- The download failed: nothing is withdrawn. Absence of a page is not
  evidence that a quote was removed.
- Most quotes of one article gone at once: nothing is withdrawn either. A
  consent wall, an error page or a redesign is far more likely than an
  editor removing most quotes, so the article is flagged for a person.

Quotes that depended on a withdrawn quote are released: its duplicates get
a new kept quote, and a quote it had superseded is current again, because
the statement that overtook it is no longer published.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from quotes.db.models import Article, Quote, QuoteStatus, Reverification
from quotes.fetch.http import DisallowedByRobots, Fetcher, FetchError
from quotes.logging import get_logger
from quotes.verify.checks import normalise, snapshot_text

log = get_logger(__name__)

# More than this share of an article's quotes missing (and at least two) is
# treated as a bad download, not as removals.
SUSPICIOUS_SHARE = 0.5


@dataclass
class ReverifyStats:
    articles: int = 0
    unchanged: int = 0  # byte-identical page
    confirmed: int = 0  # page changed, every quote still there
    changed: int = 0  # at least one quote withdrawn
    suspicious: int = 0  # most quotes missing: nothing withdrawn
    failed: dict[str, int] = field(default_factory=dict)
    quotes_checked: int = 0
    quotes_withdrawn: int = 0
    released: int = 0  # quotes shown again because what hid them was withdrawn

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def is_suspicious(checked: int, missing: int) -> bool:
    return missing >= 2 and missing / checked > SUSPICIOUS_SHARE


def _release_dependants(session: Session, withdrawn: Quote) -> int:
    """Show again what `withdrawn` was hiding. Returns how many quotes that is."""
    released = 0
    duplicates = list(
        session.scalars(
            select(Quote)
            .where(Quote.duplicate_of_id == withdrawn.id, Quote.status == QuoteStatus.verified)
            .order_by(Quote.publication_date, Quote.id)
        )
    )
    if duplicates:
        kept, rest = duplicates[0], duplicates[1:]
        kept.duplicate_of_id, kept.duplicate_method = None, None
        for dup in rest:
            dup.duplicate_of_id = kept.id
        released += 1
    for older in session.scalars(select(Quote).where(Quote.superseded_by_id == withdrawn.id)):
        older.superseded_by_id = None
        released += 1
    return released


def reverify_window(
    session: Session,
    *,
    fetcher: Fetcher,
    start: datetime,
    end: datetime,
    run_id: int,
    now: datetime | None = None,
) -> ReverifyStats:
    now = now or datetime.now(UTC)
    stats = ReverifyStats()
    quotes = session.scalars(
        select(Quote)
        .where(
            Quote.status == QuoteStatus.verified,
            Quote.publication_date >= start,
            Quote.publication_date < end,
        )
        .order_by(Quote.article_id, Quote.id)
    )
    by_article: dict[int, list[Quote]] = {}
    for quote in quotes:
        by_article.setdefault(quote.article_id, []).append(quote)

    for article_id, article_quotes in by_article.items():
        article = session.get_one(Article, article_id)
        stats.articles += 1
        record = Reverification(
            article_id=article.id, run_id=run_id, checked_at=now, quotes_checked=len(article_quotes)
        )
        session.add(record)
        try:
            page = fetcher.get(article.canonical_url)
        except (DisallowedByRobots, FetchError) as exc:
            reason = "robots_disallowed" if isinstance(exc, DisallowedByRobots) else "fetch_error"
            stats.failed[reason] = stats.failed.get(reason, 0) + 1
            record.outcome, record.detail = "failed", str(exc)[:500]
            log.warning("reverify.fetch_failed", url=article.canonical_url, error=str(exc))
            continue
        record.content_sha256 = page.sha256
        record.snapshot_path = str(page.snapshot_path.relative_to(fetcher.snapshots_dir))
        stats.quotes_checked += len(article_quotes)

        if page.sha256 == article.content_sha256:
            missing: list[Quote] = []
            record.outcome = "unchanged"
            stats.unchanged += 1
        else:
            page_text = snapshot_text(page.content)
            missing = [q for q in article_quotes if normalise(q.text) not in page_text]
            record.quotes_missing = len(missing)
            if is_suspicious(len(article_quotes), len(missing)):
                record.outcome = "suspicious"
                record.detail = "most quotes missing at once: treated as a bad download"
                stats.suspicious += 1
                log.warning(
                    "reverify.suspicious",
                    url=article.canonical_url,
                    checked=len(article_quotes),
                    missing=len(missing),
                )
                continue  # no quote of this article is touched
            record.outcome = "changed" if missing else "confirmed"
            stats.changed += int(bool(missing))
            stats.confirmed += int(not missing)

        gone = {q.id for q in missing}
        for quote in article_quotes:
            if quote.id not in gone:
                quote.last_verified_at = now
                continue
            quote.status = QuoteStatus.withdrawn
            # Reassign (not mutate) so SQLAlchemy notices the JSON change.
            quote.verification = {
                **(quote.verification or {}),
                "reverify": {
                    "ok": False,
                    "detail": "text no longer found in the article",
                    "at": now.isoformat(),
                    "snapshot": record.snapshot_path,
                },
            }
            stats.quotes_withdrawn += 1
            stats.released += _release_dependants(session, quote)
            log.info("quote_withdrawn", quote_id=quote.id, url=article.canonical_url)
    session.flush()
    log.info("reverified", **stats.as_dict())
    return stats
