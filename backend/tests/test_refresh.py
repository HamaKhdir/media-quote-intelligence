"""Re-deriving metadata from stored raw HTML snapshots (no network)."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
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
from quotes.pipeline.refresh import refresh_publications
from quotes.sources.bbc import BBCAdapter

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)


def _snapshot_html(section: str | None) -> bytes:
    html = (FIXTURES / "bbc_article.html").read_text(encoding="utf-8")
    html = html.replace('"articleSection": "Europe",', "")
    if section is not None:
        meta = f'<meta property="article:section" content="{section}"/>'
        html = html.replace("</head>", meta + "</head>")
    return html.encode()


@pytest.fixture
def db(tmp_path: Path) -> Iterator[tuple[Session, Path]]:
    snapshots = tmp_path / "snapshots"
    (snapshots / "www.bbc.co.uk").mkdir(parents=True)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        src = Source(slug="bbc", name="BBC News", base_url="https://www.bbc.co.uk/news")
        run = Run(type=RunType.daily, status=RunStatus.succeeded, params={}, stats={})
        s.add_all([src, run])
        s.flush()
        for n, section in enumerate(["Europe", "BBC Verify", None, "World"]):
            raw = _snapshot_html(section)
            sha = hashlib.sha256(raw).hexdigest()
            path = f"www.bbc.co.uk/{sha}.html"
            if n < 3:  # the fourth article's snapshot is missing on disk
                (snapshots / path).write_bytes(raw)
            url = f"https://www.bbc.co.uk/news/articles/c{n}test"
            art = Article(
                source_id=src.id,
                canonical_url=url,
                fetched_url=url,
                title=f"Article {n}",
                publication="BBC News",
                published_at=NOW,
                discovered_via="rss",
                relevance_score=5,
                matched_rules=[],
                http_status=200,
                content_sha256=sha,
                raw_html_path=path,
                text="",
                run_id=run.id,
                paragraphs=["p"],
            )
            s.add(art)
            s.flush()
            s.add(
                Quote(
                    text=f"quote number {n} with enough words in it",
                    source_id=src.id,
                    source_name="BBC News",
                    publication="BBC News",
                    publication_date=NOW,
                    article_title=art.title,
                    article_url=url,
                    extraction_date=NOW,
                    quote_type=QuoteType.direct,
                    paragraph_index=0,
                    char_start=0,
                    char_end=1,
                    topic_tags=[],
                    article_id=art.id,
                    article_sha256=sha,
                    run_id=run.id,
                    status=QuoteStatus.verified,
                    verification={},
                )
            )
        s.flush()
        yield s, snapshots


def _publications(session: Session, model: type[Article] | type[Quote]) -> list[str | None]:
    return list(session.scalars(select(model.publication).order_by(model.id)))


def test_publication_is_rederived_from_snapshots(db: tuple[Session, Path]) -> None:
    session, snapshots = db
    stats = refresh_publications(session, adapter=BBCAdapter(), snapshots_dir=snapshots)

    expected = ["BBC News - Europe", "BBC Verify", "BBC News", "BBC News"]
    assert _publications(session, Article) == expected
    assert _publications(session, Quote) == expected  # quotes follow their article
    assert stats.as_dict() == {
        "checked": 4,
        "articles_updated": 2,
        "quotes_updated": 2,
        "missing_snapshot": 1,
    }


def test_refresh_is_idempotent(db: tuple[Session, Path]) -> None:
    session, snapshots = db
    refresh_publications(session, adapter=BBCAdapter(), snapshots_dir=snapshots)
    again = refresh_publications(session, adapter=BBCAdapter(), snapshots_dir=snapshots)
    assert again.articles_updated == 0 and again.quotes_updated == 0
