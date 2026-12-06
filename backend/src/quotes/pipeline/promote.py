"""Promote step: selected candidates -> verified quotes.

Every field of a quote is copied by code from the article and the candidate;
nothing comes from LLM text except the speaker, which was already verified to
occur in the article. A candidate that fails any check is not stored as a
quote; the failed checks are recorded on the candidate for audit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from quotes.db.models import Article, Quote, QuoteCandidate, QuoteStatus, QuoteType
from quotes.logging import get_logger
from quotes.verify.checks import (
    Verification,
    dedup_key,
    v1_exact_substring,
    v2_single_paragraph,
    v3_no_stitching,
    v4_speaker_present,
    v5_metadata,
    v6_date_sanity,
    v7_url_integrity,
    v8_clean,
    v9_not_duplicate,
    v10_speaker_known,
)

log = get_logger(__name__)


@dataclass
class PromoteStats:
    considered: int = 0
    verified: int = 0
    rejected: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def pending_candidates(session: Session) -> list[QuoteCandidate]:
    already = exists().where(Quote.candidate_id == QuoteCandidate.id)
    stmt = (
        select(QuoteCandidate)
        .where(
            QuoteCandidate.selected.is_(True),
            ~already,
        )
        .order_by(QuoteCandidate.article_id, QuoteCandidate.paragraph_index)
    )
    # Candidates rejected earlier carry their verification result and are skipped.
    return [c for c in session.scalars(stmt) if not (c.selection or {}).get("verification")]


def seen_quotes(session: Session) -> dict[str, int]:
    """Dedup key -> quote ID for every stored quote (input to V9)."""
    return {dedup_key(text): qid for qid, text in session.execute(select(Quote.id, Quote.text))}


def verify_candidate(
    cand: QuoteCandidate,
    article: Article,
    snapshots_dir: Path,
    now: datetime,
    seen: dict[str, int] | None = None,
) -> tuple[Verification, dict[str, Any]]:
    selection = cand.selection or {}
    fields: dict[str, Any] = {
        "text": cand.text,
        "source_id": article.source_id,
        "source_name": article.source.name,
        "publication_date": article.published_at,
        "article_title": article.title,
        "article_url": article.canonical_url,
        "extraction_date": now,
    }
    snapshot = snapshots_dir / article.raw_html_path if article.raw_html_path else None
    speaker = selection.get("speaker")
    para, start, end = cand.paragraph_index, cand.char_start, cand.char_end
    v = Verification(
        [
            v1_exact_substring(
                cand.text,
                article.paragraphs,
                cand.paragraph_index,
                cand.char_start,
                cand.char_end,
                snapshot,
            ),
            v2_single_paragraph(cand.text, article.paragraphs, para, start, end),
            v3_no_stitching(cand.text, article.paragraphs, para, start, end),
            v4_speaker_present(speaker, article.title, article.paragraphs, para),
            v5_metadata(fields),
            v6_date_sanity(article.published_at, article.modified_at, now),
            v7_url_integrity(
                fields["article_url"],
                article.canonical_url,
                article.http_status,
                article.source.base_url,
            ),
            v8_clean(cand.text),
            v9_not_duplicate(cand.text, seen or {}),
            v10_speaker_known(speaker),
        ]
    )
    return v, fields


def promote_pending(session: Session, *, snapshots_dir: Path, run_id: int) -> PromoteStats:
    stats = PromoteStats()
    seen = seen_quotes(session)
    for cand in pending_candidates(session):
        stats.considered += 1
        article = session.get_one(Article, cand.article_id)
        now = datetime.now(UTC)
        verification, fields = verify_candidate(cand, article, snapshots_dir, now, seen)
        if not verification.ok:
            for check in verification.failed:
                stats.rejected[check] = stats.rejected.get(check, 0) + 1
            # Reassign (not mutate) so SQLAlchemy notices the JSON change.
            cand.selection = {**(cand.selection or {}), "verification": verification.as_dict()}
            log.info("quote_rejected", candidate_id=cand.id, failed=verification.failed)
            continue
        selection = cand.selection or {}
        quote = Quote(
            **fields,
            publication=article.publication,
            quote_type=QuoteType.key_statement if cand.kind == "statement" else QuoteType.direct,
            speaker=selection.get("speaker"),
            speaker_role=selection.get("speaker_role"),
            paragraph_index=cand.paragraph_index,
            char_start=cand.char_start,
            char_end=cand.char_end,
            topic_tags=selection.get("topic_tags", []),
            article_id=article.id,
            candidate_id=cand.id,
            article_sha256=article.content_sha256,
            llm_call_id=cand.selection_llm_call_id,
            run_id=run_id,
            status=QuoteStatus.verified,
            verification=verification.as_dict(),
            last_verified_at=now,
        )
        session.add(quote)
        session.flush()  # assigns quote.id for later V9 duplicates in this run
        seen[dedup_key(cand.text)] = quote.id
        stats.verified += 1
    session.flush()
    return stats
