"""The duplicate judge: the LLM answers "same statement?" for pairs code found."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from quotes.claims.dedup import group_pending, reset_grouping
from quotes.claims.judge import judge_pending, response_schema
from quotes.db.models import Base, Claim, DuplicateCheck, Quote
from tests.fakes import fake_llm, sent_calls
from tests.test_dedup import LIMITS, MODEL, World

TRUMP_1 = "Zelensky doesn't know what he's talking about"
TRUMP_2 = "It is time for Ukraine to get a new president"
TRUMP_3 = "Ukraine needs elections and a new president soon"


@pytest.fixture
def world() -> Iterator[World]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield World(s)


def verdict(pair: str, same: bool) -> dict[str, Any]:
    return {"pair_id": pair, "same_statement": same, "reason": "test"}


def judge(world: World, replies: list[dict[str, Any]]) -> dict[str, Any]:
    llm = fake_llm(replies)
    stats = judge_pending(world.s, llm, model="claude-haiku-5-5", run_id=None).as_dict()
    stats["sent"] = sent_calls(llm)
    return stats


def test_schema_only_allows_this_batchs_pair_ids() -> None:
    item = response_schema(["P1", "P2"])["properties"]["verdicts"]["items"]
    assert item["properties"]["pair_id"]["enum"] == ["P1", "P2"]
    assert item["additionalProperties"] is False


def test_a_yes_makes_the_later_quote_a_duplicate(world: World) -> None:
    first = world.quote("a", "Donald Trump", 0, text=TRUMP_1)
    later = world.quote("b", "Donald Trump", 5, day=1, text=TRUMP_2)
    group_pending(world.s, model=MODEL, thresholds=LIMITS)

    stats = judge(world, [{"verdicts": [verdict("P1", True)]}])

    assert later.duplicate_of_id == first.id
    check = world.s.scalars(select(DuplicateCheck)).one()
    assert check.verdict is True and check.llm_call_id is not None
    assert stats["duplicates"] == 1
    user = stats["sent"][0]["messages"][0]["content"]
    assert TRUMP_1 in user and TRUMP_2 in user and "Donald Trump" in user


def test_a_no_keeps_both_quotes(world: World) -> None:
    world.quote("a", "Donald Trump", 0, text=TRUMP_1)
    later = world.quote("b", "Donald Trump", 5, day=1, text=TRUMP_2)
    group_pending(world.s, model=MODEL, thresholds=LIMITS)
    stats = judge(world, [{"verdicts": [verdict("P1", False)]}])
    assert later.duplicate_of_id is None and stats["duplicates"] == 0


def test_judged_pairs_are_never_sent_again(world: World) -> None:
    world.quote("a", "Donald Trump", 0, text=TRUMP_1)
    world.quote("b", "Donald Trump", 5, day=1, text=TRUMP_2)
    group_pending(world.s, model=MODEL, thresholds=LIMITS)
    judge(world, [{"verdicts": [verdict("P1", False)]}])
    assert judge(world, [])["sent"] == []


def test_a_missing_verdict_stays_pending(world: World) -> None:
    world.quote("a", "Donald Trump", 0, text=TRUMP_1)
    world.quote("b", "Donald Trump", 5, day=1, text=TRUMP_2)
    group_pending(world.s, model=MODEL, thresholds=LIMITS)
    stats = judge(world, [{"verdicts": []}])
    assert stats["missing"] == 1
    assert world.s.scalars(select(DuplicateCheck)).one().verdict is None


def test_duplicates_always_point_to_a_kept_quote(world: World) -> None:
    root = world.quote("a", "Donald Trump", 0, text=TRUMP_1)
    middle = world.quote("b", "Donald Trump", 3, day=1, text=TRUMP_2)
    last = world.quote("c", "Donald Trump", 4, day=2, text=TRUMP_3)
    group_pending(world.s, model=MODEL, thresholds=LIMITS)
    pairs = list(world.s.scalars(select(DuplicateCheck).order_by(DuplicateCheck.id)))
    # middle~root, last~middle (nearest), last~root
    yes = {(c.quote_id, c.candidate_id) for c in pairs}
    assert yes == {(middle.id, root.id), (last.id, middle.id), (last.id, root.id)}

    judge(world, [{"verdicts": [verdict(f"P{n}", True) for n in range(1, len(pairs) + 1)]}])
    # No chains: both point to the root, which is kept.
    assert middle.duplicate_of_id == root.id and last.duplicate_of_id == root.id
    assert root.duplicate_of_id is None


def test_reset_clears_grouping_and_pending_reviews(world: World) -> None:
    world.quote("a", "Donald Trump", 0, text=TRUMP_1)
    later = world.quote("b", "Donald Trump", 5, day=1, text=TRUMP_2)
    group_pending(world.s, model=MODEL, thresholds=LIMITS)
    judge(world, [{"verdicts": [verdict("P1", True)]}])

    stats = reset_grouping(world.s)

    assert later.duplicate_of_id is None
    assert all(c.cluster_id is None for c in world.s.scalars(select(Claim)))
    assert world.s.scalars(select(DuplicateCheck)).all() == []
    assert stats == {"duplicates_cleared": 1, "claims_ungrouped": 2, "checks_removed": 1}
    assert world.s.get(Quote, later.id) is not None  # nothing but the grouping is touched
