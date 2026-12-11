"""The shapes of every JSON response.

These models are the contract with the frontend: FastAPI publishes them in
its OpenAPI document, and the TypeScript types are generated from that
document, so a change here shows up as a type error in the frontend.

Times are ISO 8601 in UTC; the frontend shows them in London time.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

ReportKind = Literal["daily", "rebuilt"]
QuoteState = Literal["shown", "duplicate", "superseded", "withdrawn", "rejected"]


class Out(BaseModel):
    model_config = ConfigDict(frozen=True)


# ---------------------------------------------------------------- reports ---


class ReportFile(Out):
    name: str  # YYYY-MM-DD
    size_bytes: int


class ReportList(Out):
    daily: list[ReportFile]
    rebuilt: list[ReportFile]


class ReportOut(Out):
    name: str
    kind: ReportKind
    markdown: str  # the file as written; the frontend renders it without raw HTML
    download_url: str


# ------------------------------------------------------------------- runs ---


class RunSummary(Out):
    id: int
    type: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    duration_seconds: int | None
    steps: list[str]
    llm_calls: int
    cost_usd: float


class RunPage(Out):
    total: int
    page: int
    pages: int
    page_size: int
    spend_today_usd: float
    spend_all_time_usd: float
    items: list[RunSummary]


class LlmCallOut(Out):
    id: int
    purpose: str
    model: str
    prompt_version: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cost_usd: float
    latency_ms: int
    created_at: datetime


class RunDetail(Out):
    run: RunSummary
    params: dict[str, Any]
    stats: dict[str, Any]
    error: str | None
    calls: list[LlmCallOut]


# ----------------------------------------------------------------- quotes ---


class QuoteSummary(Out):
    id: int
    text: str
    quote_type: str  # direct | key_statement
    speaker: str | None
    speaker_role: str | None
    publication: str | None
    publication_date: datetime
    article_title: str
    article_url: str
    state: QuoteState


class QuotePage(Out):
    total: int
    page: int
    pages: int
    page_size: int
    counts: dict[str, int]  # every state in the database, whatever the filter
    csv_url: str  # the same selection as a CSV download
    items: list[QuoteSummary]


class Check(Out):
    name: str  # V1 ... V10, or reverify
    ok: bool
    detail: str


class ClaimOut(Out):
    subject: str
    topic_key: str
    claim_type: str
    value: str
    as_of: datetime


class PairCheck(Out):
    """One comparison with another quote, and the model's verdict if it was asked."""

    other_id: int
    distance: float
    verdict: bool | None
    reason: str | None


class ReverificationOut(Out):
    checked_at: datetime
    outcome: str
    quotes_checked: int
    quotes_missing: int
    detail: str | None


class QuoteDetail(QuoteSummary):
    source_id: int
    source_name: str
    extraction_date: datetime
    topic_tags: list[str]
    paragraph_index: int
    char_start: int
    char_end: int
    article_sha256: str
    run_id: int
    llm_call_id: int | None
    last_verified_at: datetime | None
    duplicate_method: str | None  # text | llm, when the quote is a duplicate
    checks: list[Check]
    claim: ClaimOut | None
    kept: QuoteSummary | None  # the quote this one repeats
    repeats: list[QuoteSummary]  # quotes that repeat this one
    newer: QuoteSummary | None  # the quote that made this one obsolete
    overtaken: list[QuoteSummary]  # quotes this one made obsolete
    duplicate_checks: list[PairCheck]
    obsolescence_checks: list[PairCheck]
    last_reverification: ReverificationOut | None


# --------------------------------------------------------------- overview ---


class DayActivityOut(Out):
    day: date
    quotes: int  # stored that day
    published: int  # from articles published that day
    cost_usd: float


class Overview(Out):
    counts: dict[str, int]
    quotes_today: int
    latest_report: str | None
    last_run: RunSummary | None
    spend_today_usd: float
    spend_all_time_usd: float
    daily_budget_usd: float
    activity: list[DayActivityOut]  # the last 30 London days, oldest first


# ------------------------------------------------------------- evaluation ---


class Group(Out):
    population: int
    sampled: int


class Metrics(Out):
    tp: float
    fp: float
    fn: float
    tn: float
    precision: float | None
    recall: float | None
    precision_ci95: tuple[float, float] | None
    recall_ci95: tuple[float, float] | None


class AgreementOut(Out):
    items: int
    observed: float | None
    kappa: float | None


class TaskOut(Out):
    items: int
    unknown_system_decision: int
    groups_match_sample: bool
    groups: dict[str, Group]
    raw: Metrics
    weighted: Metrics
    agreement: AgreementOut
    note: str


class Evaluation(Out):
    day: date
    commit: str
    gold_sha256: dict[str, str]
    tasks: dict[str, TaskOut]
