"""The dashboard server outside the API: home, report downloads and the quote CSV."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from quotes.db.models import Base, DuplicateCheck, ObsolescenceCheck, Quote, QuoteStatus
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


# ------------------------------------------------------------------ pages ---


def test_home_opens_the_react_dashboard(client: TestClient) -> None:
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/app/"


@pytest.mark.parametrize(
    "path", ["/reports", "/reports/2026-12-06", "/rebuilt/2026-10-20", "/runs", "/quotes"]
)
def test_the_old_server_rendered_pages_are_gone(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


# -------------------------------------------------------------- downloads ---


def test_reports_download_as_their_raw_files(client: TestClient) -> None:
    r = client.get("/reports/2026-12-06.md")
    assert r.content == b"# Daily report\n"
    assert r.headers["content-disposition"] == 'attachment; filename="2026-12-06.md"'
    assert client.get("/rebuilt/2026-10-20.md").content == b"# Rebuilt report\n"


@pytest.mark.parametrize(
    "path",
    [
        "/rebuilt/..%2F2026-12-06.md",
        "/rebuilt/2026-12-06.md",  # a daily report is not a rebuilt one
        "/reports/2026-10-20.md",
        "/reports/latest.md",
        "/reports/..%2F..%2Fetc%2Fpasswd.md",
    ],
)
def test_report_names_cannot_reach_other_files(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


# -------------------------------------------------------------- quote CSV ---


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
    assert client.get(f"/quotes.csv?{query}").status_code == 400


def test_search_text_is_a_bound_parameter_not_sql(world: World, client: TestClient) -> None:
    seed(world)
    r = client.get("/quotes.csv", params={"q": "'; DROP TABLE quotes; --"})
    assert r.status_code == 200 and len(list(csv.DictReader(io.StringIO(r.text)))) == 0
    assert world.s.scalar(select(func.count()).select_from(Quote)) == 5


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


def test_downloads_are_get_only_and_may_load_nothing(client: TestClient) -> None:
    for path in ("/quotes.csv", "/reports/2026-12-06.md", "/rebuilt/2026-10-20.md", "/health"):
        r = client.get(path)
        assert r.status_code == 200, path
        csp = r.headers["content-security-policy"]
        assert "default-src 'none'" in csp and "script" not in csp and "style" not in csp
        assert r.headers["x-content-type-options"] == "nosniff"
        for method in ("post", "put", "delete", "patch"):
            assert getattr(client, method)(path).status_code == 405, (method, path)
