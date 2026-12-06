"""Candidate step: stored articles -> deterministic direct-quote candidates.

Idempotent: an article is processed only if it has no candidates yet, and the
(article, paragraph, offset) unique constraint guards against duplicates.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from quotes.db.models import Article, QuoteCandidate
from quotes.logging import get_logger
from quotes.parse.candidates import EXTRACTOR_VERSION, extract_candidates

log = get_logger(__name__)


@dataclass
class CandidateStats:
    articles: int = 0
    articles_without_quotes: int = 0
    candidates: int = 0
    with_speaker: int = 0
    dropped_short: int = 0

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def pending_articles(session: Session) -> list[Article]:
    has_candidates = exists().where(QuoteCandidate.article_id == Article.id)
    return list(session.scalars(select(Article).where(~has_candidates).order_by(Article.id)))


def extract_for_article(session: Session, article: Article) -> tuple[int, int, int]:
    """Store candidates for one article; return (stored, with_speaker, dropped_short)."""
    result = extract_candidates(article.paragraphs)
    for c in result.candidates:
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
                extractor_version=EXTRACTOR_VERSION,
            )
        )
    with_speaker = sum(1 for c in result.candidates if c.speaker_guess)
    log.info(
        "candidates_extracted",
        article_id=article.id,
        candidates=len(result.candidates),
        with_speaker=with_speaker,
        dropped_short=result.dropped_short,
    )
    return len(result.candidates), with_speaker, result.dropped_short


def extract_pending(session: Session) -> CandidateStats:
    stats = CandidateStats()
    for article in pending_articles(session):
        stored, with_speaker, dropped = extract_for_article(session, article)
        stats.articles += 1
        stats.candidates += stored
        stats.with_speaker += with_speaker
        stats.dropped_short += dropped
        if stored == 0:
            stats.articles_without_quotes += 1
    session.flush()
    return stats
