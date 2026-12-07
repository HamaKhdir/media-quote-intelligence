"""Drawing the items to label, reproducibly.

Every choice is made by a seeded random generator or by a fixed ordering, so
the same data and seed give the same sample and nobody picks the examples by
hand. The items carry no answer of the pipeline: the labeller must not see it.
The size of each group the sample was drawn from is recorded next to the gold
files, because a sample that takes more of one group than of another cannot be
read as a rate without it.
"""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from quotes.db.models import Article, DuplicateCheck, ObsolescenceCheck, Quote, QuoteCandidate
from quotes.discovery.relevance import RelevanceResult
from quotes.evaluation.gold import (
    ArticleItem,
    GoldError,
    Labelled,
    PairItem,
    PassageItem,
    Span,
    save,
)
from quotes.sources.base import DiscoveredItem

MANIFEST = "SAMPLE.json"
SEED = 20261207


def generator(seed: int = SEED) -> random.Random:
    """A reproducible generator; it picks examples, it protects nothing."""
    return random.Random(seed)  # noqa: S311


@dataclass
class Sample[T: Labelled]:
    items: list[T]
    # Group name -> (size of the group, number taken from it).
    groups: dict[str, tuple[int, int]] = field(default_factory=dict)


def _take[T](rng: random.Random, pool: Sequence[T], n: int) -> list[T]:
    return rng.sample(list(pool), min(n, len(pool)))


def _finish[T: Labelled](
    rng: random.Random, prefix: str, items: list[T], groups: dict[str, tuple[int, int]]
) -> Sample[T]:
    """Shuffle so that position says nothing about the group, then number the items."""
    rng.shuffle(items)
    for number, item in enumerate(items, start=1):
        item.id = f"{prefix}{number:03d}"
    return Sample(items, groups)


def span_of(quote: Quote) -> Span:
    return Span(
        article_url=quote.article_url,
        paragraph=quote.paragraph_index,
        start=quote.char_start,
        end=quote.char_end,
    )


def sample_articles(
    scored: Sequence[tuple[DiscoveredItem, RelevanceResult]],
    rng: random.Random,
    *,
    relevant: int = 20,
    near: int = 10,
    far: int = 10,
) -> Sample[ArticleItem]:
    """Listed articles: kept by the rules, refused with some score, refused with none.

    Near misses are sampled on their own because that is where a wrong refusal
    would be; among articles that matched no rule at all it would be rare.
    """
    ordered = sorted(scored, key=lambda pair: pair[0].url)
    pools = {
        "relevant": [p for p in ordered if p[1].relevant],
        "near_miss": [p for p in ordered if not p[1].relevant and p[1].score > 0],
        "no_match": [p for p in ordered if not p[1].relevant and p[1].score <= 0],
    }
    wanted = {"relevant": relevant, "near_miss": near, "no_match": far}
    # A group that is too small is made up from the other refused group.
    short = max(0, near - len(pools["near_miss"]))
    wanted["no_match"] += short
    items: list[ArticleItem] = []
    groups: dict[str, tuple[int, int]] = {}
    for name, pool in pools.items():
        taken = _take(rng, pool, wanted[name])
        groups[name] = (len(pool), len(taken))
        items += [
            ArticleItem(
                id="-",
                url=item.url,
                title=item.title,
                discovered_via=item.discovered_via,
                listed=item.listed_at.date() if item.listed_at else None,
            )
            for item, _ in taken
        ]
    return _finish(rng, "A", items, groups)


def sample_passages(
    session: Session, rng: random.Random, *, articles: int = 12
) -> Sample[PassageItem]:
    """Every candidate of a few random articles, selected and refused alike."""
    judged = sorted(
        session.scalars(
            select(QuoteCandidate.article_id)
            .where(QuoteCandidate.selection.is_not(None))
            .distinct()
        )
    )
    chosen = _take(rng, judged, articles)
    rows = session.execute(
        select(QuoteCandidate, Article.canonical_url)
        .join(Article, Article.id == QuoteCandidate.article_id)
        .where(QuoteCandidate.article_id.in_(chosen))
        .order_by(
            QuoteCandidate.article_id, QuoteCandidate.paragraph_index, QuoteCandidate.char_start
        )
    ).all()
    items = [
        PassageItem(
            id="-",
            span=Span(
                article_url=url, paragraph=c.paragraph_index, start=c.char_start, end=c.char_end
            ),
        )
        for c, url in rows
    ]
    # Not shuffled: an article's passages are read together, in article order.
    for number, item in enumerate(items, start=1):
        item.id = f"P{number:03d}"
    return Sample(items, {"articles": (len(judged), len(chosen))})


def sample_obsolescence(
    session: Session, rng: random.Random, *, yes: int = 20, no: int = 40
) -> Sample[PairItem]:
    """Pairs the judge called superseded, and the closest pairs it did not.

    The closest refusals are the hard ones: a pair far apart is rarely an update.
    """
    checks = list(
        session.scalars(
            select(ObsolescenceCheck)
            .where(ObsolescenceCheck.verdict.is_not(None))
            .order_by(ObsolescenceCheck.distance, ObsolescenceCheck.id)
        )
    )
    said_yes = [c for c in checks if c.verdict]
    said_no = [c for c in checks if not c.verdict]
    taken_yes = _take(rng, sorted(said_yes, key=lambda c: c.id), yes)
    taken_no = said_no[:no]
    items = [_pair(session, c.quote_id, c.newer_id) for c in [*taken_yes, *taken_no]]
    groups = {
        "judged_superseded": (len(said_yes), len(taken_yes)),
        "judged_current_closest": (len(said_no), len(taken_no)),
    }
    return _finish(rng, "O", items, groups)


def sample_duplicates(
    session: Session, rng: random.Random, *, text: int = 10, total: int = 40
) -> Sample[PairItem]:
    """Pairs joined by the judge, pairs joined by the text rule, pairs kept apart."""
    checks = list(
        session.scalars(
            select(DuplicateCheck)
            .where(DuplicateCheck.verdict.is_not(None))
            .order_by(DuplicateCheck.id)
        )
    )
    said_yes = [(c.candidate_id, c.quote_id) for c in checks if c.verdict]
    said_no = [(c.candidate_id, c.quote_id) for c in checks if not c.verdict]
    by_text = [
        (kept, later)
        for later, kept in session.execute(
            select(Quote.id, Quote.duplicate_of_id)
            .where(Quote.duplicate_method == "text")
            .order_by(Quote.id)
        )
        if kept is not None
    ]
    taken_text = _take(rng, by_text, text)
    taken_no = _take(rng, said_no, max(0, total - len(said_yes) - len(taken_text)))
    items = [_pair(session, a, b) for a, b in [*said_yes, *taken_text, *taken_no]]
    groups = {
        "judged_same": (len(said_yes), len(said_yes)),
        "same_by_text_rule": (len(by_text), len(taken_text)),
        "judged_different": (len(said_no), len(taken_no)),
    }
    return _finish(rng, "D", items, groups)


def _pair(session: Session, first_id: int, second_id: int) -> PairItem:
    first, second = session.get_one(Quote, first_id), session.get_one(Quote, second_id)
    return PairItem(id="-", first=span_of(first), second=span_of(second))


def write_sample(gold_dir: Path, name: str, sample: Sample[Any], *, seed: int) -> Path:
    """Write a new gold file; never overwrite one, since it may hold hours of labels."""
    path = gold_dir / name
    if path.exists():
        raise GoldError(f"{name} already exists; delete it yourself to draw a new sample")
    gold_dir.mkdir(parents=True, exist_ok=True)
    save(path, sample.items)
    manifest_path = gold_dir / MANIFEST
    manifest: dict[str, Any] = (
        json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    )
    manifest[name] = {
        "seed": seed,
        "items": len(sample.items),
        "groups": {
            group: {"population": size, "sampled": taken}
            for group, (size, taken) in sample.groups.items()
        },
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return path
