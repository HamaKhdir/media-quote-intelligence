"""Claim-level grouping: clusters of related claims, and same-claim duplicates.

Deterministic code, no LLM. Each claim not grouped yet is compared, by the
cosine distance of its embedding, with every claim grouped before it:

- Cluster: the claim joins the cluster of its nearest claim if that claim is
  within `cluster` distance; otherwise it starts a new cluster. Clusters group
  claims about the same matter (for example "talks will start next week" and
  "talks have started"), which is where obsolescence is decided later.
- Duplicate candidates: kept quotes with the same speaker (full name or
  surname), from a different article (two sentences in one article are two
  statements), within `duplicate` distance. Distance alone is not enough:
  on the backfill data about half of such pairs were two different remarks
  by one person on one topic. So:
    - near-verbatim text (one outlet's transcript of the other's) is a
      duplicate at once, decided by code;
    - otherwise the nearest candidates go to a review queue
      (`duplicate_checks`) that the LLM judges by pair ID (claims.judge).
  A duplicate points to a kept quote, so there are no chains.

Decisions are monotonic: a claim is grouped once, and an earlier quote that
has been kept is never turned into a duplicate later, so a quote that already
appeared in a report keeps its place. Within one batch, direct quotes are
processed before key statements, so the speaker's own words are kept over a
journalist's paraphrase of them.

Thresholds belong to one embedding model, because distances from different
models are not comparable. A model without thresholds is refused.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from quotes.db.models import Claim, DuplicateCheck, Quote, QuoteStatus, QuoteType
from quotes.logging import get_logger

log = get_logger(__name__)


@dataclass(frozen=True)
class Thresholds:
    duplicate: float  # max cosine distance for "the same claim"
    cluster: float  # max cosine distance for "about the same matter"


# For bge-small on the live data of 2026-12-06: every true duplicate found
# among same-speaker, cross-article pairs was within 0.15, but so were many
# different remarks on the same topic (after the backfill, about half of the
# pairs between 0.07 and 0.15). Distance therefore only selects candidates;
# near-verbatim text or the LLM judge decides. The cluster threshold is
# provisional until the obsolescence evaluation in S5.
THRESHOLDS: dict[str, Thresholds] = {
    "fastembed:BAAI/bge-small-en-v1.5": Thresholds(duplicate=0.15, cluster=0.20),
}

MAX_REVIEWS = 3  # nearest candidates sent to the LLM per quote
_TOKEN = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
_MIN_TOKENS = 5  # shorter texts are too generic to call verbatim
_CONTAINMENT = 0.75

_HONORIFICS = {"mr", "mrs", "ms", "miss", "dr", "sir", "dame"}
_NON_WORD = re.compile(r"[^\w\s-]")


def _name_tokens(name: str) -> list[str]:
    tokens = _NON_WORD.sub("", name.casefold()).split()
    return [t for t in tokens if t not in _HONORIFICS]


def same_speaker(a: str | None, b: str | None) -> bool:
    """Equal names, or one name is the other's ending ("Rubio" / "Marco Rubio")."""
    if not a or not b:
        return False
    ta, tb = _name_tokens(a), _name_tokens(b)
    if not ta or not tb:
        return False
    short, long = sorted((ta, tb), key=len)
    return long[len(long) - len(short) :] == short


def near_verbatim(a: str, b: str) -> bool:
    """True when most words of the shorter text appear in the longer one.

    Catches the same remark as transcribed by two outlets (a fragment, a
    different filler word), not paraphrases: those go to the LLM review.
    """
    ta, tb = set(_TOKEN.findall(a.casefold())), set(_TOKEN.findall(b.casefold()))
    short, long = sorted((ta, tb), key=len)
    if len(short) < _MIN_TOKENS:
        return False
    return len(short & long) / len(short) >= _CONTAINMENT


@dataclass
class GroupStats:
    claims: int = 0
    new_clusters: int = 0
    duplicates: int = 0  # decided by code (near-verbatim text)
    reviews: int = 0  # pairs queued for the LLM judge

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _unit(vector: list[float]) -> np.ndarray[Any, np.dtype[np.float64]]:
    v = np.asarray(vector, dtype=np.float64)
    norm = float(np.linalg.norm(v))
    return v / norm if norm else v


def group_pending(
    session: Session, *, model: str, thresholds: Thresholds | None = None
) -> GroupStats:
    limits = thresholds or THRESHOLDS.get(model)
    if limits is None:
        raise ValueError(f"no grouping thresholds for embedding model {model!r}")

    rows = session.execute(
        select(Claim, Quote)
        .join(Quote, Quote.id == Claim.quote_id)
        .where(
            Claim.embedding_model == model,
            Claim.embedding.is_not(None),
            Quote.status == QuoteStatus.verified,
        )
        .order_by(Claim.id)
    ).all()
    grouped = [(c, q) for c, q in rows if c.cluster_id is not None]
    pending = sorted(
        ((c, q) for c, q in rows if c.cluster_id is None),
        key=lambda cq: (
            cq[1].quote_type == QuoteType.key_statement,
            cq[1].publication_date,
            cq[1].id,
        ),
    )

    stats = GroupStats()
    vectors = [_unit(c.embedding or []) for c, _ in grouped]
    for claim, quote in pending:
        v = _unit(claim.embedding or [])
        distances = [1.0 - float(np.dot(v, other)) for other in vectors]

        nearest = min(range(len(distances)), key=distances.__getitem__, default=None)
        if nearest is not None and distances[nearest] <= limits.cluster:
            claim.cluster_id = grouped[nearest][0].cluster_id
        else:
            session.flush()  # the claim needs its id to name a new cluster
            claim.cluster_id = claim.id
            stats.new_clusters += 1

        targets = [
            (d, other_quote)
            for d, (_, other_quote) in zip(distances, grouped, strict=True)
            if d <= limits.duplicate
            and other_quote.duplicate_of_id is None
            and other_quote.article_id != quote.article_id
            and same_speaker(other_quote.speaker, quote.speaker)
        ]
        targets.sort(key=lambda t: (t[0], t[1].id))
        verbatim = next((t for t in targets if near_verbatim(quote.text, t[1].text)), None)
        if verbatim is not None:
            quote.duplicate_of_id = verbatim[1].id
            quote.duplicate_method = "text"
            stats.duplicates += 1
        else:
            for distance, other_quote in targets[:MAX_REVIEWS]:
                session.add(
                    DuplicateCheck(
                        quote_id=quote.id, candidate_id=other_quote.id, distance=distance
                    )
                )
                stats.reviews += 1

        grouped.append((claim, quote))
        vectors.append(v)
        stats.claims += 1

    session.flush()
    log.info("claims_grouped", model=model, **stats.as_dict())
    return stats


def reset_grouping(session: Session) -> dict[str, int]:
    """Clear clusters, duplicates and unjudged-or-judged reviews, for a regroup.

    A maintenance operation for when the grouping rules change; it breaks
    the usual "never reversed" guarantee on purpose, so the caller records
    it as a maintenance run. Quotes, claims and LLM calls are untouched.
    """
    duplicates = list(session.scalars(select(Quote).where(Quote.duplicate_of_id.is_not(None))))
    for quote in duplicates:
        quote.duplicate_of_id = None
        quote.duplicate_method = None
    grouped = list(session.scalars(select(Claim).where(Claim.cluster_id.is_not(None))))
    for claim in grouped:
        claim.cluster_id = None
    checks = list(session.scalars(select(DuplicateCheck)))
    for check in checks:
        session.delete(check)
    session.flush()
    stats = {
        "duplicates_cleared": len(duplicates),
        "claims_ungrouped": len(grouped),
        "checks_removed": len(checks),
    }
    log.info("grouping_reset", **stats)
    return stats
