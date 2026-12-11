"""Drawing the gold sample and labelling it by hand."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from quotes.db.models import Base, DuplicateCheck, ObsolescenceCheck, Quote, QuoteCandidate
from quotes.discovery.relevance import RelevanceResult
from quotes.evaluation.gold import ArticleItem, GoldError, PairItem, PassageItem, load, save
from quotes.evaluation.label import label_task, locate, parse_answer
from quotes.evaluation.sample import (
    MANIFEST,
    generator,
    sample_articles,
    sample_duplicates,
    sample_obsolescence,
    sample_passages,
    span_of,
    write_sample,
)
from quotes.sources.base import DiscoveredItem
from tests.test_dedup import World

PARAGRAPHS = [
    "Russia launched 90 drones overnight, the air force said.",
    '"We will not give up any territory," the president said. "It was a hard night."',
    "The minister said talks would resume in Geneva next week.",
]
REMARK = "We will not give up any territory,"
NIGHT = "It was a hard night."


@pytest.fixture
def world() -> Iterator[World]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield World(s)


def candidate(world: World, name: str, text: str, kind: str = "full") -> QuoteCandidate:
    article = world.article(name)
    article.paragraphs = PARAGRAPHS
    index, start, end = locate(PARAGRAPHS, text) or (0, 0, 0)
    row = QuoteCandidate(
        article_id=article.id,
        paragraph_index=index,
        char_start=start,
        char_end=end,
        text=text,
        kind=kind,
        word_count=len(text.split()),
        speaker_guess="the president",
        extractor_version="t",
        selected=text == REMARK,
        selection={"reason": "SYSTEM-VERDICT"},
    )
    world.s.add(row)
    world.s.flush()
    return row


def quote(world: World, name: str, text: str, *, day: int = 0) -> Quote:
    q = world.quote(name, "Volodymyr Zelensky", 0, day=day, text=text)
    world.article(name).paragraphs = PARAGRAPHS
    q.paragraph_index, q.char_start, q.char_end = locate(PARAGRAPHS, text) or (0, 0, 0)
    world.s.flush()
    return q


def answers(*replies: str) -> tuple[Callable[[str], str], list[str]]:
    queue, shown = list(replies), []

    def ask(prompt: str) -> str:
        shown.append(prompt)
        return queue.pop(0)

    return ask, shown


def discovered(n: int, score: int, relevant: bool) -> tuple[DiscoveredItem, RelevanceResult]:
    item = DiscoveredItem(
        url=f"https://site.test/{score}-{n}",
        title=f"Headline {score}-{n}",
        discovered_via="rss",
        listed_at=datetime(2026, 12, 7, tzinfo=UTC),
    )
    return item, RelevanceResult(score=score, matched_rules=(), relevant=relevant, rules_version=1)


# ----------------------------------------------------------------- sample ---


def listing() -> list[tuple[DiscoveredItem, RelevanceResult]]:
    return (
        [discovered(n, 5, True) for n in range(30)]
        + [discovered(n, 2, False) for n in range(4)]
        + [discovered(n, 0, False) for n in range(50)]
    )


def test_articles_are_drawn_from_three_groups() -> None:
    drawn = sample_articles(listing(), generator(1), relevant=20, near=10, far=10)
    # Only four near misses exist: the missing six come from the other refused group.
    assert drawn.groups == {"relevant": (30, 20), "near_miss": (4, 4), "no_match": (50, 16)}
    assert [i.id for i in drawn.items] == [f"A{n:03d}" for n in range(1, 41)]
    assert all(i.human is None and i.model is None for i in drawn.items)


def test_the_same_seed_gives_the_same_sample() -> None:
    first = sample_articles(listing(), generator(7))
    again = sample_articles(list(reversed(listing())), generator(7))
    other = sample_articles(listing(), generator(8))
    assert first.items == again.items
    assert first.items != other.items


def test_position_does_not_reveal_the_group() -> None:
    drawn = sample_articles(listing(), generator(1))
    kept = ["/5-" in i.url for i in drawn.items]
    assert kept != sorted(kept) and kept != sorted(kept, reverse=True)


def test_passages_are_all_candidates_of_the_chosen_articles(world: World) -> None:
    for name in "abc":
        candidate(world, name, REMARK)
        candidate(world, name, NIGHT)
    drawn = sample_passages(world.s, generator(1), articles=2)
    assert drawn.groups == {"articles": (3, 2)}
    assert len(drawn.items) == 4
    urls = [i.span.article_url for i in drawn.items]
    assert urls == sorted(urls)  # an article's passages stay together
    assert "SYSTEM-VERDICT" not in "".join(i.model_dump_json() for i in drawn.items)


def test_obsolescence_takes_the_closest_refusals(world: World) -> None:
    old = quote(world, "a", REMARK)
    newer = [quote(world, f"n{n}", NIGHT, day=n + 1) for n in range(5)]
    for n, q in enumerate(newer):
        world.s.add(
            ObsolescenceCheck(
                quote_id=old.id, newer_id=q.id, distance=0.01 * (n + 1), verdict=n == 4
            )
        )
    world.s.flush()
    drawn = sample_obsolescence(world.s, generator(1), yes=20, no=2)
    assert drawn.groups == {"judged_superseded": (1, 1), "judged_current_closest": (4, 2)}
    seconds = {i.second.article_url for i in drawn.items}
    assert seconds == {"https://site.test/n0", "https://site.test/n1", "https://site.test/n4"}
    assert all(i.first.article_url == "https://site.test/a" for i in drawn.items)


def test_duplicates_come_from_the_judge_and_the_text_rule(world: World) -> None:
    kept = quote(world, "a", REMARK)
    by_judge, by_text, apart = (quote(world, n, REMARK, day=1) for n in "bcd")
    by_text.duplicate_of_id, by_text.duplicate_method = kept.id, "text"
    world.s.add_all(
        [
            DuplicateCheck(quote_id=by_judge.id, candidate_id=kept.id, distance=0.1, verdict=True),
            DuplicateCheck(quote_id=apart.id, candidate_id=kept.id, distance=0.1, verdict=False),
        ]
    )
    world.s.flush()
    drawn = sample_duplicates(world.s, generator(1))
    assert drawn.groups == {
        "judged_same": (1, 1),
        "same_by_text_rule": (1, 1),
        "judged_different": (1, 1),
    }
    assert {i.second.article_url[-1] for i in drawn.items} == {"b", "c", "d"}


def test_a_sample_never_overwrites_a_gold_file(tmp_path: Path) -> None:
    drawn = sample_articles(listing(), generator(1))
    write_sample(tmp_path, "articles.jsonl", drawn, seed=1)
    manifest = json.loads((tmp_path / MANIFEST).read_text())
    assert manifest["articles.jsonl"]["groups"]["relevant"] == {"population": 30, "sampled": 20}
    assert manifest["articles.jsonl"]["seed"] == 1
    with pytest.raises(GoldError, match="already exists"):
        write_sample(tmp_path, "articles.jsonl", drawn, seed=1)


# ------------------------------------------------------------------ label ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("y", ("y", "")),
        (" N ", ("n", "")),
        ("n: depends on the headline", ("n", "depends on the headline")),
        ("s", ("s", "")),
        ("maybe", ("", "")),
        ("", ("", "")),
        # Pasted from right-to-left text: direction marks and a no-break space.
        ("\u200fn\u00a0fragment", ("n", "fragment")),
        ("\u200ey a note", ("y", "a note")),
    ],
)
def test_answers_are_parsed(raw: str, expected: tuple[str, str]) -> None:
    assert parse_answer(raw) == expected


def article_gold(tmp_path: Path, n: int = 3) -> Path:
    items = [ArticleItem(id=f"A{i}", url=f"https://site.test/{i}", title=f"T{i}") for i in range(n)]
    save(tmp_path / "articles.jsonl", items)
    return tmp_path / "articles.jsonl"


def test_answers_are_saved_one_by_one_and_stopping_keeps_them(world: World, tmp_path: Path) -> None:
    path = article_gold(tmp_path)
    ask, _ = answers("y", "what?", "n unclear headline", "q")
    out: list[str] = []
    done = label_task(world.s, tmp_path, "articles", ask=ask, show=out.append)
    assert (done.answered, done.skipped, done.stopped) == (2, 0, True)
    first, second, third = load(path, ArticleItem)
    assert (first.human, second.human, third.human) == (True, False, None)
    assert second.note == "unclear headline"
    assert any("y = yes" in line for line in out[1:])  # the help after a bad answer


def test_labelling_continues_where_it_stopped(world: World, tmp_path: Path) -> None:
    path = article_gold(tmp_path)
    label_task(world.s, tmp_path, "articles", ask=answers("y", "q")[0], show=lambda _: None)
    out: list[str] = []
    done = label_task(world.s, tmp_path, "articles", ask=answers("s", "n")[0], show=out.append)
    assert (done.answered, done.skipped, done.stopped) == (1, 1, False)
    assert out[0].startswith("1 of 3 already answered")
    assert [i.human for i in load(path, ArticleItem)] == [True, None, False]


def test_only_the_human_label_is_written(world: World, tmp_path: Path) -> None:
    path = article_gold(tmp_path, n=1)
    label_task(world.s, tmp_path, "articles", ask=answers("y")[0], show=lambda _: None)
    [item] = load(path, ArticleItem)
    assert (item.human, item.model, item.final) == (True, None, None)


def test_a_pair_is_shown_with_text_speaker_and_date(world: World, tmp_path: Path) -> None:
    old, new = quote(world, "a", REMARK), quote(world, "b", NIGHT, day=3)
    save(
        tmp_path / "obsolescence.jsonl",
        [PairItem(id="O001", first=span_of(old), second=span_of(new))],
    )
    out: list[str] = []
    label_task(world.s, tmp_path, "obsolescence", ask=answers("n")[0], show=out.append)
    screen = "\n".join(out)
    assert f"OLDER  2026-12-01  Volodymyr Zelensky\n    {REMARK}" in screen
    assert f"NEWER  2026-12-04  Volodymyr Zelensky\n    {NIGHT}" in screen


def passage_gold(world: World, tmp_path: Path) -> Path:
    for name in "ab":
        candidate(world, name, REMARK)
    drawn = sample_passages(world.s, generator(1), articles=2)
    return write_sample(tmp_path, "passages.jsonl", drawn, seed=1)


def test_the_pipelines_verdict_is_never_shown(world: World, tmp_path: Path) -> None:
    passage_gold(world, tmp_path)
    out: list[str] = []
    label_task(world.s, tmp_path, "passages", ask=answers("y", "", "y", "")[0], show=out.append)
    screen = "\n".join(out)
    assert "SYSTEM-VERDICT" not in screen and "selected" not in screen.lower()
    assert f"[[{REMARK}]]" in screen and "Speaker (found by code): the president" in screen


def test_a_missed_passage_is_added_after_its_article(world: World, tmp_path: Path) -> None:
    path = passage_gold(world, tmp_path)
    statement = PARAGRAPHS[2]
    ask, prompts = answers(
        "y",  # the listed passage of article a
        "not in the article at all",  # refused: not found
        f"“{REMARK}”",  # refused: already listed
        statement,  # added
        "",  # nothing more in article a
        "q",  # stop before article b
    )
    out: list[str] = []
    done = label_task(world.s, tmp_path, "passages", ask=ask, show=out.append)

    assert (done.answered, done.added, done.stopped) == (1, 1, True)
    items = load(path, PassageItem)
    added = items[-1]
    assert (added.id, added.found_by_code, added.human) == ("P003", False, True)
    assert (added.span.paragraph, added.span.start, added.span.end) == (2, 0, len(statement))
    assert added.span.article_url == "https://site.test/a"
    screen = "\n".join(out)
    assert "Not found word for word" in screen and "overlaps P001" in screen

    # Article a is not offered for review again; article b still is.
    ask, prompts = answers("n", "")
    label_task(world.s, tmp_path, "passages", ask=ask, show=out.append)
    assert sum("NOT listed" in p for p in prompts) == 1


def test_offsets_count_plain_text_not_the_stored_markdown(world: World, tmp_path: Path) -> None:
    # Paragraphs are stored with Markdown; the pipeline's offsets are on the plain text.
    q = quote(world, "a", REMARK)
    world.article("a").paragraphs = ["x", "**" + PARAGRAPHS[1] + "**"]
    world.s.flush()
    save(tmp_path / "duplicates.jsonl", [PairItem(id="D001", first=span_of(q), second=span_of(q))])
    out: list[str] = []
    label_task(world.s, tmp_path, "duplicates", ask=answers("y")[0], show=out.append)
    assert f"\n    {REMARK}\n" in "\n".join(out)


def test_unknown_task_and_missing_file_are_refused(world: World, tmp_path: Path) -> None:
    with pytest.raises(GoldError, match="unknown task"):
        label_task(world.s, tmp_path, "weather", ask=input, show=print)
    with pytest.raises(GoldError, match="draw the sample first"):
        label_task(world.s, tmp_path, "duplicates", ask=input, show=print)
