"""Rebuilding the report of a past day from stored data."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from quotes.db.models import Base, QuoteStatus, Report
from quotes.pipeline.report import (
    build_report,
    load_quotes,
    load_quotes_as_of,
    previous_report,
    window,
)
from tests.test_dedup import DAY, World

TEXTS = [f"A distinct remark number {n} about the war" for n in range(6)]
PAST = (DAY + timedelta(days=2)).date()  # the day being rebuilt
NOW = DAY + timedelta(days=10)  # when the rebuild runs


@pytest.fixture
def world() -> Iterator[World]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield World(s)


def shown(world: World) -> list[int]:
    _, _, start, end = window(PAST)
    return [v.quote_id for v in load_quotes_as_of(world.s, start, end)]


def test_only_quotes_published_by_that_day_are_shown(world: World) -> None:
    early = world.quote("a", "Marco Rubio", 0, text=TEXTS[0])
    world.quote("b", "Kaja Kallas", 90, day=5, text=TEXTS[1])  # published after the day
    assert shown(world) == [early.id]


def test_a_quote_is_superseded_only_once_the_newer_one_was_published(world: World) -> None:
    older = world.quote("a", "Kyiv", 0, text=TEXTS[0])
    by_then = world.quote("b", "Kyiv", 5, day=1, text=TEXTS[1])
    still_current = world.quote("c", "Moscow", 90, text=TEXTS[2])
    later = world.quote("d", "Moscow", 95, day=6, text=TEXTS[3])
    older.superseded_by_id, still_current.superseded_by_id = by_then.id, later.id
    world.s.flush()
    assert shown(world) == [by_then.id, still_current.id]


def test_a_duplicate_is_shown_until_its_kept_quote_was_published(world: World) -> None:
    first = world.quote("a", "Mark Rutte", 0, text=TEXTS[0])
    second = world.quote("b", "Mark Rutte", 1, day=1, text=TEXTS[0])
    kept_later = world.quote("c", "Mark Rutte", 2, day=6, text=TEXTS[0])  # the direct quote
    first.duplicate_of_id = second.duplicate_of_id = kept_later.id
    world.s.flush()
    _, _, start, end = window(PAST)
    [view] = load_quotes_as_of(world.s, start, end)
    # The earliest stands in for the kept quote; the other is linked under it.
    assert view.quote_id == first.id
    assert view.also_reported == (("Article b", "https://site.test/b"),)


def test_a_duplicate_of_an_already_published_quote_stays_hidden(world: World) -> None:
    kept = world.quote("a", "Mark Rutte", 0, text=TEXTS[0])
    dup = world.quote("b", "Mark Rutte", 1, day=1, text=TEXTS[0])
    dup.duplicate_of_id = kept.id
    world.s.flush()
    _, _, start, end = window(PAST)
    [view] = load_quotes_as_of(world.s, start, end)
    assert view.quote_id == kept.id
    assert view.also_reported == (("Article b", "https://site.test/b"),)


@pytest.mark.parametrize(("withdrawn_on_day", "visible"), [(8, True), (1, False)])
def test_a_quote_withdrawn_later_was_still_shown(
    world: World, withdrawn_on_day: int, visible: bool
) -> None:
    quote = world.quote("a", "Marco Rubio", 0, text=TEXTS[0])
    quote.status = QuoteStatus.withdrawn
    at = DAY + timedelta(days=withdrawn_on_day)
    quote.verification = {"reverify": {"ok": False, "at": at.isoformat()}}
    world.s.flush()
    assert shown(world) == ([quote.id] if visible else [])


def test_a_quote_withdrawn_without_a_date_is_never_shown(world: World) -> None:
    quote = world.quote("a", "Marco Rubio", 0, text=TEXTS[0])
    quote.status = QuoteStatus.withdrawn
    world.s.flush()
    assert shown(world) == []


def test_as_of_today_agrees_with_the_daily_report(world: World) -> None:
    kept = world.quote("a", "Mark Rutte", 0, text=TEXTS[0])
    dup = world.quote("b", "Mark Rutte", 1, day=1, text=TEXTS[0])
    older = world.quote("c", "Kyiv", 90, text=TEXTS[1])
    newer = world.quote("d", "Kyiv", 95, day=2, text=TEXTS[2])
    dup.duplicate_of_id, older.superseded_by_id = kept.id, newer.id
    world.s.flush()
    _, _, start, end = window(PAST)
    assert load_quotes_as_of(world.s, start, end) == load_quotes(world.s, start, end)


# ------------------------------------------------------------------ build ---


def rebuild(world: World, tmp_path: Path, now_offset: int = 0) -> tuple[Report, bytes]:
    report = build_report(
        world.s,
        reports_dir=tmp_path,
        run_id=world.run.id,
        now=NOW + timedelta(hours=now_offset),
        as_of=PAST,
    )
    return report, (tmp_path / report.md_path).read_bytes()


def test_rebuilding_a_day_twice_gives_the_same_bytes(world: World, tmp_path: Path) -> None:
    world.quote("a", "Marco Rubio", 0, text=TEXTS[0])
    world.quote("b", "Kaja Kallas", 90, day=1, text=TEXTS[1])
    first, first_bytes = rebuild(world, tmp_path)
    second, second_bytes = rebuild(world, tmp_path, now_offset=5)  # hours later
    assert first_bytes == second_bytes and first.sha256 == second.sha256
    assert first.quote_ids == second.quote_ids


def test_a_rebuilt_report_is_labelled_and_kept_apart(world: World, tmp_path: Path) -> None:
    world.quote("a", "Marco Rubio", 0, text=TEXTS[0])
    daily = build_report(world.s, reports_dir=tmp_path, run_id=world.run.id, now=DAY)
    daily_bytes = (tmp_path / daily.md_path).read_bytes()

    report, data = rebuild(world, tmp_path)
    text = data.decode("utf-8")

    assert (report.kind, report.md_path) == ("rebuild", "rebuilt/2026-12-03.md")
    assert "_Rebuilt for 03 Dec 2026 from stored data · " in text and "Generated" not in text
    assert "follow the stored decisions" in text
    assert "Since the report" not in text and "Not shown" not in text
    # The daily report of another day is untouched, and still the one "yesterday" means.
    assert (daily.kind, daily.md_path) == ("daily", "2026-12-01.md")
    assert (tmp_path / daily.md_path).read_bytes() == daily_bytes
    assert previous_report(world.s, NOW.date()) == daily
    kinds = [r.kind for r in world.s.scalars(select(Report).order_by(Report.id))]
    assert kinds == ["daily", "rebuild"]
