"""Command-line entry point: `uv run quotes --help`.

Each step can run on its own, and `run-daily` runs them all in order. Every
step commits its own work, so a failure in a late step never undoes the
articles, candidates or quotes produced by earlier ones.
"""

from __future__ import annotations

from typing import Any

import typer

from quotes.claims.dedup import group_pending
from quotes.claims.embed import FastEmbedder, embed_pending
from quotes.claims.extract import extract_pending_claims
from quotes.config import Settings, get_settings
from quotes.db import session_scope
from quotes.db.models import Run, RunType
from quotes.discovery.relevance import default_scorer
from quotes.fetch.http import Fetcher
from quotes.llm.client import LlmClient
from quotes.logging import configure_logging, get_logger
from quotes.pipeline.candidates import extract_pending
from quotes.pipeline.collect import collect
from quotes.pipeline.promote import promote_pending
from quotes.pipeline.refresh import refresh_publications
from quotes.pipeline.report import build_report
from quotes.pipeline.runs import RunHandle, tracked_run
from quotes.select.quotes import select_pending
from quotes.sources.bbc import BBCAdapter

app = typer.Typer(help="Media quote intelligence pipeline.", no_args_is_help=True)
log = get_logger(__name__)


@app.callback()
def _setup(pretty: bool = typer.Option(False, help="Human-readable logs instead of JSON.")) -> None:
    configure_logging(get_settings().log_level, json=not pretty)


# ------------------------------------------------------------------ steps ---


def _llm(settings: Settings) -> LlmClient:
    key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None
    return LlmClient(key, daily_budget_usd=settings.daily_llm_budget_usd)


def step_collect(run: RunHandle, settings: Settings, limit: int) -> dict[str, Any]:
    with (
        Fetcher(
            user_agent=settings.user_agent,
            snapshots_dir=settings.snapshots_dir,
            timeout_s=settings.http_timeout_s,
            per_host_delay_s=settings.per_host_delay_s,
        ) as fetcher,
        session_scope() as session,
    ):
        stats = collect(
            session,
            adapter=BBCAdapter(),
            fetcher=fetcher,
            scorer=default_scorer(),
            run=session.get_one(Run, run.id),
            limit=limit,
        ).as_dict()
    run.stats["collect"] = stats
    return stats


def step_candidates(run: RunHandle) -> dict[str, Any]:
    with session_scope() as session:
        stats = extract_pending(session).as_dict()
    run.stats["candidates"] = stats
    return stats


def step_select(run: RunHandle, settings: Settings, limit: int) -> dict[str, Any]:
    with session_scope() as session:
        stats = select_pending(
            session, _llm(settings), model=settings.llm_select_model, run_id=run.id, limit=limit
        ).as_dict()
    run.stats["select"] = stats
    return stats


def step_promote(run: RunHandle, settings: Settings) -> dict[str, Any]:
    with session_scope() as session:
        stats = promote_pending(session, snapshots_dir=settings.snapshots_dir, run_id=run.id)
    run.stats["promote"] = stats.as_dict()
    return stats.as_dict()


def step_claims(run: RunHandle, settings: Settings) -> dict[str, Any]:
    # Two commits: claims paid for are kept even if embedding fails afterwards.
    with session_scope() as session:
        extracted = extract_pending_claims(
            session, _llm(settings), model=settings.llm_select_model, run_id=run.id
        ).as_dict()
    embedder = FastEmbedder(settings.embedding_model, cache_dir=settings.models_dir)
    with session_scope() as session:
        embedded = embed_pending(session, embedder).as_dict()
        grouped = group_pending(session, model=embedder.name).as_dict()
    stats = {**extracted, **embedded, **grouped}
    run.stats["claims"] = stats
    return stats


def step_report(run: RunHandle, settings: Settings) -> dict[str, Any]:
    with session_scope() as session:
        report = build_report(session, reports_dir=settings.reports_dir, run_id=run.id)
        stats = {"report_id": report.id, "file": report.md_path, "quotes": len(report.quote_ids)}
    run.stats["report"] = stats
    return stats


# --------------------------------------------------------------- commands ---


@app.command("collect")
def collect_cmd(limit: int = typer.Option(10, help="Maximum new articles to fetch.")) -> None:
    """Discover, filter, fetch and store today's relevant BBC articles."""
    with tracked_run(RunType.daily, {"step": "collect", "limit": limit}) as run:
        typer.echo(f"run {run.id}: {step_collect(run, get_settings(), limit)}")


@app.command("extract-candidates")
def extract_candidates_cmd() -> None:
    """Find quote and key-statement candidates in stored articles (no LLM)."""
    with tracked_run(RunType.daily, {"step": "candidates"}) as run:
        typer.echo(f"run {run.id}: {step_candidates(run)}")


@app.command("select")
def select_cmd(limit: int = typer.Option(10, help="Maximum articles to send to the LLM.")) -> None:
    """Ask the LLM to judge pending quote candidates (by ID only)."""
    with tracked_run(RunType.daily, {"step": "select", "limit": limit}) as run:
        typer.echo(f"run {run.id}: {step_select(run, get_settings(), limit)}")


@app.command("promote")
def promote_cmd() -> None:
    """Verify selected candidates (V1-V10) and store them as quotes."""
    with tracked_run(RunType.daily, {"step": "promote"}) as run:
        typer.echo(f"run {run.id}: {step_promote(run, get_settings())}")


@app.command("claims")
def claims_cmd() -> None:
    """Claim per new verified quote (LLM), then embed, cluster and dedup (local, no LLM)."""
    with tracked_run(RunType.daily, {"step": "claims"}) as run:
        typer.echo(f"run {run.id}: {step_claims(run, get_settings())}")


@app.command("report")
def report_cmd() -> None:
    """Write today's 14-day Markdown report from verified quotes."""
    with tracked_run(RunType.daily, {"step": "report"}) as run:
        typer.echo(f"run {run.id}: {step_report(run, get_settings())}")


@app.command("refresh-metadata")
def refresh_metadata_cmd() -> None:
    """Re-derive publication names from stored snapshots (no network, idempotent)."""
    settings = get_settings()
    with tracked_run(RunType.maintenance, {"task": "refresh_publications"}) as run:
        with session_scope() as session:
            stats = refresh_publications(
                session, adapter=BBCAdapter(), snapshots_dir=settings.snapshots_dir
            ).as_dict()
        run.stats["refresh"] = stats
    typer.echo(stats)


@app.command("run-daily")
def run_daily_cmd(
    limit: int = typer.Option(30, help="Maximum new articles to fetch."),
    select_limit: int = typer.Option(50, help="Maximum articles to send to the LLM."),
) -> None:
    """Full daily pipeline: collect -> candidates -> select -> verify -> claims -> report."""
    settings = get_settings()
    params = {"step": "all", "limit": limit, "select_limit": select_limit}
    with tracked_run(RunType.daily, params) as run:
        step_collect(run, settings, limit)
        step_candidates(run)
        step_select(run, settings, select_limit)
        step_promote(run, settings)
        step_claims(run, settings)
        step_report(run, settings)
    for name, stats in run.stats.items():
        typer.echo(f"{name:>10}: {stats}")
    typer.echo(f"run {run.id} succeeded")


@app.command("serve")
def serve_cmd(
    host: str = typer.Option("127.0.0.1", help="Bind address (local only by default)."),
    port: int = typer.Option(8000),
) -> None:
    """Serve the minimal report dashboard."""
    import uvicorn  # imported here so the pipeline does not depend on the web stack

    uvicorn.run("quotes.web.app:app", host=host, port=port, log_level="warning")


if __name__ == "__main__":
    app()
