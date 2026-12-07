"""Read-only queries behind the dashboard. Nothing here writes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from quotes.db.models import (
    Claim,
    DuplicateCheck,
    LlmCall,
    ObsolescenceCheck,
    Quote,
    QuoteStatus,
    Reverification,
    Run,
)
from quotes.web.views import LONDON

PAGE_SIZE = 50
CSV_LIMIT = 10_000
STATES = ("shown", "duplicate", "superseded", "withdrawn")


def quote_state(q: Quote) -> str:
    """Why a quote is or is not in reports, in one word."""
    if q.status != QuoteStatus.verified:
        return q.status.value
    if q.duplicate_of_id is not None:
        return "duplicate"
    if q.superseded_by_id is not None:
        return "superseded"
    return "shown"


def _state_filter(state: str) -> list[ColumnElement[bool]]:
    verified = Quote.status == QuoteStatus.verified
    return {
        "shown": [verified, Quote.duplicate_of_id.is_(None), Quote.superseded_by_id.is_(None)],
        "duplicate": [verified, Quote.duplicate_of_id.is_not(None)],
        "superseded": [
            verified,
            Quote.duplicate_of_id.is_(None),
            Quote.superseded_by_id.is_not(None),
        ],
        "withdrawn": [Quote.status == QuoteStatus.withdrawn],
    }[state]


def _contains(column: Any, needle: str) -> ColumnElement[bool]:
    """Case-insensitive substring match; % and _ in the needle are literal."""
    escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    result: ColumnElement[bool] = column.ilike(f"%{escaped}%", escape="\\")
    return result


@dataclass(frozen=True)
class QuoteFilter:
    text: str = ""
    speaker: str = ""
    state: str = ""
    since: date | None = None
    until: date | None = None

    def conditions(self) -> list[ColumnElement[bool]]:
        found: list[ColumnElement[bool]] = []
        if self.text:
            found.append(_contains(Quote.text, self.text))
        if self.speaker:
            found.append(_contains(Quote.speaker, self.speaker))
        if self.state:
            found += _state_filter(self.state)
        if self.since:
            found.append(
                Quote.publication_date >= datetime.combine(self.since, time.min, tzinfo=LONDON)
            )
        if self.until:
            end = datetime.combine(self.until + timedelta(days=1), time.min, tzinfo=LONDON)
            found.append(Quote.publication_date < end)
        return found


def count_quotes(session: Session, flt: QuoteFilter) -> int:
    return session.scalar(select(func.count()).select_from(Quote).where(*flt.conditions())) or 0


def find_quotes(session: Session, flt: QuoteFilter, *, limit: int, offset: int = 0) -> list[Quote]:
    return list(
        session.scalars(
            select(Quote)
            .where(*flt.conditions())
            .order_by(Quote.publication_date.desc(), Quote.id.desc())
            .limit(limit)
            .offset(offset)
        )
    )


def state_counts(session: Session) -> dict[str, int]:
    return {
        state: session.scalar(select(func.count()).select_from(Quote).where(*_state_filter(state)))
        or 0
        for state in STATES
    }


@dataclass
class QuoteDetail:
    quote: Quote
    claim: Claim | None
    kept: Quote | None  # the quote this one repeats
    repeats: list[Quote]  # quotes that repeat this one
    newer: Quote | None  # the quote that made this one obsolete
    overtaken: list[Quote]  # quotes this one made obsolete
    duplicate_checks: list[DuplicateCheck]
    obsolescence_checks: list[ObsolescenceCheck]
    last_reverification: Reverification | None


def quote_detail(session: Session, quote_id: int) -> QuoteDetail | None:
    quote = session.get(Quote, quote_id)
    if quote is None:
        return None

    def get(other: int | None) -> Quote | None:
        return session.get(Quote, other) if other is not None else None

    return QuoteDetail(
        quote=quote,
        claim=session.scalars(select(Claim).where(Claim.quote_id == quote.id)).first(),
        kept=get(quote.duplicate_of_id),
        repeats=list(
            session.scalars(
                select(Quote).where(Quote.duplicate_of_id == quote.id).order_by(Quote.id)
            )
        ),
        newer=get(quote.superseded_by_id),
        overtaken=list(
            session.scalars(
                select(Quote).where(Quote.superseded_by_id == quote.id).order_by(Quote.id)
            )
        ),
        duplicate_checks=list(
            session.scalars(
                select(DuplicateCheck)
                .where(DuplicateCheck.quote_id == quote.id)
                .order_by(DuplicateCheck.distance)
            )
        ),
        obsolescence_checks=list(
            session.scalars(
                select(ObsolescenceCheck)
                .where(ObsolescenceCheck.quote_id == quote.id)
                .order_by(ObsolescenceCheck.distance)
            )
        ),
        last_reverification=session.scalars(
            select(Reverification)
            .where(Reverification.article_id == quote.article_id)
            .order_by(Reverification.checked_at.desc(), Reverification.id.desc())
        ).first(),
    )


def count_runs(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Run)) or 0


def list_runs(session: Session, *, limit: int, offset: int) -> list[tuple[Run, int, float]]:
    """Runs, newest first, each with its number of LLM calls and their cost."""
    calls = (
        select(
            LlmCall.run_id,
            func.count().label("calls"),
            func.coalesce(func.sum(LlmCall.cost_usd), 0.0).label("cost"),
        )
        .group_by(LlmCall.run_id)
        .subquery()
    )
    rows = session.execute(
        select(Run, func.coalesce(calls.c.calls, 0), func.coalesce(calls.c.cost, 0.0))
        .outerjoin(calls, calls.c.run_id == Run.id)
        .order_by(Run.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [(run, int(n), float(cost)) for run, n, cost in rows]


def run_calls(session: Session, run_id: int) -> list[LlmCall]:
    return list(
        session.scalars(select(LlmCall).where(LlmCall.run_id == run_id).order_by(LlmCall.id))
    )


def spend(session: Session, *, since: datetime | None = None) -> float:
    query = select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0))
    if since is not None:
        query = query.where(LlmCall.created_at >= since)
    return float(session.scalar(query) or 0.0)
