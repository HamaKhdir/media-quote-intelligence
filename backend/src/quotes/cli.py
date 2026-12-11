"""Command-line entry point: `uv run quotes --help`.

Each step can run on its own, and `run-daily` runs them all in order. Every
step commits its own work, so a failure in a late step never undoes the
articles, candidates or quotes produced by earlier ones.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any

import typer
from sqlalchemy import select

from quotes.claims.dedup import group_pending, reset_grouping
from quotes.claims.embed import FastEmbedder, embed_pending
from quotes.claims.extract import extract_pending_claims
from quotes.claims.judge import judge_pending
from quotes.config import Settings, get_settings
from quotes.db import session_scope
from quotes.db.models import Run, RunType, SectionSummary
from quotes.discovery.relevance import default_scorer
from quotes.evaluation import sample as sampling
from quotes.evaluation.agreement import agreement
from quotes.evaluation.gold import FILES, GOLD_DIR, GoldError, load, lock
from quotes.evaluation.label import QUESTIONS, label_task
from quotes.evaluation.measure import measure, write_results
from quotes.evaluation.second import resolve_task, second_label_task
from quotes.fetch.http import Fetcher
from quotes.llm.client import LlmClient
from quotes.logging import configure_logging, get_logger
from quotes.obsolescence.find import find_candidates
from quotes.obsolescence.judge import judge_pending as judge_obsolete
from quotes.pipeline.backfill import (
    day_coverage,
    listed_per_day,
    london_window,
    render_coverage,
    stored_urls,
)
from quotes.pipeline.candidates import extract_pending
from quotes.pipeline.collect import collect, select_relevant
from quotes.pipeline.promote import promote_pending
from quotes.pipeline.refresh import refresh_publications
from quotes.pipeline.report import build_report, window
from quotes.pipeline.reverify import reverify_window
from quotes.pipeline.runs import RunHandle, tracked_run
from quotes.report.render import LONDON
from quotes.select.quotes import select_pending
from quotes.sources.bbc import BBCAdapter

DATE_FORMATS = ["%Y-%m-%d"]
app = typer.Typer(help="Media quote intelligence pipeline.", no_args_is_help=True)
log = get_logger(__name__)


@app.callback()
def _setup(pretty: bool = typer.Option(False, help="Human-readable logs instead of JSON.")) -> None:
    configure_logging(get_settings().log_level, json=not pretty)


# ------------------------------------------------------------------ steps ---


def _llm(settings: Settings, budget_usd: float | None = None) -> LlmClient:
    key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None
    return LlmClient(key, daily_budget_usd=budget_usd or settings.daily_llm_budget_usd)


def _fetcher(settings: Settings) -> Fetcher:
    return Fetcher(
        user_agent=settings.user_agent,
        snapshots_dir=settings.snapshots_dir,
        timeout_s=settings.http_timeout_s,
        per_host_delay_s=settings.per_host_delay_s,
    )


def step_collect(run: RunHandle, settings: Settings, limit: int) -> dict[str, Any]:
    with _fetcher(settings) as fetcher, session_scope() as session:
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


def step_collect_period(
    run: RunHandle, settings: Settings, since: date, until: date, limit: int | None
) -> dict[date, set[str]]:
    """Backfill discovery and collection; returns items listed per day (for coverage)."""
    window = london_window(since, until)
    adapter = BBCAdapter()
    with _fetcher(settings) as fetcher, session_scope() as session:
        discovered = adapter.discover_since(fetcher, window[0])
        stats = collect(
            session,
            adapter=adapter,
            fetcher=fetcher,
            scorer=default_scorer(),
            run=session.get_one(Run, run.id),
            limit=limit,
            discovered=discovered,
            window=window,
        ).as_dict()
    run.stats["collect"] = stats
    return listed_per_day(discovered)


def step_candidates(run: RunHandle) -> dict[str, Any]:
    with session_scope() as session:
        stats = extract_pending(session).as_dict()
    run.stats["candidates"] = stats
    return stats


def step_select(
    run: RunHandle, settings: Settings, limit: int | None, budget_usd: float | None = None
) -> dict[str, Any]:
    with session_scope() as session:
        stats = select_pending(
            session,
            _llm(settings, budget_usd),
            model=settings.llm_select_model,
            run_id=run.id,
            limit=limit,
        ).as_dict()
    run.stats["select"] = stats
    return stats


def step_promote(run: RunHandle, settings: Settings) -> dict[str, Any]:
    with session_scope() as session:
        stats = promote_pending(session, snapshots_dir=settings.snapshots_dir, run_id=run.id)
    run.stats["promote"] = stats.as_dict()
    return stats.as_dict()


def step_claims(
    run: RunHandle, settings: Settings, budget_usd: float | None = None
) -> dict[str, Any]:
    # Two commits: claims paid for are kept even if embedding fails afterwards.
    with session_scope() as session:
        extracted = extract_pending_claims(
            session, _llm(settings, budget_usd), model=settings.llm_select_model, run_id=run.id
        ).as_dict()
    embedder = FastEmbedder(settings.embedding_model, cache_dir=settings.models_dir)
    with session_scope() as session:
        embedded = embed_pending(session, embedder).as_dict()
        grouped = group_pending(session, model=embedder.name).as_dict()
    with session_scope() as session:
        judged = judge_pending(
            session, _llm(settings, budget_usd), model=settings.llm_select_model, run_id=run.id
        ).as_dict()
    stats = {**extracted, **embedded, **grouped, "judge": judged}
    run.stats["claims"] = stats
    return stats


def step_obsolescence(
    run: RunHandle,
    settings: Settings,
    *,
    all_history: bool = False,
    budget_usd: float | None = None,
) -> dict[str, Any]:
    """Pair shown quotes with newer, close ones (code), then judge the pairs (LLM)."""
    embedder_name = FastEmbedder(settings.embedding_model, cache_dir=settings.models_dir).name
    since = None if all_history else window(datetime.now(UTC).astimezone(LONDON).date())[2]
    with session_scope() as session:
        found = find_candidates(session, model=embedder_name, since=since).as_dict()
    with session_scope() as session:
        judged = judge_obsolete(
            session, _llm(settings, budget_usd), model=settings.llm_select_model, run_id=run.id
        ).as_dict()
    stats = {**found, "judge": judged}
    run.stats["obsolescence"] = stats
    return stats


def step_reverify(run: RunHandle, settings: Settings) -> dict[str, Any]:
    """Download the window's articles again and withdraw quotes that are gone."""
    _, _, start, end = window(datetime.now(UTC).astimezone(LONDON).date())
    with _fetcher(settings) as fetcher, session_scope() as session:
        stats = reverify_window(
            session, fetcher=fetcher, start=start, end=end, run_id=run.id
        ).as_dict()
    run.stats["reverify"] = stats
    return stats


def step_report(
    run: RunHandle,
    settings: Settings,
    *,
    budget_usd: float | None = None,
    as_of: date | None = None,
    summaries: bool = True,
) -> dict[str, Any]:
    with session_scope() as session:
        report = build_report(
            session,
            reports_dir=settings.reports_dir,
            run_id=run.id,
            llm=_llm(settings, budget_usd) if summaries else None,
            model=settings.llm_select_model,
            as_of=as_of,
        )
        by_status: dict[str, int] = {}
        for status in session.scalars(
            select(SectionSummary.status).where(SectionSummary.report_id == report.id)
        ):
            by_status[status] = by_status.get(status, 0) + 1
        stats = {
            "report_id": report.id,
            "file": report.md_path,
            "quotes": len(report.quote_ids),
            "summaries": by_status,
        }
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


@app.command("obsolescence")
def obsolescence_cmd(
    all_history: Annotated[
        bool, typer.Option(help="Judge every stored quote, not only the report window.")
    ] = False,
    budget_usd: Annotated[float | None, typer.Option(help="LLM budget for today.")] = None,
) -> None:
    """Find quotes that newer quotes have overtaken (code pairs, LLM judges)."""
    with tracked_run(RunType.daily, {"step": "obsolescence", "all_history": all_history}) as run:
        stats = step_obsolescence(
            run, get_settings(), all_history=all_history, budget_usd=budget_usd
        )
        typer.echo(f"run {run.id}: {stats}")


@app.command("reverify")
def reverify_cmd() -> None:
    """Check that every quote of the 14-day window is still in its article."""
    with tracked_run(RunType.daily, {"step": "reverify"}) as run:
        typer.echo(f"run {run.id}: {step_reverify(run, get_settings())}")


@app.command("report")
def report_cmd(
    as_of: Annotated[
        datetime | None,
        typer.Option(
            "--as-of", formats=DATE_FORMATS, help="Rebuild the report of this past day instead."
        ),
    ] = None,
    summaries: Annotated[
        bool, typer.Option(help="Write the LLM section summaries (--no-summaries costs nothing).")
    ] = True,
) -> None:
    """Write today's 14-day Markdown report, or rebuild the report of a past day."""
    day = as_of.date() if as_of else None
    if day is not None and day >= datetime.now(UTC).astimezone(LONDON).date():
        raise typer.BadParameter("--as-of must be a past day; omit it for today's report")
    run_type = RunType.maintenance if day else RunType.daily
    params = {"step": "report", "as_of": str(day) if day else None, "summaries": summaries}
    with tracked_run(run_type, params) as run:
        stats = step_report(run, get_settings(), as_of=day, summaries=summaries)
        typer.echo(f"run {run.id}: {stats}")


@app.command("backfill")
def backfill_cmd(
    since: Annotated[
        datetime, typer.Option(formats=DATE_FORMATS, help="First day, e.g. 2026-10-01.")
    ],
    until: Annotated[
        datetime | None,
        typer.Option(formats=DATE_FORMATS, help="Last day (default: today, London)."),
    ] = None,
    limit: Annotated[int | None, typer.Option(help="Maximum new articles to fetch.")] = None,
    budget_usd: Annotated[
        float | None,
        typer.Option(help="LLM budget for today, if a backfill needs more than the default."),
    ] = None,
) -> None:
    """Collect a past period (London days, inclusive), then write a coverage report."""
    settings = get_settings()
    first = since.date()
    last = until.date() if until else datetime.now(UTC).astimezone(LONDON).date()
    if last < first:
        raise typer.BadParameter("--until is before --since")
    params = {"since": str(first), "until": str(last), "limit": limit, "budget_usd": budget_usd}
    with tracked_run(RunType.backfill, params) as run:
        listed = step_collect_period(run, settings, first, last, limit)
        step_candidates(run)
        step_select(run, settings, None, budget_usd)
        step_promote(run, settings)
        step_claims(run, settings, budget_usd)
        with session_scope() as session:
            rows = day_coverage(session, first, last)
            stored = stored_urls(session)
        folder = settings.reports_dir / "backfill"
        folder.mkdir(exist_ok=True)
        path = folder / f"{first:%Y-%m-%d}_to_{last:%Y-%m-%d}.md"
        path.write_text(render_coverage(rows, listed=listed, stored=stored), encoding="utf-8")
        run.stats["coverage"] = {
            "file": str(path.relative_to(settings.reports_dir)),
            "days": len(rows),
            "days_without_articles": sum(r.articles == 0 for r in rows),
        }
    for name, stats in run.stats.items():
        typer.echo(f"{name:>10}: {stats}")
    typer.echo(f"run {run.id} succeeded")


@app.command("regroup")
def regroup_cmd(
    reason: Annotated[str, typer.Option(help="Why the grouping rules changed (recorded).")],
    budget_usd: Annotated[float | None, typer.Option(help="LLM budget for today.")] = None,
) -> None:
    """Maintenance: clear clusters and duplicates, then group and judge again.

    Only for when the grouping rules change: it reverses earlier duplicate
    decisions on purpose, so it is recorded as a maintenance run with a reason.
    """
    settings = get_settings()
    params = {"task": "regroup", "reason": reason}
    with tracked_run(RunType.maintenance, params) as run:
        with session_scope() as session:
            run.stats["reset"] = reset_grouping(session)
        run.stats["claims"] = step_claims(run, settings, budget_usd)
    for name, stats in run.stats.items():
        typer.echo(f"{name:>10}: {stats}")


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
    """Daily pipeline, from collecting new articles to writing the report."""
    settings = get_settings()
    params = {"step": "all", "limit": limit, "select_limit": select_limit}
    with tracked_run(RunType.daily, params) as run:
        step_collect(run, settings, limit)
        step_candidates(run)
        step_select(run, settings, select_limit)
        step_promote(run, settings)
        step_claims(run, settings)
        step_reverify(run, settings)
        step_obsolescence(run, settings)
        step_report(run, settings)
    for name, stats in run.stats.items():
        typer.echo(f"{name:>10}: {stats}")
    typer.echo(f"run {run.id} succeeded")


eval_app = typer.Typer(help="Measure the pipeline against a hand-labelled gold set.")
app.add_typer(eval_app, name="eval")

GoldDirOption = Annotated[Path, typer.Option(help="Folder of the gold files.")]


@eval_app.command("sample")
def eval_sample_cmd(
    seed: Annotated[int, typer.Option(help="Seed of every random choice.")] = sampling.SEED,
    gold_dir: GoldDirOption = GOLD_DIR,
) -> None:
    """Draw the items to label. Existing gold files are never overwritten."""
    settings = get_settings()
    adapter = BBCAdapter()
    made: dict[str, sampling.Sample[Any]] = {}
    with session_scope() as session:
        if not (gold_dir / "passages.jsonl").exists():
            made["passages.jsonl"] = sampling.sample_passages(session, sampling.generator(seed))
        if not (gold_dir / "obsolescence.jsonl").exists():
            made["obsolescence.jsonl"] = sampling.sample_obsolescence(
                session, sampling.generator(seed)
            )
        if not (gold_dir / "duplicates.jsonl").exists():
            made["duplicates.jsonl"] = sampling.sample_duplicates(session, sampling.generator(seed))
    if not (gold_dir / "articles.jsonl").exists():
        # The only sample that needs the network: refused articles are not stored.
        with _fetcher(settings) as fetcher:
            listed = adapter.discover_daily(fetcher)
        scored = select_relevant(listed, adapter, default_scorer())
        made["articles.jsonl"] = sampling.sample_articles(scored, sampling.generator(seed))
    for name, drawn in made.items():
        sampling.write_sample(gold_dir, name, drawn, seed=seed)
        typer.echo(f"{name}: {len(drawn.items)} items from {drawn.groups}")
    if not made:
        typer.echo("every gold file already exists; nothing drawn")


@eval_app.command("label")
def eval_label_cmd(
    task: Annotated[str, typer.Argument(help=f"One of: {', '.join(QUESTIONS)}.")],
    gold_dir: GoldDirOption = GOLD_DIR,
) -> None:
    """Answer the questions of one task by hand; stop any time with q."""
    try:
        with session_scope() as session:
            done = label_task(session, gold_dir, task, ask=input, show=typer.echo)
    except GoldError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(
        f"\n{done.answered} answered, {done.skipped} skipped, {done.added} added"
        + (" (stopped; run the command again to continue)" if done.stopped else "")
    )


@eval_app.command("second")
def eval_second_cmd(
    task: Annotated[str, typer.Argument(help=f"One of: {', '.join(QUESTIONS)}, or all.")],
    gold_dir: GoldDirOption = GOLD_DIR,
) -> None:
    """Ask the second labeller (a different model) the questions the person answered."""
    settings = get_settings()
    model = settings.eval_second_model
    if model == settings.llm_select_model:
        raise typer.BadParameter(f"the second labeller must not be the model under test ({model})")
    tasks = list(QUESTIONS) if task == "all" else [task]
    llm = _llm(settings)
    try:
        for name in tasks:
            with session_scope() as session:
                stats = second_label_task(session, gold_dir, name, llm, model=model)
            typer.echo(
                f"{name}: {stats.labelled} of {stats.items} labelled by {model},"
                f" {stats.missing} missing, {stats.llm_calls} calls"
                f" ({stats.replayed} replayed), ${stats.cost_usd:.4f}"
                + (f", stopped: {stats.failed}" if stats.failed else "")
            )
            if stats.failed:
                break
    except GoldError as exc:
        raise typer.BadParameter(str(exc)) from exc


@eval_app.command("agreement")
def eval_agreement_cmd(gold_dir: GoldDirOption = GOLD_DIR) -> None:
    """Agreement between the two labellers (Cohen's kappa), before disputes are settled."""
    typer.echo(
        f"{'task':<14}{'items':>6}{'agree':>8}{'kappa':>8}{'disputes':>10}"
        f"{'only human yes':>16}{'only model yes':>16}"
    )
    for name, kind in FILES.items():
        path = gold_dir / name
        if not path.exists():
            continue
        result = agreement(load(path, kind))
        kappa = "-" if result.kappa is None else f"{result.kappa:.2f}"
        typer.echo(
            f"{path.stem:<14}{result.items:>6}{result.observed:>8.0%}{kappa:>8}"
            f"{result.disputed:>10}{result.human_only_yes:>16}{result.model_only_yes:>16}"
        )


@eval_app.command("resolve")
def eval_resolve_cmd(
    task: Annotated[str, typer.Argument(help=f"One of: {', '.join(QUESTIONS)}.")],
    gold_dir: GoldDirOption = GOLD_DIR,
) -> None:
    """Settle each disagreement by hand, seeing the second labeller's reason."""
    try:
        with session_scope() as session:
            done = resolve_task(session, gold_dir, task, ask=input, show=typer.echo)
    except GoldError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(
        f"\n{done.settled} settled ({done.kept_own} kept your first answer),"
        f" {done.skipped} skipped"
        + (" (stopped; run the command again to continue)" if done.stopped else "")
    )


@eval_app.command("lock")
def eval_lock_cmd(gold_dir: GoldDirOption = GOLD_DIR) -> None:
    """Record the hash of every complete gold file; measurements refuse a changed file."""
    try:
        hashes = lock(gold_dir)
    except GoldError as exc:
        raise typer.BadParameter(str(exc)) from exc
    for name, digest in hashes.items():
        typer.echo(f"{name}  sha256 {digest[:16]}...")


@eval_app.command("measure")
def eval_measure_cmd(gold_dir: GoldDirOption = GOLD_DIR) -> None:
    """Compare the system's recorded decisions with the locked gold set; no model is called."""
    try:
        with session_scope() as session:
            measured = measure(session, gold_dir, default_scorer())
        md, js = write_results(measured, day=datetime.now(UTC).date(), gold_dir=gold_dir)
    except GoldError as exc:
        raise typer.BadParameter(str(exc)) from exc
    for name, m in measured.items():
        r = m.result
        p, rc = r.weighted.precision, r.weighted.recall
        typer.echo(
            f"{name:<14} items {r.items:>4}  precision "
            + ("-" if p is None else f"{p:.0%}")
            + "  recall "
            + ("-" if rc is None else f"{rc:.0%}")
            + ("" if m.groups_match else "  (groups differ from the sample)")
        )
    typer.echo(f"written: {md.name}, {js.name}")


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
