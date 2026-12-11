"""Verification (V1, V2, V5, V10), report rendering and the minimal dashboard."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from quotes.db.models import (
    Article,
    Base,
    Quote,
    QuoteCandidate,
    Report,
    Run,
    RunStatus,
    RunType,
    Source,
)
from quotes.pipeline.candidates import extract_pending
from quotes.pipeline.promote import promote_pending, seen_quotes
from quotes.pipeline.report import build_report, window
from quotes.report.render import (
    QuoteView,
    escape_md,
    missing_quotes,
    render_report,
    section_for,
    unescape_md,
)
from quotes.verify.checks import (
    dedup_key,
    v1_exact_substring,
    v2_single_paragraph,
    v5_metadata,
    v9_not_duplicate,
    v10_speaker_known,
)

PARAS = [
    '"We will defend every metre of our land," said Defence Minister Anna Kovalenko.',
    '"The talks are over for now and will not resume this year," Ivan Petrov told reporters.',
]
SNAPSHOT_HTML = (
    "<html><body><script>var x = 1;</script><article>"
    "<p>&quot;We will defend every metre of our land,&quot; said Defence Minister "
    "<b>Anna Kovalenko</b>.</p>"
    "<p>“The talks are over for now and will\n   not resume this year,” Ivan Petrov "
    "told reporters.</p></article></body></html>"
)
NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)


# ------------------------------------------------------------------- V1-V10 ---


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    path = tmp_path / "snap.html"
    path.write_text(SNAPSHOT_HTML, encoding="utf-8")
    return path


def test_v1_passes_against_paragraph_and_raw_snapshot(snapshot: Path) -> None:
    text = "We will defend every metre of our land,"
    assert v1_exact_substring(text, PARAS, 0, 1, 1 + len(text), snapshot).ok


def test_v1_tolerates_curly_quotes_and_line_breaks_in_the_html(snapshot: Path) -> None:
    text = "The talks are over for now and will not resume this year,"
    assert v1_exact_substring(text, PARAS, 1, 1, 1 + len(text), snapshot).ok


def test_v1_rejects_altered_text(snapshot: Path) -> None:
    text = "We will defend every inch of our land,"
    result = v1_exact_substring(text, PARAS, 0, 1, 1 + len(text), snapshot)
    assert not result.ok and "differs" in result.detail


def test_v1_rejects_text_missing_from_snapshot(tmp_path: Path) -> None:
    other = tmp_path / "other.html"
    other.write_text("<p>Something else entirely.</p>")
    text = "We will defend every metre of our land,"
    result = v1_exact_substring(text, PARAS, 0, 1, 1 + len(text), other)
    assert not result.ok and "snapshot" in result.detail


def test_v1_requires_a_snapshot() -> None:
    text = "We will defend every metre of our land,"
    assert not v1_exact_substring(text, PARAS, 0, 1, 1 + len(text), None).ok


def test_v2_rejects_offsets_outside_the_paragraph() -> None:
    assert not v2_single_paragraph("x", PARAS, 0, 10, 10_000).ok
    assert not v2_single_paragraph("x", PARAS, 5, 0, 1).ok
    assert v2_single_paragraph("We", PARAS, 0, 1, 3).ok


def _fields(**override: object) -> dict[str, object]:
    base: dict[str, object] = {
        "text": "We will defend every metre of our land,",
        "source_id": 1,
        "source_name": "BBC News",
        "publication_date": NOW - timedelta(days=1),
        "article_title": "Kyiv vows to hold the line",
        "article_url": "https://www.bbc.co.uk/news/articles/c1",
        "extraction_date": NOW,
    }
    base.update(override)
    return base


@pytest.mark.parametrize(
    ("override", "problem"),
    [
        ({"article_title": "  "}, "article_title empty"),
        ({"source_id": None}, "source_id missing"),
        ({"publication_date": datetime(2026, 12, 5)}, "timezone-aware"),
        ({"article_url": "http://www.bbc.co.uk/a"}, "https"),
        ({"article_url": "https://www.bbc.co.uk/a)<script>"}, "https"),
        ({"publication_date": NOW + timedelta(days=1)}, "after extraction_date"),
    ],
)
def test_v5_rejects_incomplete_or_malformed_metadata(
    override: dict[str, object], problem: str
) -> None:
    result = v5_metadata(_fields(**override))
    assert not result.ok and problem in result.detail


def test_v5_accepts_complete_metadata() -> None:
    assert v5_metadata(_fields()).ok


def test_v10_requires_a_speaker() -> None:
    assert not v10_speaker_known(None).ok
    assert not v10_speaker_known("  ").ok
    assert v10_speaker_known("Anna Kovalenko").ok


# ---------------------------------------------------------------- rendering ---


@pytest.mark.parametrize(
    "text",
    [
        "plain text",
        "[Russians] never had *any* culture_of_their_own",
        "a \\ backslash, a `tick`, <b>tags</b> and # hash | pipe",
    ],
)
def test_markdown_escaping_round_trips_exactly(text: str) -> None:
    assert unescape_md(escape_md(text)) == text


def test_section_priority_is_deterministic() -> None:
    assert section_for(("war_intensity", "peace_initiatives")) == "Peace Initiatives & Diplomacy"
    assert section_for(("war_intensity",)) == "War Intensity & Battlefield"
    assert section_for(()) == "War Intensity & Battlefield"


def _view(qid: int, text: str, tags: tuple[str, ...], day: int = 4) -> QuoteView:
    return QuoteView(
        quote_id=qid,
        text=text,
        speaker="Anna Kovalenko",
        speaker_role="Defence Minister",
        source_name="BBC News",
        publication="BBC News - Europe",
        published_at=datetime(2026, 12, day, 12, tzinfo=UTC),
        article_title="Kyiv vows [to] hold the line",
        article_url="https://www.bbc.co.uk/news/articles/c1",
        topic_tags=tags,
    )


def test_report_is_deterministic_and_verbatim() -> None:
    quotes = [
        _view(1, "We will *never* accept [this] deal", ("peace_initiatives",)),
        _view(2, "Our air defence is stretched thin tonight", ("war_intensity",), day=5),
    ]
    kwargs = {
        "period_start": date(2026, 11, 23),
        "period_end": date(2026, 12, 6),
        "generated_at": NOW,
    }
    first = render_report(quotes, **kwargs)  # type: ignore[arg-type]
    assert first == render_report(list(reversed(quotes)), **kwargs)  # type: ignore[arg-type]
    assert "23 Nov 2026 to 06 Dec 2026" in first.splitlines()[0]
    assert missing_quotes(first, quotes) == []
    assert first.index("## Peace Initiatives") < first.index("## War Intensity")


def test_self_check_catches_a_tampered_quote() -> None:
    quotes = [_view(1, "We will never accept this deal", ("peace_initiatives",))]
    md = render_report(
        quotes, period_start=date(2026, 11, 23), period_end=date(2026, 12, 6), generated_at=NOW
    )
    assert missing_quotes(md.replace("never", "not"), quotes) == [1]


def test_statements_are_never_shown_as_direct_quotes() -> None:
    text = "Kremlin spokesman Dmitry Peskov said Moscow was ready for talks."
    view = replace(_view(3, text, ("peace_initiatives",)), is_statement=True)
    md = render_report(
        [view], period_start=date(2026, 11, 23), period_end=date(2026, 12, 6), generated_at=NOW
    )
    assert f"*Reported:* {text}" in md and f'"{text}"' not in md
    assert "0 verified quotes and 1 key statements from 1 articles" in md
    assert missing_quotes(md, [view]) == []
    assert missing_quotes(md.replace("ready", "eager"), [view]) == [3]


def test_window_is_fourteen_london_days_inclusive() -> None:
    start_day, end_day, start, end = window(date(2026, 12, 6))
    assert (start_day, end_day) == (date(2026, 11, 23), date(2026, 12, 6))
    assert (end - start).days == 14


# ------------------------------------------------------- promote and report ---


@pytest.fixture
def db(tmp_path: Path) -> Iterator[tuple[Session, Path]]:
    snapshots = tmp_path / "snapshots"
    (snapshots / "site.test").mkdir(parents=True)
    raw = SNAPSHOT_HTML.encode()
    sha = hashlib.sha256(raw).hexdigest()
    (snapshots / "site.test" / f"{sha}.html").write_bytes(raw)

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        src = Source(slug="t", name="Test News", base_url="https://site.test")
        run = Run(type=RunType.daily, status=RunStatus.running, params={}, stats={})
        s.add_all([src, run])
        s.flush()
        s.add(
            Article(
                source_id=src.id,
                canonical_url="https://site.test/a",
                fetched_url="https://site.test/a",
                title="Kyiv vows to hold the line",
                publication="Test News - Europe",
                published_at=NOW - timedelta(days=2),
                discovered_via="rss",
                relevance_score=5,
                matched_rules=[],
                http_status=200,
                content_sha256=sha,
                raw_html_path=f"site.test/{sha}.html",
                text="",
                run_id=run.id,
                paragraphs=PARAS,
            )
        )
        s.flush()
        extract_pending(s)
        c1, c2 = s.scalars(select(QuoteCandidate).order_by(QuoteCandidate.paragraph_index)).all()
        c1.selected, c2.selected = True, True
        c1.selection = {
            "speaker": "Anna Kovalenko",
            "speaker_role": "Defence Minister",
            "topic_tags": ["war_intensity"],
        }
        c2.selection = {"speaker": None, "topic_tags": ["peace_initiatives"]}  # fails V4, V10
        s.flush()
        yield s, snapshots


def test_promote_stores_verified_and_records_rejected(db: tuple[Session, Path]) -> None:
    session, snapshots = db
    run_id = session.scalars(select(Run.id)).one()
    stats = promote_pending(session, snapshots_dir=snapshots, run_id=run_id)
    assert stats.verified == 1 and stats.rejected == {"V4": 1, "V10": 1}

    quote = session.scalars(select(Quote)).one()
    assert quote.text == "We will defend every metre of our land,"
    assert quote.speaker == "Anna Kovalenko"
    assert quote.article_url == "https://site.test/a"
    assert all(v["ok"] for v in quote.verification.values())

    rejected = session.scalars(
        select(QuoteCandidate).where(QuoteCandidate.paragraph_index == 1)
    ).one()
    assert rejected.selection is not None
    assert rejected.selection["verification"]["V10"]["ok"] is False

    again = promote_pending(session, snapshots_dir=snapshots, run_id=run_id)
    assert again.considered == 0  # idempotent: neither re-promoted nor re-checked


def test_build_report_writes_file_with_hash(db: tuple[Session, Path], tmp_path: Path) -> None:
    session, snapshots = db
    run_id = session.scalars(select(Run.id)).one()
    promote_pending(session, snapshots_dir=snapshots, run_id=run_id)
    report = build_report(session, reports_dir=tmp_path / "reports", run_id=run_id, now=NOW)
    path = tmp_path / "reports" / report.md_path
    assert report.md_path == "2026-12-06.md"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == report.sha256
    assert len(report.quote_ids) == 1
    assert '"We will defend every metre of our land,"' in path.read_text()
    assert session.scalars(select(Report)).one().id == report.id


# --------------------------------------------------------------- dashboard ---


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "2026-12-05.md").write_text("# Older\n", encoding="utf-8")
    (reports / "2026-12-06.md").write_text(
        '# Latest report\n\n- "quote" <script>alert(1)</script> [link](https://www.bbc.co.uk/x)\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("quotes.web.common.reports_dir", lambda: reports)
    from quotes.web.app import app

    return TestClient(app)


def test_home_shows_latest_report_sanitised(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "Latest report" in r.text
    assert "<script>" not in r.text  # stripped by the sanitiser
    assert 'href="https://www.bbc.co.uk/x"' in r.text
    assert "default-src 'none'" in r.headers["content-security-policy"]


def test_raw_markdown_is_downloadable_byte_for_byte(client: TestClient, tmp_path: Path) -> None:
    r = client.get("/reports/2026-12-05.md")
    assert r.status_code == 200
    assert r.content == (tmp_path / "reports" / "2026-12-05.md").read_bytes()


@pytest.mark.parametrize("name", ["..%2F..%2Fetc%2Fpasswd", "2026-13-99x", "latest"])
def test_report_names_cannot_escape_the_reports_directory(client: TestClient, name: str) -> None:
    assert client.get(f"/reports/{name}").status_code == 404


def test_seen_quotes_feeds_v9_with_stored_quotes(db: tuple[Session, Path]) -> None:
    session, snapshots = db
    run_id = session.scalars(select(Run.id)).one()
    promote_pending(session, snapshots_dir=snapshots, run_id=run_id)
    quote = session.scalars(select(Quote)).one()
    seen = seen_quotes(session)
    assert seen == {dedup_key(quote.text): quote.id}
    # The same words with different case and spacing are caught as a duplicate.
    assert not v9_not_duplicate("  we will DEFEND every metre of our land ", seen).ok
