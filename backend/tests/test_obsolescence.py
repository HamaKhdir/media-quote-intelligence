"""Obsolescence: code pairs each quote with newer, close quotes; the LLM judges."""

from __future__ import annotations

import math
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from quotes.db.models import Base, ClaimType, ObsolescenceCheck, Quote
from quotes.obsolescence.find import MAX_NEWER, find_candidates, on_a_later_day
from quotes.obsolescence.judge import judge_pending, response_schema
from quotes.pipeline.report import load_quotes
from tests.fakes import fake_llm, sent_calls
from tests.test_dedup import DAY, MODEL, World

LIMIT = 0.20  # 30 degrees apart is 0.134; 40 degrees is 0.234
OLD = "At least 600,000 people are without electricity after the strikes"
NEW = "Tens of thousands of people are still without power"


@pytest.fixture
def world() -> Iterator[World]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield World(s)


def find(world: World) -> int:
    return find_candidates(world.s, model=MODEL, max_distance=LIMIT).pairs


def checks(world: World) -> list[ObsolescenceCheck]:
    return list(world.s.scalars(select(ObsolescenceCheck).order_by(ObsolescenceCheck.id)))


def figure(world: World, article: str, degrees: float, day: int, text: str = OLD) -> Quote:
    return world.quote(
        article, "Volodymyr Zelensky", degrees, day=day, text=text, claim_type=ClaimType.figure
    )


def verdict(pair: str, superseded: bool) -> dict[str, Any]:
    return {"pair_id": pair, "reason": "test", "superseded": superseded}


def judge(world: World, replies: list[dict[str, Any]]) -> dict[str, Any]:
    llm = fake_llm(replies)
    stats = judge_pending(world.s, llm, model="claude-haiku-5-5", run_id=None).as_dict()
    stats["sent"] = sent_calls(llm)
    return stats


# ------------------------------------------------------------------- find ---


def test_a_newer_close_quote_becomes_a_candidate(world: World) -> None:
    old = figure(world, "a", 0, day=0)
    new = figure(world, "b", 30, day=5, text=NEW)
    assert find(world) == 1
    [check] = checks(world)
    assert (check.quote_id, check.newer_id, check.verdict) == (old.id, new.id, None)
    assert check.distance == pytest.approx(1 - math.cos(math.radians(30)))


def test_only_quotes_from_a_later_day_can_supersede(world: World) -> None:
    figure(world, "a", 0, day=3)
    later = figure(world, "b", 5, day=3, text=NEW)
    # Published hours later on the same day: that does not tell us which was said last.
    later.publication_date += timedelta(hours=6)
    world.claim(later).as_of += timedelta(hours=6)
    world.s.flush()
    assert find(world) == 0


def test_days_are_london_days() -> None:
    late = datetime(2026, 10, 1, 22, 30, tzinfo=UTC)  # 23:30 on 1 Oct in London (BST)
    assert not on_a_later_day(late, late + timedelta(minutes=20))
    assert on_a_later_day(late, late + timedelta(minutes=40))  # 00:10 on 2 Oct
    assert not on_a_later_day(late + timedelta(days=1), late)


def test_far_quotes_are_not_candidates(world: World) -> None:
    figure(world, "a", 0, day=0)
    figure(world, "b", 40, day=5, text=NEW)
    assert find(world) == 0


def test_an_event_that_happened_cannot_become_obsolete(world: World) -> None:
    world.quote("a", "Kyiv", 0, text="The dam was destroyed", claim_type=ClaimType.event)
    figure(world, "b", 5, day=5, text=NEW)
    assert find(world) == 0


def test_duplicates_are_on_neither_side(world: World) -> None:
    old = figure(world, "a", 0, day=0)
    new = figure(world, "b", 5, day=5, text=NEW)
    hidden_old = figure(world, "c", 1, day=0)
    hidden_new = figure(world, "d", 6, day=6, text=NEW)
    hidden_old.duplicate_of_id, hidden_new.duplicate_of_id = old.id, new.id
    world.s.flush()
    find(world)
    assert [(c.quote_id, c.newer_id) for c in checks(world)] == [(old.id, new.id)]


def test_only_the_nearest_newer_quotes_are_paired_and_only_once(world: World) -> None:
    figure(world, "a", 0, day=0)
    for n in range(MAX_NEWER + 2):
        figure(world, f"b{n}", 2 + n, day=1 + n, text=f"{NEW} {n}")
    find(world)
    first = [c for c in checks(world) if c.quote_id == 1]
    assert len(first) == MAX_NEWER
    assert [c.distance for c in first] == sorted(c.distance for c in first)
    before = len(checks(world))
    assert find(world) > 0  # a later run pairs the next-nearest, never the same pair twice
    assert len({(c.quote_id, c.newer_id) for c in checks(world)}) == len(checks(world)) > before


def test_an_unknown_model_has_no_silent_threshold(world: World) -> None:
    with pytest.raises(ValueError, match="no obsolescence distance"):
        find_candidates(world.s, model="unknown:model")


# ------------------------------------------------------------------ judge ---


def test_schema_only_allows_this_batchs_pair_ids() -> None:
    item = response_schema(["P1", "P2"])["properties"]["verdicts"]["items"]
    assert item["properties"]["pair_id"]["enum"] == ["P1", "P2"]
    assert list(item["properties"]) == ["pair_id", "reason", "superseded"]  # reason first


def test_a_yes_hides_the_older_quote_from_the_report(world: World) -> None:
    old = figure(world, "a", 0, day=0)
    new = figure(world, "b", 30, day=5, text=NEW)
    find(world)

    stats = judge(world, [{"verdicts": [verdict("P1", True)]}])

    assert old.superseded_by_id == new.id and stats["superseded"] == 1
    user = stats["sent"][0]["messages"][0]["content"]
    assert OLD in user and NEW in user and "2026-12-01" in user and "2026-12-06" in user
    views = load_quotes(world.s, DAY - timedelta(days=1), DAY + timedelta(days=9))
    assert [v.quote_id for v in views] == [new.id]


def test_a_no_keeps_the_older_quote(world: World) -> None:
    old = figure(world, "a", 0, day=0)
    figure(world, "b", 30, day=5, text=NEW)
    find(world)
    judge(world, [{"verdicts": [verdict("P1", False)]}])
    assert old.superseded_by_id is None


def test_judged_pairs_are_never_sent_again(world: World) -> None:
    figure(world, "a", 0, day=0)
    figure(world, "b", 30, day=5, text=NEW)
    find(world)
    judge(world, [{"verdicts": [verdict("P1", False)]}])
    assert judge(world, [])["sent"] == []


def test_a_verdict_that_breaks_the_rules_is_refused(world: World) -> None:
    old = figure(world, "a", 0, day=5)
    older = figure(world, "b", 30, day=0, text=NEW)
    # A pair that code would never create: the "newer" quote is in fact older.
    world.s.add(ObsolescenceCheck(quote_id=old.id, newer_id=older.id, distance=0.1))
    world.s.flush()
    stats = judge(world, [{"verdicts": [verdict("P1", True)]}])
    assert old.superseded_by_id is None and stats["refused"] == 1


def test_superseded_stays_superseded(world: World) -> None:
    old = figure(world, "a", 0, day=0)
    new = figure(world, "b", 30, day=5, text=NEW)
    find(world)
    judge(world, [{"verdicts": [verdict("P1", True)]}])
    figure(world, "c", 29, day=7, text="Power has been fully restored everywhere")
    find(world)
    judge(world, [{"verdicts": [verdict("P1", False)]}])
    assert old.superseded_by_id == new.id  # monotonic: earlier reports stay consistent
    assert all(c.quote_id != old.id for c in checks(world) if c.verdict is False)
