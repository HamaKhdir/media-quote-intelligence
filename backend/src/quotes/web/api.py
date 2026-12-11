"""The dashboard's JSON API, read by the React frontend.

Routes (all GET, all read-only)
- /api/overview               counts, today's spend, last run, 30 days of activity
- /api/reports                every daily and rebuilt report file
- /api/reports/{kind}/{name}  one report's Markdown (kind: daily | rebuilt)
- /api/runs, /api/runs/{id}   pipeline runs, their statistics and LLM calls
- /api/quotes                 search, 50 per page, with the CSV link for the selection
- /api/quotes/{id}            one quote with its full audit trail
- /api/evaluation             the latest result of `quotes eval measure`

The same rules as the HTML pages apply, because both use quotes.web.common:
the session is never committed, report names must be dates, and search
values are length-limited bound parameters. Responses are data, never HTML;
the frontend escapes everything it shows.
"""

from __future__ import annotations

import json
from typing import cast

from fastapi import APIRouter, HTTPException

from quotes.config import get_settings
from quotes.db.models import Quote, Run
from quotes.pipeline.report import REBUILT_DIR
from quotes.web import queries
from quotes.web.common import (
    Db,
    PageNumber,
    Text,
    newest_result,
    pages,
    quote_filter,
    report_names,
    report_path,
    report_size,
)
from quotes.web.queries import PAGE_SIZE
from quotes.web.schemas import (
    Check,
    ClaimOut,
    DayActivityOut,
    Evaluation,
    LlmCallOut,
    Overview,
    PairCheck,
    QuoteDetail,
    QuotePage,
    QuoteState,
    QuoteSummary,
    ReportFile,
    ReportKind,
    ReportList,
    ReportOut,
    ReverificationOut,
    RunDetail,
    RunPage,
    RunSummary,
)
from quotes.web.views import url

router = APIRouter(prefix="/api", tags=["api"])

ACTIVITY_DAYS = 30
_FOLDERS: dict[ReportKind, str] = {"daily": "", "rebuilt": REBUILT_DIR}
_DOWNLOAD: dict[ReportKind, str] = {"daily": "/reports", "rebuilt": "/rebuilt"}


# --------------------------------------------------------------- overview ---


@router.get("/overview")
def overview(db: Db) -> Overview:
    midnight = queries.london_midnight()
    names = report_names()
    last = queries.list_runs(db, limit=1, offset=0)
    activity = queries.daily_activity(db, days=ACTIVITY_DAYS)
    return Overview(
        counts=queries.state_counts(db),
        quotes_today=activity[-1].quotes,
        latest_report=names[0] if names else None,
        last_run=_run_summary(*last[0]) if last else None,
        spend_today_usd=queries.spend(db, since=midnight),
        spend_all_time_usd=queries.spend(db),
        daily_budget_usd=get_settings().daily_llm_budget_usd,
        activity=[
            DayActivityOut(day=a.day, quotes=a.quotes, published=a.published, cost_usd=a.cost_usd)
            for a in activity
        ],
    )


# ---------------------------------------------------------------- reports ---


@router.get("/reports")
def reports() -> ReportList:
    def files(kind: ReportKind) -> list[ReportFile]:
        folder = _FOLDERS[kind]
        return [
            ReportFile(name=name, size_bytes=report_size(name, folder))
            for name in report_names(folder)
        ]

    return ReportList(daily=files("daily"), rebuilt=files("rebuilt"))


@router.get("/reports/{kind}/{name}")
def report(kind: ReportKind, name: str) -> ReportOut:
    text = report_path(name, _FOLDERS[kind]).read_text(encoding="utf-8")
    return ReportOut(
        name=name, kind=kind, markdown=text, download_url=f"{_DOWNLOAD[kind]}/{name}.md"
    )


# ------------------------------------------------------------------- runs ---


def _run_summary(run: Run, calls: int, cost: float) -> RunSummary:
    took = (
        int((run.finished_at - run.started_at).total_seconds())
        if run.finished_at is not None
        else None
    )
    steps = list(run.stats) or ([str(run.params["step"])] if run.params.get("step") else [])
    return RunSummary(
        id=run.id,
        type=run.type.value,
        status=run.status.value,
        started_at=run.started_at,
        finished_at=run.finished_at,
        duration_seconds=took,
        steps=steps,
        llm_calls=calls,
        cost_usd=cost,
    )


@router.get("/runs")
def runs(db: Db, page: PageNumber = 1) -> RunPage:
    total = queries.count_runs(db)
    found = queries.list_runs(db, limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE)
    return RunPage(
        total=total,
        page=page,
        pages=pages(total),
        page_size=PAGE_SIZE,
        spend_today_usd=queries.spend(db, since=queries.london_midnight()),
        spend_all_time_usd=queries.spend(db),
        items=[_run_summary(*row) for row in found],
    )


@router.get("/runs/{run_id}")
def run_detail(run_id: int, db: Db) -> RunDetail:
    run = db.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404)
    calls = queries.run_calls(db, run_id)
    return RunDetail(
        run=_run_summary(run, len(calls), sum(c.cost_usd for c in calls)),
        params=run.params,
        stats=run.stats,
        error=run.error,
        calls=[
            LlmCallOut(
                id=c.id,
                purpose=c.purpose,
                model=c.model,
                prompt_version=c.prompt_version,
                input_tokens=c.input_tokens,
                output_tokens=c.output_tokens,
                cache_read_tokens=c.cache_read_tokens,
                cost_usd=c.cost_usd,
                latency_ms=c.latency_ms,
                created_at=c.created_at,
            )
            for c in calls
        ],
    )


# ----------------------------------------------------------------- quotes ---


def _summary(quote: Quote) -> QuoteSummary:
    return QuoteSummary(
        id=quote.id,
        text=quote.text,
        quote_type=quote.quote_type.value,
        speaker=quote.speaker,
        speaker_role=quote.speaker_role,
        publication=quote.publication,
        publication_date=quote.publication_date,
        article_title=quote.article_title,
        article_url=quote.article_url,
        state=cast(QuoteState, queries.quote_state(quote)),
    )


@router.get("/quotes")
def quotes(
    db: Db,
    q: Text = "",
    speaker: Text = "",
    state: Text = "",
    since: Text = "",
    until: Text = "",
    page: PageNumber = 1,
) -> QuotePage:
    flt = quote_filter(q, speaker, state, since, until)
    total = queries.count_quotes(db, flt)
    found = queries.find_quotes(db, flt, limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE)
    params = {"q": q, "speaker": speaker, "state": state, "since": since, "until": until}
    return QuotePage(
        total=total,
        page=page,
        pages=pages(total),
        page_size=PAGE_SIZE,
        counts=queries.state_counts(db),
        csv_url=url("/quotes.csv", **params),
        items=[_summary(quote) for quote in found],
    )


def _checks(verification: dict[str, object]) -> list[Check]:
    return [
        Check(name=name, ok=bool(c.get("ok")), detail=str(c.get("detail", "")))
        for name, c in sorted(verification.items())
        if isinstance(c, dict)
    ]


@router.get("/quotes/{quote_id}")
def quote_detail(quote_id: int, db: Db) -> QuoteDetail:
    detail = queries.quote_detail(db, quote_id)
    if detail is None:
        raise HTTPException(status_code=404)
    quote, claim, last = detail.quote, detail.claim, detail.last_reverification
    return QuoteDetail(
        **_summary(quote).model_dump(),
        source_id=quote.source_id,
        source_name=quote.source_name,
        extraction_date=quote.extraction_date,
        topic_tags=list(quote.topic_tags),
        paragraph_index=quote.paragraph_index,
        char_start=quote.char_start,
        char_end=quote.char_end,
        article_sha256=quote.article_sha256,
        run_id=quote.run_id,
        llm_call_id=quote.llm_call_id,
        last_verified_at=quote.last_verified_at,
        duplicate_method=quote.duplicate_method,
        checks=_checks(quote.verification or {}),
        claim=ClaimOut(
            subject=claim.subject,
            topic_key=claim.topic_key,
            claim_type=claim.claim_type.value,
            value=claim.value,
            as_of=claim.as_of,
        )
        if claim
        else None,
        kept=_summary(detail.kept) if detail.kept else None,
        repeats=[_summary(o) for o in detail.repeats],
        newer=_summary(detail.newer) if detail.newer else None,
        overtaken=[_summary(o) for o in detail.overtaken],
        duplicate_checks=[
            PairCheck(
                other_id=c.candidate_id, distance=c.distance, verdict=c.verdict, reason=c.reason
            )
            for c in detail.duplicate_checks
        ],
        obsolescence_checks=[
            PairCheck(other_id=c.newer_id, distance=c.distance, verdict=c.verdict, reason=c.reason)
            for c in detail.obsolescence_checks
        ],
        last_reverification=ReverificationOut(
            checked_at=last.checked_at,
            outcome=last.outcome,
            quotes_checked=last.quotes_checked,
            quotes_missing=last.quotes_missing,
            detail=last.detail,
        )
        if last
        else None,
    )


# ------------------------------------------------------------- evaluation ---


@router.get("/evaluation")
def evaluation() -> Evaluation:
    """The newest results file written by `quotes eval measure`."""
    newest = newest_result()
    if newest is None:
        raise HTTPException(status_code=404, detail="no evaluation results yet")
    data = json.loads(newest.read_text(encoding="utf-8"))
    return Evaluation.model_validate({"day": newest.stem, **data})
