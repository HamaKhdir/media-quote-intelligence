"""Database schema.

Design notes
- Every quote can be traced back to: the article version it came from
  (content hash + raw snapshot path), the candidate span found by code,
  the LLM call that selected it, and the run that produced it.
- The fields required by the brief (quote ID, text, source ID/name,
  publication date, article name, link, extraction date) are NOT NULL,
  so "empty metadata" is impossible at the database level, not just in code.
- Timestamps are stored in UTC (timezone-aware); presentation converts to
  Europe/London.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# JSONB on Postgres, plain JSON elsewhere (keeps unit tests DB-agnostic).
JsonType = JSON().with_variant(JSONB(), "postgresql")
# pgvector on Postgres, a JSON list elsewhere. No fixed dimension: the vector
# size depends on the embedding model, which is stored next to each vector.
VectorType = Vector().with_variant(JSON(none_as_null=True), "sqlite")


class UtcDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetimes on every database.

    Writing a naive datetime is an error (it would be ambiguous). Values read
    back are always aware and in UTC, including on SQLite, which does not
    store time zones.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: object) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError(f"naive datetime refused: {value!r}")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: object) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    pass


def _ts(nullable: bool = False) -> Mapped[datetime]:
    return mapped_column(UtcDateTime(), nullable=nullable)


# ------------------------------------------------------------------ enums ---


class RunType(enum.StrEnum):
    daily = "daily"
    backfill = "backfill"
    new_source = "new_source"
    maintenance = "maintenance"  # e.g. re-deriving metadata from stored snapshots


class RunStatus(enum.StrEnum):
    running = "running"
    succeeded = "succeeded"
    failed = "failed"


class QuoteType(enum.StrEnum):
    direct = "direct"  # found by code between quotation marks
    key_statement = "key_statement"  # a numbered sentence selected by the LLM


class ClaimType(enum.StrEnum):
    status = "status"  # the state of something: "talks have stalled"
    figure = "figure"  # a number: "400 drones were shot down"
    forecast = "forecast"  # an expectation: "talks will start next week"
    event = "event"  # something that happened: "the dam was destroyed"
    position = "position"  # a stance: "Ukraine will not cede territory"


class QuoteStatus(enum.StrEnum):
    verified = "verified"
    rejected = "rejected"
    withdrawn = "withdrawn"  # removed from the article after publication


# ----------------------------------------------------------------- tables ---


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(50), unique=True)  # e.g. "bbc"
    name: Mapped[str] = mapped_column(String(200))  # e.g. "BBC News"
    base_url: Mapped[str] = mapped_column(String(500))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    added_at: Mapped[datetime] = mapped_column(UtcDateTime(), server_default=func.now())


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[RunType] = mapped_column(Enum(RunType, name="run_type"))
    status: Mapped[RunStatus] = mapped_column(Enum(RunStatus, name="run_status"))
    params: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    stats: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(UtcDateTime(), server_default=func.now())
    finished_at: Mapped[datetime | None] = _ts(nullable=True)


class Article(Base):
    __tablename__ = "articles"
    __table_args__ = (
        UniqueConstraint("canonical_url", "content_sha256", name="uq_article_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    canonical_url: Mapped[str] = mapped_column(String(1000), index=True)
    fetched_url: Mapped[str] = mapped_column(String(1000))
    title: Mapped[str] = mapped_column(Text)
    publication: Mapped[str | None] = mapped_column(String(200))  # e.g. "BBC News - Europe"
    authors: Mapped[list[str]] = mapped_column(JsonType, default=list)
    published_at: Mapped[datetime] = _ts()  # from JSON-LD, never from sitemaps
    modified_at: Mapped[datetime | None] = _ts(nullable=True)
    discovered_via: Mapped[str] = mapped_column(String(50))  # rss | news_sitemap | topic
    relevance_score: Mapped[float] = mapped_column(Float)
    matched_rules: Mapped[list[str]] = mapped_column(JsonType, default=list)
    http_status: Mapped[int] = mapped_column(Integer)
    content_sha256: Mapped[str] = mapped_column(String(64))
    raw_html_path: Mapped[str] = mapped_column(String(500))  # relative to settings.snapshots_dir
    text: Mapped[str] = mapped_column(Text)
    paragraphs: Mapped[list[str]] = mapped_column(JsonType)
    fetched_at: Mapped[datetime] = mapped_column(UtcDateTime(), server_default=func.now())
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    # Extractor versions that have scanned this article for candidates, e.g.
    # "q1+s1". A newer extractor rescans and adds only the spans it is first to find.
    candidates_version: Mapped[str | None] = mapped_column(String(40))

    source: Mapped[Source] = relationship()


class QuoteCandidate(Base):
    """A span found deterministically by code, before any LLM involvement."""

    __tablename__ = "quote_candidates"
    __table_args__ = (
        UniqueConstraint("article_id", "paragraph_index", "char_start", name="uq_candidate_span"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id"), index=True)
    paragraph_index: Mapped[int] = mapped_column(Integer)
    char_start: Mapped[int] = mapped_column(Integer)
    char_end: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(20))  # full | partial | open | statement
    word_count: Mapped[int] = mapped_column(Integer)
    speaker_guess: Mapped[str | None] = mapped_column(String(300))
    attribution_verb: Mapped[str | None] = mapped_column(String(50))
    speaker_method: Mapped[str | None] = mapped_column(String(30))
    extractor_version: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), server_default=func.now())
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    # The LLM's judgement for this candidate (flags, verified speaker, tags, reason).
    selection: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    selection_llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"))


class LlmCall(Base):
    """Every LLM request is recorded: purpose, model, prompt version, tokens, cost."""

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    purpose: Mapped[str] = mapped_column(String(50))  # select_quotes | classify | ...
    model: Mapped[str] = mapped_column(String(100))
    prompt_version: Mapped[str] = mapped_column(String(50))
    input_sha256: Mapped[str] = mapped_column(String(64), index=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    response: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), server_default=func.now())


class Quote(Base):
    __tablename__ = "quotes"
    # A candidate is promoted to a quote at most once (idempotent re-runs).
    __table_args__ = (UniqueConstraint("candidate_id", name="uq_quote_candidate"),)

    # --- fields required by the brief ---
    # BIGINT on Postgres; INTEGER on SQLite, the only type it auto-increments.
    id: Mapped[int] = mapped_column(  # Quote ID
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True
    )
    text: Mapped[str] = mapped_column(Text)  # Quote text, verbatim
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))  # Source ID
    source_name: Mapped[str] = mapped_column(String(200))  # Source name
    publication_date: Mapped[datetime] = _ts()  # Publication date
    article_title: Mapped[str] = mapped_column(Text)  # Article name
    article_url: Mapped[str] = mapped_column(String(1000))  # Article weblink
    extraction_date: Mapped[datetime] = mapped_column(  # Extraction date
        UtcDateTime(), server_default=func.now()
    )
    # --- additional metadata ---
    publication: Mapped[str | None] = mapped_column(String(200))
    quote_type: Mapped[QuoteType] = mapped_column(Enum(QuoteType, name="quote_type"))
    speaker: Mapped[str | None] = mapped_column(String(300))
    speaker_role: Mapped[str | None] = mapped_column(String(300))
    paragraph_index: Mapped[int] = mapped_column(Integer)
    char_start: Mapped[int] = mapped_column(Integer)
    char_end: Mapped[int] = mapped_column(Integer)
    topic_tags: Mapped[list[str]] = mapped_column(JsonType, default=list)
    # --- audit trail ---
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id"), index=True)
    candidate_id: Mapped[int | None] = mapped_column(ForeignKey("quote_candidates.id"))
    article_sha256: Mapped[str] = mapped_column(String(64))
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"))
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    status: Mapped[QuoteStatus] = mapped_column(Enum(QuoteStatus, name="quote_status"))
    verification: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    # The same claim by the same speaker, reported earlier in another article.
    # Kept for audit and shown as "Also reported in", never as a second quote.
    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("quotes.id"))
    duplicate_method: Mapped[str | None] = mapped_column(String(10))  # text | llm
    # A newer quote whose facts have overtaken this one. Set once, never cleared,
    # so a quote hidden from one report does not reappear in the next.
    superseded_by_id: Mapped[int | None] = mapped_column(ForeignKey("quotes.id"))
    last_verified_at: Mapped[datetime | None] = _ts(nullable=True)


class Claim(Base):
    """What a quote asserts, in a structured form: the basis for obsolescence.

    Written by the LLM, never shown as quote text. Code owns the quote link,
    the as-of date (the article's publication date) and the topic key format.
    """

    __tablename__ = "claims"
    __table_args__ = (UniqueConstraint("quote_id", name="uq_claim_quote"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    quote_id: Mapped[int] = mapped_column(ForeignKey("quotes.id"))
    subject: Mapped[str] = mapped_column(String(300))  # "US-Russia peace talks"
    topic_key: Mapped[str] = mapped_column(String(150), index=True)  # "peace_initiatives.status"
    claim_type: Mapped[ClaimType] = mapped_column(Enum(ClaimType, name="claim_type"))
    value: Mapped[str] = mapped_column(Text)  # "to start next week"
    as_of: Mapped[datetime] = _ts()
    embedding: Mapped[list[float] | None] = mapped_column(VectorType)
    embedding_model: Mapped[str | None] = mapped_column(String(100))
    # Claims about the same matter share a cluster, named after its first claim's
    # id. NULL means "not grouped yet" (or re-embedded since).
    cluster_id: Mapped[int | None] = mapped_column(Integer, index=True)
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), server_default=func.now())


class DuplicateCheck(Base):
    """A pair code found close but not near-verbatim, judged by the LLM.

    `candidate_id` is the earlier, kept quote; `verdict` is NULL until judged.
    Every pair considered is kept, with the call that judged it.
    """

    __tablename__ = "duplicate_checks"
    __table_args__ = (UniqueConstraint("quote_id", "candidate_id", name="uq_duplicate_pair"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    quote_id: Mapped[int] = mapped_column(ForeignKey("quotes.id"), index=True)
    candidate_id: Mapped[int] = mapped_column(ForeignKey("quotes.id"))
    distance: Mapped[float] = mapped_column(Float)
    verdict: Mapped[bool | None] = mapped_column(Boolean)
    reason: Mapped[str | None] = mapped_column(Text)
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), server_default=func.now())


class ObsolescenceCheck(Base):
    """An older quote paired with a newer, close one: "has the newer overtaken it?"

    Code creates the pair, the LLM gives the verdict, and code applies it only
    if the newer quote really is newer and still shown.
    """

    __tablename__ = "obsolescence_checks"
    __table_args__ = (UniqueConstraint("quote_id", "newer_id", name="uq_obsolescence_pair"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    quote_id: Mapped[int] = mapped_column(ForeignKey("quotes.id"), index=True)
    newer_id: Mapped[int] = mapped_column(ForeignKey("quotes.id"))
    distance: Mapped[float] = mapped_column(Float)
    verdict: Mapped[bool | None] = mapped_column(Boolean)
    reason: Mapped[str | None] = mapped_column(Text)
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), server_default=func.now())


class Reverification(Base):
    """One later download of an article to check that its quotes are still in it."""

    __tablename__ = "reverifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id"), index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    checked_at: Mapped[datetime] = _ts()
    # unchanged | confirmed | changed | suspicious | failed
    outcome: Mapped[str] = mapped_column(String(20), default="failed")
    quotes_checked: Mapped[int] = mapped_column(Integer, default=0)
    quotes_missing: Mapped[int] = mapped_column(Integer, default=0)
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    snapshot_path: Mapped[str | None] = mapped_column(String(500))  # the page as it was then
    detail: Mapped[str | None] = mapped_column(Text)


class SectionSummary(Base):
    """The LLM-written 1-2 sentences for one section of one report.

    A summary that failed the deterministic checks is stored too (status
    `rejected`, with what the model wrote and why it was refused), so what
    was kept out of a report can be audited.
    """

    __tablename__ = "section_summaries"
    __table_args__ = (UniqueConstraint("report_id", "section", name="uq_section_summary"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("reports.id"), index=True)
    section: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20))  # ok | rejected | failed
    text: Mapped[str | None] = mapped_column(Text)  # as printed; NULL unless ok
    raw_text: Mapped[str | None] = mapped_column(Text)  # as the model wrote it
    problems: Mapped[list[str]] = mapped_column(JsonType, default=list)
    quote_ids: Mapped[list[int]] = mapped_column(JsonType, default=list)
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"))
    # The second LLM call that checked the text against the quotes, if it got that far.
    check_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), server_default=func.now())


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    as_of: Mapped[datetime] = _ts()
    # daily: written on its own day. rebuild: a past day reconstructed later.
    kind: Mapped[str] = mapped_column(String(10), default="daily", server_default="daily")
    period_start: Mapped[datetime] = _ts()
    period_end: Mapped[datetime] = _ts()
    md_path: Mapped[str] = mapped_column(String(500))
    quote_ids: Mapped[list[int]] = mapped_column(JsonType, default=list)
    sha256: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    generated_at: Mapped[datetime] = mapped_column(UtcDateTime(), server_default=func.now())
