"""Backfill: topic-page pagination, the date window, and per-day coverage."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from quotes.db.models import (
    Article,
    Base,
    Quote,
    QuoteStatus,
    QuoteType,
    Run,
    RunStatus,
    RunType,
    Source,
)
from quotes.discovery.relevance import default_scorer
from quotes.fetch.http import Fetcher
from quotes.pipeline.backfill import (
    DayCoverage,
    day_coverage,
    listed_per_day,
    london_window,
    render_coverage,
)
from quotes.pipeline.collect import collect
from quotes.sources.base import DiscoveredItem
from quotes.sources.bbc import MAX_TOPIC_PAGES, TOPICS, BBCAdapter

FIXTURES = Path(__file__).parent / "fixtures"
ROBOTS = "User-agent: *\nAllow: /\n"
WAR, UKRAINE = TOPICS["topic:war_in_ukraine"], TOPICS["topic:ukraine"]
SINCE = datetime(2026, 10, 1, tzinfo=UTC)


def topic_html(items: list[tuple[str, str]]) -> str:
    """A topic page whose embedded state lists (article id, lastPublished) items."""
    nodes: list[dict[str, Any]] = []
    for slug, ts in items:
        nodes.append(
            {"title": f"Ukraine story {slug}", "url": f"/news/articles/{slug}", "lastPublished": ts}
        )
    state = json.dumps(json.dumps({"data": {"items": nodes}}))
    return f"<html><body><script>window.__INITIAL_DATA__={state};</script></body></html>"


@pytest.fixture
def fetcher(tmp_path: Path) -> Fetcher:
    return Fetcher(user_agent="test", snapshots_dir=tmp_path, per_host_delay_s=0, max_attempts=1)


def mock_topic(base: str, pages: dict[int, str]) -> dict[int, respx.Route]:
    return {n: respx.get(f"{base}?page={n}").respond(200, text=html) for n, html in pages.items()}


# ------------------------------------------------------------- discovery ---


@respx.mock
def test_pagination_stops_at_the_first_page_older_than_the_start(fetcher: Fetcher) -> None:
    respx.get("https://www.bbc.co.uk/robots.txt").respond(200, text=ROBOTS)
    war = mock_topic(
        WAR,
        {
            1: topic_html([("a1", "2026-12-05T10:00:00Z"), ("a2", "2026-11-20T10:00:00Z")]),
            2: topic_html([("a3", "2026-10-02T10:00:00Z"), ("a4", "2026-09-28T10:00:00Z")]),
            3: topic_html([("a5", "2026-09-20T10:00:00Z")]),
            4: topic_html([("a6", "2026-09-01T10:00:00Z")]),
        },
    )
    mock_topic(UKRAINE, {1: topic_html([])})

    items = BBCAdapter().discover_since(fetcher, SINCE)

    assert [i.url.rsplit("/", 1)[1] for i in items] == ["a1", "a2", "a3"]
    assert war[3].called and not war[4].called  # page 3 had nothing new: stop


@respx.mock
def test_items_with_an_unreadable_listing_date_are_kept(fetcher: Fetcher) -> None:
    respx.get("https://www.bbc.co.uk/robots.txt").respond(200, text=ROBOTS)
    # The article's own JSON-LD date decides later.
    mock_topic(WAR, {1: topic_html([("a1", "yesterday")]), 2: topic_html([])})
    mock_topic(UKRAINE, {1: topic_html([])})
    items = BBCAdapter().discover_since(fetcher, SINCE)
    assert [i.url for i in items] == ["https://www.bbc.co.uk/news/articles/a1"]


@respx.mock
def test_pagination_never_goes_past_the_page_cap(fetcher: Fetcher) -> None:
    respx.get("https://www.bbc.co.uk/robots.txt").respond(200, text=ROBOTS)
    always_new = respx.get(url__startswith=WAR).respond(
        200, text=topic_html([("a1", "2026-12-05T10:00:00Z")])
    )
    mock_topic(UKRAINE, {1: topic_html([])})
    BBCAdapter().discover_since(fetcher, SINCE)
    assert always_new.call_count == MAX_TOPIC_PAGES


@respx.mock
def test_one_broken_topic_does_not_stop_the_other(fetcher: Fetcher) -> None:
    respx.get("https://www.bbc.co.uk/robots.txt").respond(200, text=ROBOTS)
    respx.get(f"{WAR}?page=1").respond(500)
    mock_topic(UKRAINE, {1: topic_html([("u1", "2026-11-01T10:00:00Z")]), 2: topic_html([])})
    items = BBCAdapter().discover_since(fetcher, SINCE)
    assert [i.discovered_via for i in items] == ["topic:ukraine"]


# --------------------------------------------------------------- collect ---


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _run(session: Session) -> Run:
    run = Run(type=RunType.backfill, status=RunStatus.running, params={}, stats={})
    session.add(run)
    session.flush()
    return run


ARTICLE_URL = "https://www.bbc.co.uk/news/articles/ctest123abco"  # published 3 Dec 2026


def _item(listed: datetime | None) -> DiscoveredItem:
    return DiscoveredItem(
        url=ARTICLE_URL,
        title="Ukraine war: talks",
        discovered_via="topic:war_in_ukraine",
        listed_at=listed,
    )


@respx.mock
@pytest.mark.parametrize(
    ("since", "until", "stored"),
    [
        (date(2026, 12, 1), date(2026, 12, 5), 1),  # inside the window
        (date(2026, 10, 1), date(2026, 10, 31), 0),  # published after the window
    ],
)
def test_the_window_uses_the_articles_own_publication_date(
    session: Session, fetcher: Fetcher, since: date, until: date, stored: int
) -> None:
    respx.get("https://www.bbc.co.uk/robots.txt").respond(200, text=ROBOTS)
    html = (FIXTURES / "bbc_article.html").read_text(encoding="utf-8")
    respx.get(ARTICLE_URL).mock(return_value=httpx.Response(200, text=html))

    stats = collect(
        session,
        adapter=BBCAdapter(),
        fetcher=fetcher,
        scorer=default_scorer(),
        run=_run(session),
        discovered=[_item(datetime(2026, 12, 5, tzinfo=UTC))],
        window=london_window(since, until),
    )
    assert stats.stored == stored
    assert stats.outside_window == 1 - stored
    assert len(session.scalars(select(Article)).all()) == stored


@respx.mock
def test_items_listed_before_the_window_are_not_fetched(session: Session, fetcher: Fetcher) -> None:
    respx.get("https://www.bbc.co.uk/robots.txt").respond(200, text=ROBOTS)
    page = respx.get(ARTICLE_URL).respond(200, text="never fetched")
    stats = collect(
        session,
        adapter=BBCAdapter(),
        fetcher=fetcher,
        scorer=default_scorer(),
        run=_run(session),
        discovered=[_item(datetime(2026, 9, 30, tzinfo=UTC))],
        window=london_window(date(2026, 10, 1), date(2026, 10, 31)),
    )
    # lastPublished is never earlier than the publication date, so it is safe to skip.
    assert not page.called and stats.outside_window == 1


def test_london_window_covers_whole_london_days() -> None:
    start, end = london_window(date(2026, 10, 1), date(2026, 10, 31))
    assert start == datetime(2026, 9, 30, 23, 0, tzinfo=UTC)  # BST: London is UTC+1
    assert end == datetime(2026, 11, 1, 0, 0, tzinfo=UTC)  # GMT again from 25 Oct


# -------------------------------------------------------------- coverage ---


def _article(session: Session, src: Source, run: Run, n: int, published: datetime) -> Article:
    art = Article(
        source_id=src.id,
        canonical_url=f"https://site.test/{n}",
        fetched_url=f"https://site.test/{n}",
        title=f"A{n}",
        published_at=published,
        discovered_via="topic:war_in_ukraine",
        relevance_score=5,
        matched_rules=[],
        http_status=200,
        content_sha256="0" * 64,
        raw_html_path="x",
        text="",
        run_id=run.id,
        paragraphs=["p"],
    )
    session.add(art)
    session.flush()
    return art


def _quote(session: Session, art: Article, status: QuoteStatus) -> None:
    session.add(
        Quote(
            text="q",
            source_id=art.source_id,
            source_name="BBC News",
            publication_date=art.published_at,
            article_title=art.title,
            article_url=art.canonical_url,
            extraction_date=art.published_at,
            quote_type=QuoteType.direct,
            paragraph_index=0,
            char_start=0,
            char_end=1,
            topic_tags=[],
            article_id=art.id,
            article_sha256="0" * 64,
            run_id=art.run_id,
            status=status,
            verification={},
        )
    )


def test_coverage_counts_articles_and_verified_quotes_per_london_day(session: Session) -> None:
    src = Source(slug="bbc", name="BBC News", base_url="https://www.bbc.co.uk/news")
    session.add(src)
    run = _run(session)
    # 23:30 UTC on 1 Oct is 00:30 on 2 Oct in London (BST).
    late = _article(session, src, run, 1, datetime(2026, 10, 1, 23, 30, tzinfo=UTC))
    _quote(session, late, QuoteStatus.verified)
    _quote(session, late, QuoteStatus.rejected)
    _article(session, src, run, 2, datetime(2026, 10, 1, 9, 0, tzinfo=UTC))
    session.flush()

    rows = day_coverage(session, date(2026, 10, 1), date(2026, 10, 3))
    assert [(r.day.day, r.articles, r.quotes) for r in rows] == [(1, 1, 0), (2, 1, 1), (3, 0, 0)]

    md = render_coverage(rows, listed={}, stored=set())
    assert "| 2026-10-02 | 1 | 1 |" in md
    assert "- 2026-10-03: the topic pages listed nothing" in md


@pytest.mark.parametrize(
    ("urls", "stored", "expected"),
    [
        (set(), set(), "listed nothing"),
        ({"u1"}, {"u1"}, "all stored under an earlier publication date"),
        ({"u1", "u2"}, {"u1"}, "1 of 2 listed item(s) not stored: investigate"),
    ],
)
def test_empty_days_are_explained(urls: set[str], stored: set[str], expected: str) -> None:
    rows = [DayCoverage(date(2026, 11, 6), 0, 0)]
    md = render_coverage(rows, listed={date(2026, 11, 6): urls}, stored=stored)
    assert expected in md


def test_listed_items_are_counted_once_per_url() -> None:
    item = _item(datetime(2026, 11, 6, 10, tzinfo=UTC))
    assert listed_per_day([item, item]) == {date(2026, 11, 6): {ARTICLE_URL}}
