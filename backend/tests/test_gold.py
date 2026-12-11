"""The gold set files: strict to read, and locked once complete."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from quotes.evaluation.gold import (
    ArticleItem,
    GoldError,
    PairItem,
    PassageItem,
    Span,
    check_lock,
    load,
    lock,
    save,
)

SPAN = Span(article_url="https://site.test/a", paragraph=2, start=0, end=40)


def article(n: int, **labels: bool | None) -> ArticleItem:
    return ArticleItem(id=f"A{n}", url=f"https://site.test/{n}", title=f"Title {n}", **labels)


def test_items_survive_a_round_trip(tmp_path: Path) -> None:
    items = [article(1, human=True, model=True, final=True), article(2)]
    save(tmp_path / "articles.jsonl", items)
    assert load(tmp_path / "articles.jsonl", ArticleItem) == items


def test_a_passage_added_by_the_labeller_is_marked(tmp_path: Path) -> None:
    missed = PassageItem(id="P1", span=SPAN, found_by_code=False, human=True)
    save(tmp_path / "passages.jsonl", [missed])
    [back] = load(tmp_path / "passages.jsonl", PassageItem)
    assert back.found_by_code is False and back.span == SPAN


def test_final_needs_both_labels() -> None:
    with pytest.raises(ValueError, match="before both labellers"):
        article(1, human=True, final=True)


def test_final_cannot_overrule_an_agreement() -> None:
    with pytest.raises(ValueError, match="both labellers gave"):
        article(1, human=True, model=True, final=False)


def test_a_disagreement_is_settled_either_way() -> None:
    item = article(1, human=True, model=False, final=False)
    assert item.disputed and item.final is False
    assert not article(2, human=True, model=True).disputed


def test_an_empty_span_is_refused() -> None:
    with pytest.raises(ValueError, match="end after it starts"):
        Span(article_url="https://site.test/a", paragraph=0, start=10, end=10)


def test_a_bad_line_is_reported_with_its_number(tmp_path: Path) -> None:
    path = tmp_path / "articles.jsonl"
    good = article(1).model_dump_json()
    path.write_text(good + "\n\n" + json.dumps({"id": "A2", "surprise": 1}) + "\n")
    with pytest.raises(GoldError, match=r"articles\.jsonl line 3"):
        load(path, ArticleItem)


def test_duplicate_ids_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "articles.jsonl"
    path.write_text((article(1).model_dump_json() + "\n") * 2)
    with pytest.raises(GoldError, match="duplicate id A1"):
        load(path, ArticleItem)


def test_an_incomplete_file_cannot_be_locked(tmp_path: Path) -> None:
    save(tmp_path / "articles.jsonl", [article(1, human=True, model=True, final=True), article(2)])
    with pytest.raises(GoldError, match="not every item has a final answer"):
        lock(tmp_path)


def test_a_locked_file_that_changes_is_noticed(tmp_path: Path) -> None:
    with pytest.raises(GoldError, match="not locked yet"):
        check_lock(tmp_path)
    pair = PairItem(id="O1", first=SPAN, second=SPAN, human=True, model=False, final=True)
    save(tmp_path / "obsolescence.jsonl", [pair])
    hashes = lock(tmp_path)
    assert check_lock(tmp_path) == hashes and list(hashes) == ["obsolescence.jsonl"]

    pair.final = False
    save(tmp_path / "obsolescence.jsonl", [pair])
    with pytest.raises(GoldError, match="changed after the gold set was locked"):
        check_lock(tmp_path)
