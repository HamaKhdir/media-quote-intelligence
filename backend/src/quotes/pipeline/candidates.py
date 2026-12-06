"""Candidate step: stored articles -> deterministic candidates.

Two extractors run on every article: direct quotes (text between quotation
marks) and key statements (whole sentences of reported speech). Each article
records the extractor versions that scanned it (`candidates_version`), so
upgrading an extractor rescans older articles. A rescan only adds spans that
are not stored yet: earlier candidates, and the LLM's judgement of them, are
never changed. The (article, paragraph, offset) unique constraint guards
against duplicates.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from quotes.db.models import Article, QuoteCandidate
from quotes.logging import get_logger
from quotes.parse.candidates import EXTRACTOR_VERSION, extract_candidates
from quotes.parse.statements import STATEMENT_EXTRACTOR_VERSION, extract_statements

log = get_logger(__name__)

CANDIDATES_VERSION = f"q{EXTRACTOR_VERSION}+{STATEMENT_EXTRACTOR_VERSION}"


@dataclass
class CandidateStats:
    articles: int = 0
    articles_without_quotes: int = 0
    candidates: int = 0
    statements: int = 0
    with_speaker: int = 0
    dropped_short: int = 0

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def pending_articles(session: Session) -> list[Article]:
    stmt = (
        select(Article)
        .where(
            or_(
                Article.candidates_version.is_(None),
                Article.candidates_version != CANDIDATES_VERSION,
            )
        )
        .order_by(Article.id)
    )
    return list(session.scalars(stmt))


def extract_for_article(session: Session, article: Article) -> CandidateStats:
    """Store new candidates for one article and mark it as scanned."""
    quotes = extract_candidates(article.paragraphs)
    statements = extract_statements(article.paragraphs)
    rows = session.execute(
        select(QuoteCandidate.paragraph_index, QuoteCandidate.char_start).where(
            QuoteCandidate.article_id == article.id
        )
    )
    existing = {(index, start) for index, start in rows}
    stats = CandidateStats(articles=1, dropped_short=quotes.dropped_short)
    for c, version in [
        *((c, EXTRACTOR_VERSION) for c in quotes.candidates),
        *((c, STATEMENT_EXTRACTOR_VERSION) for c in statements),
    ]:
        if (c.paragraph_index, c.char_start) in existing:
            continue
        existing.add((c.paragraph_index, c.char_start))
        session.add(
            QuoteCandidate(
                article_id=article.id,
                paragraph_index=c.paragraph_index,
                char_start=c.char_start,
                char_end=c.char_end,
                text=c.text,
                kind=c.kind,
                word_count=c.word_count,
                speaker_guess=c.speaker_guess,
                attribution_verb=c.attribution_verb,
                speaker_method=c.speaker_method,
                extractor_version=version,
            )
        )
        stats.candidates += 1
        stats.statements += int(c.kind == "statement")
        stats.with_speaker += int(bool(c.speaker_guess))
    if not quotes.candidates:
        stats.articles_without_quotes = 1
    article.candidates_version = CANDIDATES_VERSION
    log.info("candidates_extracted", article_id=article.id, **stats.as_dict())
    return stats


def extract_pending(session: Session) -> CandidateStats:
    total = CandidateStats()
    for article in pending_articles(session):
        s = extract_for_article(session, article)
        for key, value in s.as_dict().items():
            setattr(total, key, getattr(total, key) + value)
    session.flush()
    return total
