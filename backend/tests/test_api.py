"""The JSON API behind the React dashboard: the same data and rules as the HTML pages."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from quotes.db.models import LlmCall, Reverification, RunStatus
from quotes.web.queries import daily_activity
from tests import test_dashboard as dashboard
from tests.test_dashboard import SCRIPT
from tests.test_dedup import World

# The dashboard tests' fixtures: an in-memory database and two report files.
world = dashboard.world
client = dashboard.client
seed = dashboard.seed


def call(world: World, cost: float, at: datetime) -> LlmCall:
    found = LlmCall(
        run_id=world.run.id,
        purpose="select_quotes",
        model="claude-haiku-5-5",
        prompt_version="select_quotes.v2+abc",
        input_sha256="0" * 64,
        input_tokens=1000,
        output_tokens=200,
        cost_usd=cost,
        latency_ms=900,
        created_at=at,
    )
    world.s.add(found)
    world.s.flush()
    return found


# ---------------------------------------------------------------- reports ---


def test_reports_are_listed_and_served_as_markdown(client: TestClient) -> None:
    listed = client.get("/api/reports").json()
    assert listed["daily"] == [{"name": "2026-12-06", "size_bytes": 15}]
    assert [r["name"] for r in listed["rebuilt"]] == ["2026-10-20"]

    report = client.get("/api/reports/rebuilt/2026-10-20").json()
    assert report["markdown"] == "# Rebuilt report\n"
    assert report["download_url"] == "/rebuilt/2026-10-20.md"
    assert client.get(report["download_url"]).content == b"# Rebuilt report\n"
    assert client.get("/api/reports/daily/2026-12-06").json()["kind"] == "daily"


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/api/reports/daily/..%2F..%2Fsecrets", 404),
        ("/api/reports/daily/2026-10-20", 404),  # only a rebuilt report has that name
        ("/api/reports/daily/x", 404),
        ("/api/reports/other/2026-12-06", 422),  # the kind is daily or rebuilt
    ],
)
def test_report_names_cannot_reach_other_files(client: TestClient, path: str, status: int) -> None:
    assert client.get(path).status_code == status


# ------------------------------------------------------------------- runs ---


def test_runs_carry_their_duration_steps_and_llm_cost(world: World, client: TestClient) -> None:
    run = world.run
    run.status, run.stats = RunStatus.succeeded, {"collect": {"stored": 3}, "report": {}}
    run.finished_at = run.started_at + timedelta(seconds=75)
    call(world, 0.0123, datetime.now(UTC))

    page = client.get("/api/runs").json()
    assert (page["total"], page["pages"], page["page_size"]) == (1, 1, 50)
    assert page["spend_all_time_usd"] == pytest.approx(0.0123)
    [summary] = page["items"]
    assert summary["status"] == "succeeded" and summary["duration_seconds"] == 75
    assert summary["steps"] == ["collect", "report"]
    assert (summary["llm_calls"], summary["cost_usd"]) == (1, pytest.approx(0.0123))

    detail = client.get(f"/api/runs/{run.id}").json()
    assert detail["stats"]["collect"] == {"stored": 3} and detail["error"] is None
    [llm] = detail["calls"]
    assert llm["prompt_version"] == "select_quotes.v2+abc" and llm["latency_ms"] == 900
    assert client.get("/api/runs/999").status_code == 404


# ----------------------------------------------------------------- quotes ---


def test_quote_search_counts_states_and_links_the_same_csv(
    world: World, client: TestClient
) -> None:
    quotes = seed(world)
    page = client.get("/api/quotes").json()
    assert page["total"] == 5
    assert page["counts"] == {"shown": 2, "duplicate": 1, "superseded": 1, "withdrawn": 1}
    states = {item["id"]: item["state"] for item in page["items"]}
    assert states[quotes["dup"].id] == "duplicate" and states[quotes["gone"].id] == "withdrawn"

    page = client.get("/api/quotes", params={"speaker": "zelensky", "state": "shown"}).json()
    assert [item["id"] for item in page["items"]] == [quotes["kept"].id]
    assert page["csv_url"] == "/quotes.csv?speaker=zelensky&state=shown"


@pytest.mark.parametrize("query", ["state=deleted", "since=yesterday", "until=2026-13-40"])
def test_bad_filters_are_refused(client: TestClient, query: str) -> None:
    assert client.get(f"/api/quotes?{query}").status_code == 400


def test_text_is_returned_exactly_as_stored_in_json(world: World, client: TestClient) -> None:
    quotes = seed(world)
    r = client.get(f"/api/quotes/{quotes['gone'].id}")
    assert r.headers["content-type"] == "application/json"
    assert r.json()["text"] == SCRIPT  # verbatim: escaping is the frontend's job


def test_quote_detail_is_the_full_audit_trail(world: World, client: TestClient) -> None:
    quotes = seed(world)
    kept, dup, old, new, gone = (quotes[k] for k in ("kept", "dup", "old", "new", "gone"))
    world.s.add(
        Reverification(
            article_id=gone.article_id,
            run_id=world.run.id,
            checked_at=datetime(2026, 12, 8, 9, tzinfo=UTC),
            outcome="changed",
            quotes_checked=1,
            quotes_missing=1,
        )
    )
    world.s.flush()

    page = client.get(f"/api/quotes/{kept.id}").json()
    assert page["state"] == "shown" and page["run_id"] == kept.run_id
    assert page["checks"] == [{"name": "V1", "ok": True, "detail": "matches paragraph offsets"}]
    assert [q["id"] for q in page["repeats"]] == [dup.id]

    page = client.get(f"/api/quotes/{dup.id}").json()
    assert page["kept"]["id"] == kept.id and page["duplicate_method"] == "llm"
    assert page["duplicate_checks"] == [
        {"other_id": kept.id, "distance": 0.04, "verdict": True, "reason": "same"}
    ]

    page = client.get(f"/api/quotes/{old.id}").json()
    assert page["newer"]["id"] == new.id
    assert page["obsolescence_checks"][0]["reason"] == "updated"
    assert [q["id"] for q in client.get(f"/api/quotes/{new.id}").json()["overtaken"]] == [old.id]

    page = client.get(f"/api/quotes/{gone.id}").json()
    assert page["checks"][0]["name"] == "reverify" and page["checks"][0]["ok"] is False
    assert page["last_reverification"]["outcome"] == "changed"
    assert client.get("/api/quotes/999").status_code == 404


def test_quotes_are_paginated(world: World, client: TestClient) -> None:
    for n in range(55):
        world.quote(f"p{n}", "Kyiv", n, text=f"Remark number {n} about the front line")
    first = client.get("/api/quotes").json()
    assert (first["total"], first["pages"], len(first["items"])) == (55, 2, 50)
    assert len(client.get("/api/quotes?page=2").json()["items"]) == 5
    assert client.get("/api/quotes?page=0").status_code == 422


# --------------------------------------------------------------- overview ---


def test_overview_sums_up_the_database(world: World, client: TestClient) -> None:
    seed(world)
    call(world, 0.25, datetime.now(UTC))
    page = client.get("/api/overview").json()
    assert page["counts"]["shown"] == 2 and page["latest_report"] == "2026-12-06"
    assert page["last_run"]["id"] == world.run.id
    assert page["spend_today_usd"] == pytest.approx(0.25) and page["daily_budget_usd"] > 0
    assert len(page["activity"]) == 30
    assert sum(d["quotes"] for d in page["activity"]) == 5
    assert page["quotes_today"] == page["activity"][-1]["quotes"]


def test_activity_is_bucketed_by_london_day(world: World) -> None:
    # 23:30 UTC on 1 July is 00:30 on 2 July in London (summer time).
    late = world.quote("a", "Kyiv", 0)
    late.extraction_date = datetime(2026, 7, 1, 23, 30, tzinfo=UTC)
    early = world.quote("b", "Kyiv", 90)
    early.extraction_date = datetime(2026, 7, 1, 12, tzinfo=UTC)
    stale = world.quote("c", "Kyiv", 180)
    stale.extraction_date = datetime(2026, 6, 1, 12, tzinfo=UTC)  # outside the window
    call(world, 0.5, datetime(2026, 7, 2, 8, tzinfo=UTC))
    world.s.flush()

    late.publication_date = datetime(2026, 7, 2, 23, 30, tzinfo=UTC)  # 3 July in London
    world.s.flush()

    days = daily_activity(world.s, days=3, today=date(2026, 7, 3))
    assert [(d.day.day, d.quotes, d.published, d.cost_usd) for d in days] == [
        (1, 1, 0, 0.0),
        (2, 1, 0, 0.5),
        (3, 0, 1, 0.0),
    ]


# ------------------------------------------------------------- evaluation ---

RESULT = {
    "commit": "abc",
    "gold_sha256": {"articles.jsonl": "0" * 64},
    "tasks": {
        "articles": {
            "items": 40,
            "unknown_system_decision": 0,
            "groups_match_sample": True,
            "groups": {"relevant": {"population": 29, "sampled": 20}},
            "raw": {
                "tp": 16.0,
                "fp": 4.0,
                "fn": 0.0,
                "tn": 20.0,
                "precision": 0.8,
                "recall": 1.0,
                "precision_ci95": [0.58, 0.92],
                "recall_ci95": [0.81, 1.0],
            },
            "weighted": {
                "tp": 23.2,
                "fp": 5.8,
                "fn": 0.0,
                "tn": 378.0,
                "precision": 0.8,
                "recall": None,
                "precision_ci95": [0.58, 0.92],
                "recall_ci95": None,
            },
            "agreement": {"items": 40, "observed": 0.9, "kappa": 0.79},
            "note": "A note.",
        }
    },
}


def test_evaluation_serves_the_newest_results_file(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setattr("quotes.web.common.results_dir", lambda: results)
    assert client.get("/api/evaluation").status_code == 404

    (results / "2026-12-01.json").write_text(json.dumps({**RESULT, "commit": "old"}))
    (results / "2026-12-11.json").write_text(json.dumps(RESULT))
    (results / "notes.json").write_text("{}")  # not a dated result: ignored
    page = client.get("/api/evaluation").json()
    assert (page["day"], page["commit"]) == ("2026-12-11", "abc")
    articles = page["tasks"]["articles"]
    assert articles["raw"]["precision_ci95"] == [0.58, 0.92]
    assert articles["weighted"]["recall"] is None and articles["agreement"]["kappa"] == 0.79


def test_the_committed_results_file_matches_the_schema(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real eval/results file must stay readable by the API."""
    from quotes.config import REPO_ROOT

    monkeypatch.setattr("quotes.web.common.results_dir", lambda: REPO_ROOT / "eval" / "results")
    page = client.get("/api/evaluation").json()
    assert set(page["tasks"]) == {"articles", "passages", "obsolescence", "duplicates"}


# ---------------------------------------------------------------- security ---


def test_every_api_route_is_get_only_with_security_headers(
    world: World, client: TestClient
) -> None:
    quotes = seed(world)
    paths = [
        "/api/overview",
        "/api/reports",
        "/api/reports/daily/2026-12-06",
        "/api/runs",
        f"/api/runs/{world.run.id}",
        "/api/quotes",
        f"/api/quotes/{quotes['kept'].id}",
    ]
    for path in paths:
        r = client.get(path)
        assert r.status_code == 200, path
        assert "default-src 'none'" in r.headers["content-security-policy"]
        assert r.headers["x-content-type-options"] == "nosniff"
        for method in ("post", "put", "delete", "patch"):
            assert getattr(client, method)(path).status_code == 405, (method, path)


def test_the_openapi_document_describes_every_api_route(client: TestClient) -> None:
    """The frontend's TypeScript types are generated from this document."""
    spec = client.get("/openapi.json").json()
    api = {path for path in spec["paths"] if path.startswith("/api/")}
    assert api == {
        "/api/overview",
        "/api/reports",
        "/api/reports/{kind}/{name}",
        "/api/runs",
        "/api/runs/{run_id}",
        "/api/quotes",
        "/api/quotes/{quote_id}",
        "/api/evaluation",
    }
    schemas = spec["components"]["schemas"]
    assert {"Overview", "QuotePage", "QuoteDetail", "RunDetail", "Evaluation"} <= set(schemas)


# ------------------------------------------------------------- React app ---


@pytest.fixture
def built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>")
    (dist / "assets" / "index-abc.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("not for the web")
    monkeypatch.setattr("quotes.web.app.frontend_dir", lambda: dist)
    return dist


def test_the_app_is_served_for_any_page_address(client: TestClient, built: Path) -> None:
    for path in ("/app/", "/app/quotes/7", "/app/reports/daily/2026-12-06"):
        r = client.get(path)
        assert r.status_code == 200 and "id=root" in r.text, path
        assert r.headers["cache-control"] == "no-cache"
    asset = client.get("/app/assets/index-abc.js")
    assert asset.text == "console.log(1)" and "immutable" in asset.headers["cache-control"]
    assert client.get("/app", follow_redirects=False).headers["location"] == "/app/"


@pytest.mark.parametrize(
    "path", ["/app/../secret.txt", "/app/%2e%2e/secret.txt", "/app/assets/missing.js", "/app/x.png"]
)
def test_the_app_never_serves_other_files(client: TestClient, built: Path, path: str) -> None:
    r = client.get(path)
    assert "not for the web" not in r.text
    assert r.status_code == 404 or "id=root" in r.text


def test_the_app_gets_a_strict_policy_without_inline_code(client: TestClient, built: Path) -> None:
    csp = client.get("/app/quotes").headers["content-security-policy"]
    assert "script-src 'self'" in csp and "style-src 'self'" in csp
    assert "unsafe" not in csp and "frame-ancestors 'none'" in csp
    # The server-rendered pages keep their own policy, with no scripts at all.
    assert "script" not in client.get("/reports").headers["content-security-policy"]


def test_an_unbuilt_app_says_how_to_build_it(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("quotes.web.app.frontend_dir", lambda: tmp_path / "missing")
    r = client.get("/app/")
    assert r.status_code == 404 and "npm run build" in r.text


def test_the_frontend_types_match_the_api() -> None:
    """frontend/openapi.json is regenerated with `npm run gen:api` after an API change."""
    from quotes.config import REPO_ROOT
    from quotes.web.openapi import document

    committed = (REPO_ROOT / "frontend" / "openapi.json").read_text(encoding="utf-8")
    assert committed == document(), "run `npm run gen:api` in frontend/"
