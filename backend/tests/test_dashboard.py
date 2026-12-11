"""The dashboard: reports, runs (logs) and the quotes database, all read-only."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from quotes.db.models import (
    Base,
    DuplicateCheck,
    LlmCall,
    ObsolescenceCheck,
    Quote,
    QuoteStatus,
    Run,
    RunStatus,
    RunType,
)
from quotes.web.app import app, csv_cell
from quotes.web.common import get_session
from tests.test_dedup import World

PLAIN = "We will defend every metre of our land"
SCRIPT = 'Sanctions <script>alert("x")</script> are working'
FORMULA = '=HYPERLINK("https://evil.test","click") said the minister'


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    # One shared in-memory database: FastAPI serves requests from other threads.
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    reports = tmp_path / "reports"
    (reports / "rebuilt").mkdir(parents=True)
    (reports / "2026-12-06.md").write_text("# Daily report\n", encoding="utf-8")
    (reports / "rebuilt" / "2026-10-20.md").write_text("# Rebuilt report\n", encoding="utf-8")
    monkeypatch.setattr("quotes.web.common.reports_dir", lambda: reports)
    with Session(engine) as s:
        app.dependency_overrides[get_session] = lambda: s
        yield World(s)
        app.dependency_overrides.clear()


@pytest.fixture
def client(world: World) -> TestClient:
    return TestClient(app)


def seed(world: World) -> dict[str, Quote]:
    kept = world.quote("a", "Volodymyr Zelensky", 0, text=PLAIN)
    dup = world.quote("b", "Zelensky", 1, day=1, text=PLAIN + " today")
    old = world.quote("c", "Kyiv", 90, text="At least 600,000 people are without power")
    new = world.quote("d", "Kyiv", 95, day=2, text="Tens of thousands are still without power")
    gone = world.quote("e", "Marco Rubio", 180, text=SCRIPT)
    dup.duplicate_of_id, dup.duplicate_method = kept.id, "llm"
    old.superseded_by_id = new.id
    gone.status = QuoteStatus.withdrawn
    gone.verification = {"reverify": {"ok": False, "detail": "text no longer found", "at": "x"}}
    kept.verification = {"V1": {"ok": True, "detail": "matches paragraph offsets"}}
    world.s.add_all(
        [
            DuplicateCheck(
                quote_id=dup.id, candidate_id=kept.id, distance=0.04, verdict=True, reason="same"
            ),
            ObsolescenceCheck(
                quote_id=old.id, newer_id=new.id, distance=0.06, verdict=True, reason="updated"
            ),
        ]
    )
    world.s.flush()
    return {"kept": kept, "dup": dup, "old": old, "new": new, "gone": gone}


# ---------------------------------------------------------------- reports ---


def test_reports_page_lists_daily_and_rebuilt_reports(client: TestClient) -> None:
    r = client.get("/reports")
    assert r.status_code == 200
    assert 'href="/reports/2026-12-06"' in r.text and 'href="/rebuilt/2026-10-20"' in r.text
    assert "Rebuilt report" in client.get("/rebuilt/2026-10-20").text
    assert client.get("/rebuilt/2026-10-20.md").content == b"# Rebuilt report\n"
    assert client.get("/").text.count("Daily report") >= 1  # the home page stays the daily one


@pytest.mark.parametrize("path", ["/rebuilt/..%2F2026-12-06", "/rebuilt/2026-12-06", "/rebuilt/x"])
def test_rebuilt_names_cannot_reach_other_files(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


# ------------------------------------------------------------------- runs ---


def test_runs_page_shows_each_run_with_its_llm_cost(world: World, client: TestClient) -> None:
    run = world.run
    run.status, run.stats = RunStatus.succeeded, {"collect": {"stored": 3}}
    run.finished_at = run.started_at + timedelta(seconds=75)
    failed = Run(type=RunType.backfill, status=RunStatus.failed, params={}, stats={}, error="boom")
    world.s.add(failed)
    world.s.add(
        LlmCall(
            run_id=run.id,
            purpose="select_quotes",
            model="claude-haiku-5-5",
            prompt_version="select_quotes.v2+abc",
            input_sha256="0" * 64,
            input_tokens=1000,
            output_tokens=200,
            cost_usd=0.0123,
            created_at=datetime.now(UTC),
        )
    )
    world.s.flush()

    page = client.get("/runs").text
    assert "2 runs" in page and "all time $0.0123" in page and "today $0.0123" in page
    assert "1 min 15 s" in page and '<span class="bad">failed</span>' in page

    detail = client.get(f"/runs/{run.id}").text
    assert "select_quotes.v2+abc" in detail and "&quot;stored&quot;: 3" in detail
    assert "boom" in client.get(f"/runs/{failed.id}").text
    assert client.get("/runs/999").status_code == 404


# ----------------------------------------------------------------- quotes ---


def test_quotes_page_shows_every_state_and_counts_them(world: World, client: TestClient) -> None:
    seed(world)
    page = client.get("/quotes").text
    assert "2 shown · 1 duplicate · 1 superseded · 1 withdrawn" in page
    assert "5 found" in page


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("state=shown", {"kept", "new"}),
        ("state=duplicate", {"dup"}),
        ("state=superseded", {"old"}),
        ("state=withdrawn", {"gone"}),
        ("q=WITHOUT+power", {"old", "new"}),  # case-insensitive
        ("speaker=zelensky", {"kept", "dup"}),
        ("since=2026-12-02", {"dup", "new"}),
        ("until=2026-12-01", {"kept", "old", "gone"}),
        ("since=&until=&state=&q=&speaker=", {"kept", "dup", "old", "new", "gone"}),
        ("q=100%25", set()),  # a literal percent sign, not a wildcard
        ("q=_", set()),  # a literal underscore, not "any character"
    ],
)
def test_search_filters(world: World, client: TestClient, query: str, expected: set[str]) -> None:
    quotes = seed(world)
    rows = list(csv.DictReader(io.StringIO(client.get(f"/quotes.csv?{query}").text)))
    assert {int(r["quote_id"]) for r in rows} == {quotes[name].id for name in expected}


@pytest.mark.parametrize("query", ["state=deleted", "since=yesterday", "until=2026-13-40"])
def test_bad_filters_are_refused(client: TestClient, query: str) -> None:
    assert client.get(f"/quotes?{query}").status_code == 400


def test_search_text_is_a_bound_parameter_not_sql(world: World, client: TestClient) -> None:
    seed(world)
    r = client.get("/quotes", params={"q": "'; DROP TABLE quotes; --"})
    assert r.status_code == 200 and "0 found" in r.text
    assert world.s.scalar(select(func.count()).select_from(Quote)) == 5


def test_stored_text_and_search_text_are_escaped(world: World, client: TestClient) -> None:
    quotes = seed(world)
    for path in ("/quotes", f"/quotes/{quotes['gone'].id}"):
        text = client.get(path).text
        assert "<script>" not in text and "&lt;script&gt;" in text
    echoed = client.get("/quotes", params={"q": '"><script>x</script>'}).text
    assert "<script>" not in echoed and "&quot;&gt;&lt;script&gt;" in echoed


def test_quote_page_is_the_audit_trail(world: World, client: TestClient) -> None:
    quotes = seed(world)
    kept, dup, old, new = (quotes[k] for k in ("kept", "dup", "old", "new"))

    page = client.get(f"/quotes/{kept.id}").text
    assert "<strong>shown</strong>" in page and "matches paragraph offsets" in page
    assert f'href="/quotes/{dup.id}"' in page  # the quote that repeats it
    assert f'href="/runs/{kept.run_id}"' in page and kept.article_url in page

    page = client.get(f"/quotes/{dup.id}").text
    assert "<strong>duplicate</strong>" in page and "judged by the LLM" in page
    assert f'href="/quotes/{kept.id}"' in page and "0.040" in page and "same" in page

    page = client.get(f"/quotes/{old.id}").text
    assert "<strong>superseded</strong>" in page and f'href="/quotes/{new.id}"' in page
    assert "updated" in page

    assert "text no longer found" in client.get(f"/quotes/{quotes['gone'].id}").text
    assert client.get("/quotes/999").status_code == 404


def test_csv_has_the_briefs_fields_and_exact_text(world: World, client: TestClient) -> None:
    quotes = seed(world)
    r = client.get("/quotes.csv?state=shown")
    assert r.headers["content-type"].startswith("text/csv")
    rows = {int(r["quote_id"]): r for r in csv.DictReader(io.StringIO(r.text))}
    row = rows[quotes["kept"].id]
    assert row["text"] == PLAIN and row["state"] == "shown"
    assert row["source_name"] == "Test News" and row["article_url"] == "https://site.test/a"
    assert row["publication_date"].startswith("2026-12-01")


def test_csv_cells_cannot_run_as_spreadsheet_formulas(world: World, client: TestClient) -> None:
    world.quote("f", "=cmd", 0, text=FORMULA)
    [row] = csv.DictReader(io.StringIO(client.get("/quotes.csv").text))
    assert row["text"] == "'" + FORMULA and row["speaker"] == "'=cmd"
    assert [csv_cell(v) for v in ("+1", "-1", "@x", "plain", None, 7)] == [
        "'+1",
        "'-1",
        "'@x",
        "plain",
        "",
        "7",
    ]


# ---------------------------------------------------------------- security ---


def test_every_page_is_get_only_and_carries_the_security_headers(
    world: World, client: TestClient
) -> None:
    quotes = seed(world)
    paths = [
        "/reports",
        "/runs",
        f"/runs/{world.run.id}",
        "/quotes",
        f"/quotes/{quotes['kept'].id}",
    ]
    for path in paths:
        r = client.get(path)
        assert r.status_code == 200, path
        csp = r.headers["content-security-policy"]
        assert "default-src 'none'" in csp and "form-action 'self'" in csp and "script" not in csp
        assert r.headers["x-content-type-options"] == "nosniff"
        assert "<script" not in r.text
        for method in ("post", "put", "delete", "patch"):
            assert getattr(client, method)(path).status_code == 405, (method, path)


def test_pages_are_paginated(world: World, client: TestClient) -> None:
    for n in range(55):
        world.quote(f"p{n}", "Kyiv", n, text=f"Remark number {n} about the front line")
    first = client.get("/quotes").text
    assert "55 found" in first and "Page 1 of 2" in first and 'page=2"' in first
    second = client.get("/quotes?page=2").text
    assert "Page 2 of 2" in second and second.count("/quotes/") < first.count("/quotes/")
    assert client.get("/quotes?page=0").status_code == 422
