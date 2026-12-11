"""Metrics on a stratified sample, and reading the system's decisions back."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from quotes.db.models import Base, DuplicateCheck, ObsolescenceCheck
from quotes.discovery.relevance import default_scorer
from quotes.evaluation.gold import ArticleItem, GoldError, PairItem, lock, save
from quotes.evaluation.measure import (
    article_decisions,
    as_markdown,
    duplicate_decisions,
    measure,
    obsolescence_decisions,
)
from quotes.evaluation.metrics import (
    Stratum,
    evaluate,
    raw_counts,
    weighted_bounds,
    weighted_counts,
    wilson,
)
from quotes.evaluation.sample import MANIFEST, span_of
from tests.test_dedup import World

BBC = "https://www.bbc.co.uk/news/articles/"
YES_YES, YES_NO, NO_YES, NO_NO = (True, True), (True, False), (False, True), (False, False)


# ---------------------------------------------------------------- metrics ---


def test_wilson_matches_the_textbook_value() -> None:
    low, high = wilson(8, 10) or (0, 0)
    assert round(low, 3) == 0.490 and round(high, 3) == 0.943
    assert wilson(0, 0) is None
    zero_low, zero_high = wilson(0, 16) or (1, 1)
    assert zero_low == 0.0 and 0.19 < zero_high < 0.20


def test_weighting_scales_each_group_by_its_real_size() -> None:
    # The system said yes to 10 real items (all sampled, 8 right) and no to
    # 100 real items, of which 10 were sampled and 1 was a miss.
    strata = [
        Stratum("said_yes", 10, (YES_YES,) * 8 + (YES_NO,) * 2),
        Stratum("said_no", 100, (NO_YES,) + (NO_NO,) * 9),
    ]
    raw, weighted = raw_counts(strata), weighted_counts(strata)
    assert (raw.tp, raw.fp, raw.fn) == (8, 2, 1)
    assert raw.recall == pytest.approx(8 / 9)
    assert (weighted.tp, weighted.fn) == (8, 10)  # one miss in ten stands for ten
    assert weighted.recall == pytest.approx(8 / 18)
    assert weighted.precision == pytest.approx(0.8)


def test_census_group_has_no_sampling_error() -> None:
    bounds = weighted_bounds([Stratum("all", 4, (YES_YES, YES_YES, YES_NO, NO_NO))])
    assert bounds["precision"] == pytest.approx((2 / 3, 2 / 3))
    assert bounds["recall"] == pytest.approx((1.0, 1.0))


def test_no_miss_in_a_small_draw_is_not_proof_of_none() -> None:
    strata = [
        Stratum("relevant", 20, (YES_YES,) * 20),
        Stratum("refused", 374, (NO_NO,) * 16),
    ]
    result = evaluate("articles", strata)
    assert result.weighted.recall == 1.0
    recall = result.weighted_ci["recall"]
    assert recall is not None and recall[0] < 0.3 and recall[1] == 1.0


def test_a_group_the_system_refused_cannot_hold_false_yeses() -> None:
    strata = [
        Stratum("relevant", 29, (YES_YES,) * 16 + (YES_NO,) * 4),
        Stratum("refused", 374, (NO_NO,) * 16),
    ]
    precision = weighted_bounds(strata)["precision"]
    assert precision == pytest.approx(wilson(16, 20))


# ------------------------------------------------------ system decisions ---


@pytest.fixture
def world() -> Iterator[World]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield World(s)


def test_article_decisions_put_items_back_in_their_groups() -> None:
    items = [
        ArticleItem(
            id="A1",
            url="https://www.bbc.co.uk/news/articles/x",
            title="Ukraine war: Russia strikes Kyiv",
        ),
        ArticleItem(
            id="A2", url="https://www.bbc.co.uk/news/articles/y", title="Cantona moved to tears"
        ),
    ]
    decided = article_decisions(items, default_scorer())
    assert [(group, system) for group, system, _ in decided] == [
        ("relevant", True),
        ("no_match", False),
    ]


def test_obsolescence_decision_is_the_recorded_verdict(world: World) -> None:
    older = world.quote("a", "Zelensky", 0, day=0, text="600,000 are without power")
    newer = world.quote("b", "Zelensky", 0, day=2, text="Tens of thousands still without power")
    other = world.quote("c", "Zelensky", 0, day=3, text="Talks will start in Geneva")
    world.s.add_all(
        [
            ObsolescenceCheck(quote_id=older.id, newer_id=newer.id, distance=0.1, verdict=True),
            ObsolescenceCheck(quote_id=older.id, newer_id=other.id, distance=0.2, verdict=False),
        ]
    )
    world.s.flush()
    items = [
        PairItem(id="O1", first=span_of(older), second=span_of(newer)),
        PairItem(id="O2", first=span_of(older), second=span_of(other)),
        PairItem(id="O3", first=span_of(newer), second=span_of(other)),
    ]
    decided = [(g, s) for g, s, _ in obsolescence_decisions(world.s, items)]
    assert decided == [
        ("judged_superseded", True),
        ("judged_current_closest", False),
        ("unknown", None),
    ]


def test_duplicate_decision_reads_the_judge_and_the_text_rule(world: World) -> None:
    a = world.quote("a", "Zelensky", 0, day=0, text="We will not give up any territory")
    b = world.quote("b", "Zelensky", 0, day=1, text="We will not give up any territory at all")
    c = world.quote("c", "Zelensky", 0, day=2, text="We will not give up any territory")
    d = world.quote("d", "Zelensky", 0, day=3, text="The talks were constructive")
    c.duplicate_of_id, c.duplicate_method = a.id, "text"
    world.s.add_all(
        [
            # Stored the other way round: the pair is matched in either order.
            DuplicateCheck(quote_id=b.id, candidate_id=a.id, distance=0.1, verdict=True),
            DuplicateCheck(quote_id=d.id, candidate_id=a.id, distance=0.3, verdict=False),
        ]
    )
    world.s.flush()
    items = [
        PairItem(id="D1", first=span_of(a), second=span_of(b)),
        PairItem(id="D2", first=span_of(a), second=span_of(c)),
        PairItem(id="D3", first=span_of(a), second=span_of(d)),
        PairItem(id="D4", first=span_of(b), second=span_of(d)),
    ]
    decided = [(g, s) for g, s, _ in duplicate_decisions(world.s, items)]
    assert decided == [
        ("judged_same", True),
        ("same_by_text_rule", True),
        ("judged_different", False),
        ("unknown", None),
    ]


# ---------------------------------------------------------------- measure ---


def _gold(tmp_path: Path, world: World) -> None:
    a = world.quote("a", "Zelensky", 0, day=0, text="600,000 are without power")
    b = world.quote("b", "Zelensky", 0, day=2, text="Tens of thousands still without power")
    world.s.add(ObsolescenceCheck(quote_id=a.id, newer_id=b.id, distance=0.1, verdict=True))
    world.s.flush()
    pair = PairItem(
        id="O1", first=span_of(a), second=span_of(b), human=True, model=True, final=True
    )
    save(tmp_path / "obsolescence.jsonl", [pair])
    manifest = {
        "obsolescence.jsonl": {
            "groups": {
                "judged_superseded": {"population": 1, "sampled": 1},
                "judged_current_closest": {"population": 5, "sampled": 0},
            }
        }
    }
    (tmp_path / MANIFEST).write_text(json.dumps(manifest))


def test_measure_refuses_an_unlocked_or_changed_gold_set(world: World, tmp_path: Path) -> None:
    _gold(tmp_path, world)
    with pytest.raises(GoldError, match="not locked"):
        measure(world.s, tmp_path, default_scorer())
    lock(tmp_path)
    (tmp_path / "obsolescence.jsonl").write_text("")
    with pytest.raises(GoldError, match="changed after"):
        measure(world.s, tmp_path, default_scorer())


def test_measure_reports_and_checks_groups(world: World, tmp_path: Path) -> None:
    _gold(tmp_path, world)
    lock(tmp_path)
    measured = measure(world.s, tmp_path, default_scorer())
    obsolete = measured["obsolescence"]
    assert obsolete.result.raw.tp == 1 and obsolete.result.raw.precision == 1.0
    assert obsolete.groups_match
    report = as_markdown(measured, day=date(2026, 12, 11), commit="abc")
    assert "| obsolescence | 1 | 100%" in report
    assert "Warning" not in report
