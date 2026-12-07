"""Report step: verified quotes of the rolling 14-day window -> Markdown file.

With an LLM client, each section gets a 1-2 sentence summary that code has
checked; without one the report is written without summaries.

After rendering, a self-check proves that every quote appears byte-for-byte
in the file; a report that fails it is never written. The file's sha256 and
the list of quote IDs are stored, so any report can be audited later.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from quotes.db.models import Quote, QuoteStatus, QuoteType, Report, SectionSummary
from quotes.llm.client import LlmClient
from quotes.logging import get_logger
from quotes.report.render import (
    LONDON,
    Changes,
    QuoteView,
    group_by_section,
    missing_quotes,
    render_report,
)
from quotes.report.summarise import SectionResult, summarise_sections

log = get_logger(__name__)

WINDOW_DAYS = 14
REBUILT_DIR = "rebuilt"


class ReportIntegrityError(RuntimeError):
    pass


def window(today: date) -> tuple[date, date, datetime, datetime]:
    """Rolling window of WINDOW_DAYS London calendar days ending today (inclusive)."""
    start_day = today - timedelta(days=WINDOW_DAYS - 1)
    start = datetime.combine(start_day, time.min, tzinfo=LONDON)
    end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=LONDON)
    return start_day, today, start, end


def _also_reported(session: Session, quotes: list[Quote]) -> dict[int, list[tuple[str, str]]]:
    """Other articles that carried each kept quote's claim, oldest first."""
    if not quotes:
        return {}
    by_id = {q.id: q for q in quotes}
    duplicates = session.scalars(
        select(Quote)
        .where(Quote.duplicate_of_id.in_(by_id), Quote.status == QuoteStatus.verified)
        .order_by(Quote.publication_date, Quote.id)
    )
    links: dict[int, list[tuple[str, str]]] = {}
    for dup in duplicates:
        kept = by_id[cast(int, dup.duplicate_of_id)]  # non-NULL: matched by the query
        found = links.setdefault(kept.id, [])
        link = (dup.article_title, dup.article_url)
        if dup.article_url != kept.article_url and link not in found:
            found.append(link)
    return links


def load_quotes(session: Session, start: datetime, end: datetime) -> list[QuoteView]:
    """Verified, current quotes of the window, each claim once.

    Duplicates become "Also reported in" links; superseded quotes are left out.
    """
    rows = list(
        session.scalars(
            select(Quote)
            .where(
                Quote.status == QuoteStatus.verified,
                Quote.duplicate_of_id.is_(None),
                Quote.superseded_by_id.is_(None),
                Quote.publication_date >= start,
                Quote.publication_date < end,
            )
            .order_by(Quote.id)
        )
    )
    also = _also_reported(session, rows)
    return [_view(q, also.get(q.id, [])) for q in rows]


def _view(q: Quote, also: list[tuple[str, str]]) -> QuoteView:
    return QuoteView(
        quote_id=q.id,
        text=q.text,
        speaker=q.speaker,
        speaker_role=q.speaker_role,
        source_name=q.source_name,
        publication=q.publication,
        published_at=q.publication_date,
        article_title=q.article_title,
        article_url=q.article_url,
        topic_tags=tuple(q.topic_tags),
        is_statement=q.quote_type == QuoteType.key_statement,
        also_reported=tuple(also),
    )


def _withdrawn_after(quote: Quote, moment: datetime) -> bool:
    """True if the quote was still published at `moment` and withdrawn later."""
    at = ((quote.verification or {}).get("reverify") or {}).get("at")
    return (
        quote.status == QuoteStatus.withdrawn
        and at is not None
        and datetime.fromisoformat(at) >= moment
    )


def load_quotes_as_of(session: Session, start: datetime, end: datetime) -> list[QuoteView]:
    """The window's quotes as a report at `end` would have shown them.

    Built from today's stored decisions, each applied only if the other quote
    it depends on had been published before `end`:
    - a quote is superseded only by a newer quote already published;
    - a quote is a duplicate only of a kept quote already published; when
      the kept quote came later, the earliest duplicate stands in for it;
    - a quote withdrawn after `end` was still shown.
    This is a reconstruction, not a replay: the LLM judged pairs with all of
    today's quotes in view, and a run on that day might have compared others.
    """
    candidates = list(
        session.scalars(
            select(Quote)
            .where(
                Quote.status.in_([QuoteStatus.verified, QuoteStatus.withdrawn]),
                Quote.publication_date >= start,
                Quote.publication_date < end,
            )
            .order_by(Quote.publication_date, Quote.id)
        )
    )
    present = [
        q for q in candidates if q.status == QuoteStatus.verified or _withdrawn_after(q, end)
    ]
    others = {q.duplicate_of_id for q in present} | {q.superseded_by_id for q in present}
    published = dict(
        session.execute(
            select(Quote.id, Quote.publication_date).where(Quote.id.in_(others - {None}))
        ).all()
    )

    def known(quote_id: int | None) -> bool:
        return quote_id is not None and published[quote_id] < end

    shown: list[Quote] = []
    stand_in: dict[int, Quote] = {}  # kept quote not yet published -> its earliest duplicate
    repeats: dict[int, list[Quote]] = {}  # shown quote ID -> the quotes that repeat it
    for quote in present:
        if known(quote.superseded_by_id):
            continue
        kept = quote.duplicate_of_id
        if kept is None:
            shown.append(quote)
        elif known(kept):
            repeats.setdefault(kept, []).append(quote)
        elif kept in stand_in:
            repeats.setdefault(stand_in[kept].id, []).append(quote)
        else:
            stand_in[kept] = quote
            shown.append(quote)

    views = []
    for quote in sorted(shown, key=lambda q: q.id):
        links: list[tuple[str, str]] = []
        for dup in repeats.get(quote.id, []):
            link = (dup.article_title, dup.article_url)
            if dup.article_url != quote.article_url and link not in links:
                links.append(link)
        views.append(_view(quote, links))
    return views


def previous_report(session: Session, today: date) -> Report | None:
    """The last report of an earlier London day (not an earlier run of today)."""
    midnight = datetime.combine(today, time.min, tzinfo=LONDON)
    return session.scalars(
        select(Report)
        .where(Report.as_of < midnight, Report.kind == "daily")  # never a rebuilt report
        .order_by(Report.as_of.desc(), Report.id.desc())
    ).first()


def changes_since(
    session: Session,
    previous: Report | None,
    shown: list[QuoteView],
    *,
    start: datetime,
    end: datetime,
) -> Changes:
    """Count what changed since `previous` and what the window holds but does not show."""
    in_window = (
        Quote.status == QuoteStatus.verified,
        Quote.publication_date >= start,
        Quote.publication_date < end,
    )
    hidden_duplicates = session.scalar(
        select(func.count())
        .select_from(Quote)
        .where(*in_window, Quote.duplicate_of_id.is_not(None))
    )
    hidden_superseded = session.scalar(
        select(func.count())
        .select_from(Quote)
        .where(*in_window, Quote.duplicate_of_id.is_(None), Quote.superseded_by_id.is_not(None))
    )
    counts = {"left_window": 0, "superseded": 0, "merged": 0, "withdrawn": 0}
    new = 0
    if previous is not None:
        before = set(previous.quote_ids)
        new = sum(q.quote_id not in before for q in shown)
        gone = before - {q.quote_id for q in shown}
        for quote in session.scalars(select(Quote).where(Quote.id.in_(gone))):
            # One reason per quote, the most telling first.
            if quote.status != QuoteStatus.verified:
                counts["withdrawn"] += 1
            elif quote.superseded_by_id is not None:
                counts["superseded"] += 1
            elif quote.duplicate_of_id is not None:
                counts["merged"] += 1
            else:
                counts["left_window"] += 1
    return Changes(
        previous_day=previous.as_of.astimezone(LONDON).date() if previous else None,
        new=new,
        hidden_duplicates=hidden_duplicates or 0,
        hidden_superseded=hidden_superseded or 0,
        **counts,
    )


def build_report(
    session: Session,
    *,
    reports_dir: Path,
    run_id: int,
    now: datetime | None = None,
    llm: LlmClient | None = None,
    model: str | None = None,
    as_of: date | None = None,
) -> Report:
    """Write today's report, or rebuild the report of the past day `as_of`.

    A rebuilt report goes to `rebuilt/`, so it can never replace a daily
    report, and carries no generation time: the same day gives the same bytes.
    """
    now = now or datetime.now(UTC)
    today = as_of or now.astimezone(LONDON).date()
    start_day, end_day, start, end = window(today)
    changes: Changes | None = None
    if as_of is not None:
        quotes = load_quotes_as_of(session, start, end)
    else:
        quotes = load_quotes(session, start, end)
        previous = previous_report(session, today)
        if previous is not None:
            before = set(previous.quote_ids)
            quotes = [replace(q, is_new=q.quote_id not in before) for q in quotes]
        changes = changes_since(session, previous, quotes, start=start, end=end)
    results: list[SectionResult] = []
    if llm is not None and model is not None:
        results = summarise_sections(
            session, llm, group_by_section(quotes), model=model, run_id=run_id
        )
    markdown = render_report(
        quotes,
        period_start=start_day,
        period_end=end_day,
        generated_at=now,
        summaries={r.section: r.text for r in results} if results else None,
        changes=changes,
        rebuilt=as_of is not None,
    )

    missing = missing_quotes(markdown, quotes)
    if missing:
        raise ReportIntegrityError(f"quotes not reproduced verbatim: {missing}")

    folder = reports_dir / REBUILT_DIR if as_of is not None else reports_dir
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{today:%Y-%m-%d}.md"
    data = markdown.encode("utf-8")
    path.write_bytes(data)
    report = Report(
        as_of=end if as_of is not None else now,
        kind="rebuild" if as_of is not None else "daily",
        period_start=start,
        period_end=end,
        md_path=str(path.relative_to(reports_dir)),
        quote_ids=[q.quote_id for q in quotes],
        sha256=hashlib.sha256(data).hexdigest(),
        run_id=run_id,
    )
    session.add(report)
    session.flush()
    session.add_all(
        SectionSummary(
            report_id=report.id,
            section=r.section,
            status=r.status,
            text=r.text,
            raw_text=r.raw_text,
            problems=r.problems,
            quote_ids=r.quote_ids,
            llm_call_id=r.llm_call_id,
            check_call_id=r.check_call_id,
        )
        for r in results
    )
    session.flush()
    log.info("report_written", path=str(path), quotes=len(quotes), report_id=report.id)
    return report
