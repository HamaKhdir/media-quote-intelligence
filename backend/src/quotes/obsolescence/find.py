"""Find obsolescence candidates: each quote paired with newer, close quotes.

Deterministic code, no LLM. A quote can only be overtaken by something
published later about the same matter, so for every shown quote code looks
for the nearest quotes (by claim embedding) that are strictly newer, and
queues those pairs for the LLM judge.

Why pairs and not clusters: single-link clusters chain. On the backfill
data one cluster grew to 48 quotes about several different matters, which
is both too much context for one judgement and too loose a notion of "the
same matter". A quote's own nearest newer neighbours stay small and local.

Rules
- The older quote's claim must be able to expire: a status, a figure, a
  forecast or a position. An event that happened stays true.
- The newer quote must be published on a later London day, shown (verified,
  not a duplicate), and within the model's distance limit. Two articles of
  one day do not tell us which statement was made last: on the backfill
  data, "now it works" was judged overtaken by "we did not receive it for
  three days", published 22 minutes later but describing the earlier state.
- At most MAX_NEWER new pairs per quote and run, nearest first; a pair is
  never queued twice, and a superseded quote is never paired again. Later
  runs reach the next-nearest quotes, so the work is spread, not skipped.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from quotes.db.models import Claim, ClaimType, ObsolescenceCheck, Quote, QuoteStatus
from quotes.logging import get_logger

log = get_logger(__name__)

MAX_NEWER = 5
# Cosine distance within which a newer claim is "about the same matter".
# Distances differ between embedding models, so the limit belongs to one model.
MAX_DISTANCE: dict[str, float] = {"fastembed:BAAI/bge-small-en-v1.5": 0.20}
CAN_EXPIRE = {ClaimType.status, ClaimType.figure, ClaimType.forecast, ClaimType.position}
LONDON = ZoneInfo("Europe/London")


def on_a_later_day(older: datetime, newer: datetime) -> bool:
    """True when `newer` falls on a later London calendar day than `older`."""

    def day(moment: datetime) -> date:
        aware = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
        return aware.astimezone(LONDON).date()

    return day(newer) > day(older)


@dataclass
class FindStats:
    quotes: int = 0  # older quotes that got at least one new pair
    pairs: int = 0

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _unit(vector: list[float]) -> np.ndarray[Any, np.dtype[np.float64]]:
    v = np.asarray(vector, dtype=np.float64)
    norm = float(np.linalg.norm(v))
    return v / norm if norm else v


def find_candidates(
    session: Session,
    *,
    model: str,
    max_distance: float | None = None,
    since: datetime | None = None,
) -> FindStats:
    """Queue pairs for quotes published at or after `since` (default: all).

    The daily run passes the start of the report window: a quote that has
    left the window is no longer shown, so judging it would be wasted money.
    """
    limit = max_distance if max_distance is not None else MAX_DISTANCE.get(model)
    if limit is None:
        raise ValueError(f"no obsolescence distance for embedding model {model!r}")

    rows = session.execute(
        select(Claim, Quote)
        .join(Quote, Quote.id == Claim.quote_id)
        .where(
            Claim.embedding_model == model,
            Claim.embedding.is_not(None),
            Quote.status == QuoteStatus.verified,
            Quote.duplicate_of_id.is_(None),
        )
        .order_by(Claim.as_of, Claim.id)
    ).all()
    shown = [(c, q, _unit(c.embedding or [])) for c, q in rows]
    known = {
        (quote_id, newer_id)
        for quote_id, newer_id in session.execute(
            select(ObsolescenceCheck.quote_id, ObsolescenceCheck.newer_id)
        )
    }

    stats = FindStats()
    for claim, quote, vector in shown:
        if quote.superseded_by_id is not None or claim.claim_type not in CAN_EXPIRE:
            continue
        if since is not None and claim.as_of < since:
            continue
        newer = sorted(
            (
                (1.0 - float(np.dot(vector, other_vector)), other_quote.id)
                for other_claim, other_quote, other_vector in shown
                if on_a_later_day(claim.as_of, other_claim.as_of)
                and (quote.id, other_quote.id) not in known
            ),
        )
        close = [(d, newer_id) for d, newer_id in newer if d <= limit][:MAX_NEWER]
        for distance, newer_id in close:
            session.add(ObsolescenceCheck(quote_id=quote.id, newer_id=newer_id, distance=distance))
        stats.pairs += len(close)
        stats.quotes += int(bool(close))
    session.flush()
    log.info("obsolescence_candidates", model=model, **stats.as_dict())
    return stats
