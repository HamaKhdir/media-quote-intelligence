"""Backfill: collect a past period, then report coverage day by day.

The backfill reuses every daily step (relevance, fetch, candidates, LLM
selection, V1-V10, claims, dedup); only discovery differs. Re-running it is
safe and cheap: stored articles are skipped and judged candidates are never
sent to the LLM again.

The coverage report lists, for each London day of the period, the articles
stored and the verified quotes, and names every day without articles, with
how many items the topic pages listed for it. An empty day is then either
explained (nothing was listed) or a lead to investigate (items were listed
but none were stored).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from quotes.db.models import Article, Quote, QuoteStatus
from quotes.report.render import LONDON
from quotes.sources.base import DiscoveredItem


def london_window(since: date, until: date) -> tuple[datetime, datetime]:
    """[start, end) in UTC covering whole London days from `since` to `until`."""
    start = datetime.combine(since, time.min, tzinfo=LONDON)
    end = datetime.combine(until + timedelta(days=1), time.min, tzinfo=LONDON)
    return start.astimezone(UTC), end.astimezone(UTC)


def london_day(moment: datetime) -> date:
    return moment.astimezone(LONDON).date()


@dataclass(frozen=True)
class DayCoverage:
    day: date
    articles: int
    quotes: int


def listed_per_day(items: list[DiscoveredItem]) -> dict[date, set[str]]:
    """The distinct URLs each London day listed, by the channel's own date."""
    listed: dict[date, set[str]] = {}
    for item in items:
        if item.listed_at is not None:
            listed.setdefault(london_day(item.listed_at), set()).add(item.url)
    return listed


def stored_urls(session: Session) -> set[str]:
    return set(session.scalars(select(Article.canonical_url)))


def day_coverage(session: Session, since: date, until: date) -> list[DayCoverage]:
    start, end = london_window(since, until)
    published = session.scalars(
        select(Article.published_at).where(
            Article.published_at >= start, Article.published_at < end
        )
    )
    quoted = session.scalars(
        select(Quote.publication_date).where(
            Quote.status == QuoteStatus.verified,
            Quote.publication_date >= start,
            Quote.publication_date < end,
        )
    )
    articles: dict[date, int] = {}
    quotes: dict[date, int] = {}
    for moment in published:
        articles[london_day(moment)] = articles.get(london_day(moment), 0) + 1
    for moment in quoted:
        quotes[london_day(moment)] = quotes.get(london_day(moment), 0) + 1
    days = [since + timedelta(days=n) for n in range((until - since).days + 1)]
    return [DayCoverage(d, articles.get(d, 0), quotes.get(d, 0)) for d in days]


def _why_empty(urls: set[str], stored: set[str]) -> str:
    if not urls:
        return "the topic pages listed nothing for this day"
    missing = len(urls - stored)
    if not missing:
        # A story is listed by its last update; it counts on its publication day.
        return (
            f"{len(urls)} listed item(s), all stored under an earlier publication date "
            "(updated on this day)"
        )
    return f"{missing} of {len(urls)} listed item(s) not stored: investigate"


def render_coverage(
    rows: list[DayCoverage], *, listed: dict[date, set[str]], stored: set[str]
) -> str:
    first, last = rows[0].day, rows[-1].day
    total_articles = sum(r.articles for r in rows)
    total_quotes = sum(r.quotes for r in rows)
    lines = [
        f"# Backfill coverage — {first:%d %b %Y} to {last:%d %b %Y}",
        "",
        f"{total_articles} articles and {total_quotes} verified quotes over {len(rows)} days.",
        "",
        "| Day | Articles | Verified quotes |",
        "|---|---|---|",
        *(f"| {r.day:%Y-%m-%d} | {r.articles} | {r.quotes} |" for r in rows),
        "",
        "## Days without articles",
        "",
    ]
    empty = [r.day for r in rows if r.articles == 0]
    if not empty:
        lines.append("None.")
    for day in empty:
        lines.append(f"- {day:%Y-%m-%d}: {_why_empty(listed.get(day, set()), stored)}")
    return "\n".join(lines) + "\n"
