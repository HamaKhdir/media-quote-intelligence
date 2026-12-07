"""What changed since the previous day's report, and what the window does not show."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from quotes.db.models import Base, QuoteStatus, Report
from quotes.pipeline.report import build_report, previous_report
from quotes.report.render import Changes, QuoteView, render_report
from tests.test_dedup import DAY, World

TEXTS = [f"A distinct remark number {n} about the war" for n in range(8)]


@pytest.fixture
def world() -> Iterator[World]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield World(s)


def report(world: World, tmp_path: Path, day: int, hour: int = 0) -> tuple[Report, str]:
    now = DAY + timedelta(days=day, hours=hour)
    built = build_report(world.s, reports_dir=tmp_path, run_id=world.run.id, now=now)
    return built, (tmp_path / built.md_path).read_text(encoding="utf-8")


def test_the_first_report_has_no_since_line_and_marks_nothing_new(
    world: World, tmp_path: Path
) -> None:
    world.quote("a", "Marco Rubio", 0, text=TEXTS[0])
    _, md = report(world, tmp_path, day=0)
    assert "Since the report" not in md and "**New**" not in md
    assert '_Not shown: 0 duplicates (linked as "Also reported in"), 0 superseded' in md


def test_new_quotes_are_counted_and_marked(world: World, tmp_path: Path) -> None:
    world.quote("a", "Marco Rubio", 0, text=TEXTS[0])
    report(world, tmp_path, day=0)
    world.quote("b", "Kaja Kallas", 90, day=1, text=TEXTS[1])
    _, md = report(world, tmp_path, day=1)
    assert "_Since the report of 01 Dec 2026: 1 new quote, 0 left the 14-day window, " in md
    [new_line] = [line for line in md.splitlines() if "**New**" in line]
    assert TEXTS[1] in new_line and TEXTS[0] not in new_line


def test_every_quote_that_left_has_one_reason(world: World, tmp_path: Path) -> None:
    aged = world.quote("a", "Marco Rubio", 0, day=-13, text=TEXTS[0])  # first day of the window
    overtaken = world.quote("b", "Kaja Kallas", 90, text=TEXTS[1])
    repeat = world.quote("c", "Mark Rutte", 180, text=TEXTS[2])
    retracted = world.quote("d", "Kyiv", 270, text=TEXTS[3])
    kept = world.quote("e", "Moscow", 45, text=TEXTS[4])
    first, _ = report(world, tmp_path, day=0)
    assert set(first.quote_ids) == {aged.id, overtaken.id, repeat.id, retracted.id, kept.id}

    overtaken.superseded_by_id = kept.id
    repeat.duplicate_of_id = kept.id
    retracted.status = QuoteStatus.withdrawn
    world.s.flush()
    second, md = report(world, tmp_path, day=1)

    assert second.quote_ids == [kept.id]
    assert (
        "_Since the report of 01 Dec 2026: 0 new quotes, 1 left the 14-day window, "
        "1 superseded by newer quotes, 1 merged as duplicates, 1 withdrawn._"
    ) in md
    assert '_Not shown: 1 duplicate (linked as "Also reported in"), 1 superseded' in md


def test_a_second_run_on_one_day_still_compares_with_the_day_before(
    world: World, tmp_path: Path
) -> None:
    world.quote("a", "Marco Rubio", 0, text=TEXTS[0])
    yesterday, _ = report(world, tmp_path, day=0)
    world.quote("b", "Kaja Kallas", 90, day=1, text=TEXTS[1])
    report(world, tmp_path, day=1, hour=1)
    _, md = report(world, tmp_path, day=1, hour=5)  # a re-run later the same day
    assert "1 new quote," in md and "**New**" in md
    today = (DAY + timedelta(days=1)).date()
    assert previous_report(world.s, today) is not None
    assert previous_report(world.s, today).id == yesterday.id  # type: ignore[union-attr]
    assert previous_report(world.s, DAY.date()) is None


def test_change_lines_are_rendered_only_when_given() -> None:
    view = QuoteView(
        quote_id=1,
        text=TEXTS[0],
        speaker="Marco Rubio",
        speaker_role=None,
        source_name="Test News",
        publication=None,
        published_at=DAY,
        article_title="Article a",
        article_url="https://site.test/a",
        topic_tags=("war_intensity",),
    )
    kwargs = {"period_start": DAY.date(), "period_end": DAY.date(), "generated_at": DAY}
    assert "Not shown" not in render_report([view], **kwargs)  # type: ignore[arg-type]
    changes = Changes(previous_day=date(2026, 11, 30), new=2, left_window=3, hidden_duplicates=4)
    md = render_report([view], changes=changes, **kwargs)  # type: ignore[arg-type]
    assert (
        "_Since the report of 30 Nov 2026: 2 new quotes, 3 left the 14-day window, "
        "0 superseded by newer quotes._"
    ) in md
    assert "_Not shown: 4 duplicates" in md
