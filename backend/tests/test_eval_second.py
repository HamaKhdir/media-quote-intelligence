"""The second labeller, agreement between labellers, and settling disputes."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from quotes.db.models import Base
from quotes.evaluation.agreement import agreement, cohen_kappa
from quotes.evaluation.gold import LOCK_FILE, ArticleItem, GoldError, Labelled, load, save
from quotes.evaluation.second import (
    GUIDE_FILE,
    REASONS,
    guide_section,
    resolve_task,
    second_label_task,
    settle_agreements,
    system_prompt,
)
from tests.fakes import fake_llm, sent_calls


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def write_articles(gold: Path, humans: list[bool | None]) -> Path:
    path = gold / "articles.jsonl"
    items = [
        ArticleItem(
            id=f"A{n:03d}",
            url=f"https://example.org/{n}",
            title=f"Headline {n}",
            human=human,
            note="HUMAN-NOTE" if n == 1 else "",
        )
        for n, human in enumerate(humans, start=1)
    ]
    save(path, items)
    return path


def reply(*answers: tuple[str, bool]) -> dict[str, object]:
    return {"answers": [{"item_id": i, "reason": f"why {i}", "answer": a} for i, a in answers]}


# ------------------------------------------------------------------ kappa ---


def test_kappa_perfect_chance_and_known_value() -> None:
    assert cohen_kappa([(True, True), (False, False)]) == 1.0
    # Every answer the same on both sides: chance agreement is 1, kappa undefined.
    assert cohen_kappa([(False, False)] * 5) is None
    assert cohen_kappa([]) is None
    # Textbook case: 20 yes/yes, 5 yes/no, 10 no/yes, 15 no/no -> 0.4.
    pairs = [(True, True)] * 20 + [(True, False)] * 5 + [(False, True)] * 10 + [(False, False)] * 15
    kappa = cohen_kappa(pairs)
    assert kappa is not None
    assert round(kappa, 4) == 0.4


def test_agreement_counts_only_items_both_answered() -> None:
    items = [
        Labelled(id="1", human=True, model=True),
        Labelled(id="2", human=True, model=False),
        Labelled(id="3", human=False, model=True),
        Labelled(id="4", human=False, model=None),
    ]
    result = agreement(items)
    assert (result.items, result.agreed, result.disputed) == (3, 1, 2)
    assert (result.human_only_yes, result.model_only_yes) == (1, 1)


def test_settle_agreements_sets_final_only_where_both_agree() -> None:
    items = [
        Labelled(id="1", human=True, model=True),
        Labelled(id="2", human=True, model=False),
        Labelled(id="3", human=False, model=False),
    ]
    assert settle_agreements(items) == 2
    assert [i.final for i in items] == [True, None, False]


# ----------------------------------------------------------------- prompt ---


def test_system_prompt_holds_only_the_task_section_of_the_guide() -> None:
    guide = GUIDE_FILE.read_text(encoding="utf-8")
    prompt = system_prompt("passages", guide)
    assert "## Task 2:" in prompt
    assert "## Task 1:" not in prompt and "## Task 3:" not in prompt
    assert "Known weaknesses" not in prompt
    assert "cannot open the article" in system_prompt("articles", guide)
    assert guide_section(guide, "duplicates").startswith("## Task 4:")


def test_guide_without_the_section_is_refused() -> None:
    with pytest.raises(GoldError, match="Task 3"):
        guide_section("# Guide\n\n## Task 1: x\n", "obsolescence")


# ------------------------------------------------------------- labelling ---


def test_second_labeller_never_sees_human_answers_or_notes(
    session: Session, tmp_path: Path
) -> None:
    path = write_articles(tmp_path, [True, False, True])
    llm = fake_llm([reply(("A001", True), ("A002", True), ("A003", False))])

    stats = second_label_task(session, tmp_path, "articles", llm, model="claude-sonnet-5-5")

    assert (stats.labelled, stats.missing, stats.llm_calls) == (3, 0, 1)
    sent = sent_calls(llm)[0]
    assert sent["model"] == "claude-sonnet-5-5"
    text = sent["system"] + json.dumps(sent["messages"])
    assert "HUMAN-NOTE" not in text and '"human"' not in text
    assert "Headline 2" in text

    items = load(path, ArticleItem)
    assert [i.model for i in items] == [True, True, False]
    # Agreement is final at once; the disputes stay open for the person.
    assert [i.final for i in items] == [True, None, None]
    reasons = json.loads((tmp_path / REASONS).read_text())
    assert reasons["reasons"]["articles"]["A002"] == "why A002"
    assert reasons["model"]["articles"] == "claude-sonnet-5-5"


def test_rerun_is_replayed_for_free(session: Session, tmp_path: Path) -> None:
    write_articles(tmp_path, [True])
    llm = fake_llm([reply(("A001", True))])
    second_label_task(session, tmp_path, "articles", llm, model="claude-sonnet-5-5")
    again = second_label_task(session, tmp_path, "articles", llm, model="claude-sonnet-5-5")
    assert (again.llm_calls, again.replayed, again.cost_usd) == (0, 1, 0.0)
    assert len(sent_calls(llm)) == 1


def test_item_missing_from_the_reply_stays_unlabelled(session: Session, tmp_path: Path) -> None:
    path = write_articles(tmp_path, [True, False])
    llm = fake_llm([reply(("A001", True))])
    stats = second_label_task(session, tmp_path, "articles", llm, model="claude-sonnet-5-5")
    assert stats.missing == 1
    assert [i.model for i in load(path, ArticleItem)] == [True, None]


def test_person_must_label_first(session: Session, tmp_path: Path) -> None:
    write_articles(tmp_path, [True, None])
    with pytest.raises(GoldError, match="no human label"):
        second_label_task(session, tmp_path, "articles", fake_llm([]), model="m")


def test_locked_gold_set_is_not_relabelled(session: Session, tmp_path: Path) -> None:
    write_articles(tmp_path, [True])
    (tmp_path / LOCK_FILE).write_text("{}")
    with pytest.raises(GoldError, match="locked"):
        second_label_task(session, tmp_path, "articles", fake_llm([]), model="m")


def test_budget_stop_keeps_what_was_labelled(session: Session, tmp_path: Path) -> None:
    path = write_articles(tmp_path, [True] * 12)
    first = reply(*[(f"A{n:03d}", True) for n in range(1, 11)])
    # Each fake call costs far more than this budget, so the second batch is refused.
    llm = fake_llm([first], budget=0.001)
    stats = second_label_task(session, tmp_path, "articles", llm, model="claude-sonnet-5-5")
    assert stats.labelled == 10
    assert stats.failed == {"BudgetExceeded": 1}
    assert sum(i.model is not None for i in load(path, ArticleItem)) == 10


# --------------------------------------------------------------- disputes ---


def test_resolve_asks_only_disputes_and_shows_the_reason(session: Session, tmp_path: Path) -> None:
    path = write_articles(tmp_path, [True, False, True])
    llm = fake_llm([reply(("A001", True), ("A002", True), ("A003", False))])
    second_label_task(session, tmp_path, "articles", llm, model="claude-sonnet-5-5")

    queue, shown = ["y", "y read the article"], []
    done = resolve_task(
        session, tmp_path, "articles", ask=lambda _: queue.pop(0), show=shown.append
    )

    assert (done.settled, done.kept_own) == (2, 1)
    assert any("why A002" in line for line in shown)
    assert not any("--- A001" in line for line in shown)
    items = load(path, ArticleItem)
    assert [i.final for i in items] == [True, True, True]
    assert items[2].note == "read the article"
