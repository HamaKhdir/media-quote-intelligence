"""Re-verification: quotes that left their article are withdrawn, carefully."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
import respx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from quotes.db.models import Base, Quote, QuoteStatus, Reverification
from quotes.fetch.http import Fetcher
from quotes.pipeline.report import load_quotes
from quotes.pipeline.reverify import is_suspicious, reverify_window
from tests.test_dedup import DAY, World

ROBOTS = "User-agent: *\nAllow: /\n"
START, END = DAY - timedelta(days=13), DAY + timedelta(days=1)
NOW = DAY + timedelta(hours=6)
ONE = "Russia will not stop at the borders it has reached today"
TWO = "We need air defence missiles now and not next spring"
THREE = "Sanctions on the shadow fleet are finally starting to bite"


def page(*texts: str) -> str:
    body = "".join(f"<p>{t}</p>" for t in texts)
    return f"<html><body><article>{body}</article><script>var x = 1;</script></body></html>"


@pytest.fixture
def world() -> Iterator[World]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield World(s)


@pytest.fixture
def fetcher(tmp_path: Path) -> Iterator[Fetcher]:
    with respx.mock:
        respx.get("https://site.test/robots.txt").respond(200, text=ROBOTS)
        yield Fetcher(user_agent="test", snapshots_dir=tmp_path, per_host_delay_s=0, max_attempts=1)


def reverify(world: World, fetcher: Fetcher) -> dict[str, object]:
    stats = reverify_window(
        world.s, fetcher=fetcher, start=START, end=END, run_id=world.run.id, now=NOW
    )
    return stats.as_dict()


def record(world: World) -> Reverification:
    return world.s.scalars(select(Reverification)).one()


def test_quotes_still_in_the_article_are_confirmed(world: World, fetcher: Fetcher) -> None:
    quote = world.quote("a", "Mark Rutte", 0, text=ONE)
    respx.get("https://site.test/a").respond(200, text=page("An edited intro.", f"He said: {ONE}"))
    stats = reverify(world, fetcher)
    assert quote.status == QuoteStatus.verified and quote.last_verified_at == NOW
    assert (stats["confirmed"], stats["quotes_withdrawn"]) == (1, 0)
    assert record(world).outcome == "confirmed" and record(world).content_sha256


def test_a_quote_removed_from_its_article_is_withdrawn_and_kept(
    world: World, fetcher: Fetcher
) -> None:
    gone = world.quote("a", "Mark Rutte", 0, text=ONE)
    stays = world.quote("a", "Kyiv", 90, text=TWO)
    also = world.quote("a", "Kaja Kallas", 180, text=THREE)
    respx.get("https://site.test/a").respond(200, text=page(TWO, THREE))

    stats = reverify(world, fetcher)

    assert gone.status == QuoteStatus.withdrawn and gone.last_verified_at is None
    assert gone.verification["reverify"]["snapshot"] == record(world).snapshot_path
    assert stays.status == also.status == QuoteStatus.verified
    assert (stats["changed"], stats["quotes_withdrawn"]) == (1, 1)
    assert (record(world).outcome, record(world).quotes_missing) == ("changed", 1)
    assert world.s.get(Quote, gone.id) is not None  # never deleted
    shown = {v.quote_id for v in load_quotes(world.s, START, END)}
    assert shown == {stays.id, also.id}


def test_a_changed_word_withdraws_the_quote(world: World, fetcher: Fetcher) -> None:
    quote = world.quote("a", "Mark Rutte", 0, text=ONE)
    world.quote("a", "Kyiv", 90, text=TWO)
    world.quote("a", "Kaja Kallas", 180, text=THREE)
    edited = ONE.replace("will not stop", "may not stop")
    respx.get("https://site.test/a").respond(200, text=page(edited, TWO, THREE))
    reverify(world, fetcher)
    assert quote.status == QuoteStatus.withdrawn  # no longer word for word in the source


@pytest.mark.parametrize("status", [404, 500])
def test_a_failed_download_withdraws_nothing(world: World, fetcher: Fetcher, status: int) -> None:
    quote = world.quote("a", "Mark Rutte", 0, text=ONE)
    respx.get("https://site.test/a").respond(status)
    stats = reverify(world, fetcher)
    assert quote.status == QuoteStatus.verified and quote.last_verified_at is None
    assert stats["failed"] == {"fetch_error": 1} and record(world).outcome == "failed"


def test_most_quotes_missing_at_once_is_a_bad_page_not_removals(
    world: World, fetcher: Fetcher
) -> None:
    quotes = [world.quote("a", "Mark Rutte", n * 90, text=t) for n, t in enumerate([ONE, TWO])]
    respx.get("https://site.test/a").respond(200, text=page("Please accept cookies to continue."))
    stats = reverify(world, fetcher)
    assert all(q.status == QuoteStatus.verified and q.last_verified_at is None for q in quotes)
    assert (stats["suspicious"], stats["quotes_withdrawn"]) == (1, 0)
    assert (record(world).outcome, record(world).quotes_missing) == ("suspicious", 2)


@pytest.mark.parametrize(
    ("checked", "missing", "expected"),
    [(1, 1, False), (2, 1, False), (2, 2, True), (4, 2, False), (5, 3, True), (10, 1, False)],
)
def test_suspicion_needs_two_missing_and_more_than_half(
    checked: int, missing: int, expected: bool
) -> None:
    assert is_suspicious(checked, missing) is expected


def test_quotes_outside_the_window_are_not_downloaded(world: World, fetcher: Fetcher) -> None:
    world.quote("old", "Mark Rutte", 0, day=-20, text=ONE)
    route = respx.get("https://site.test/old").respond(200, text=page(ONE))
    assert reverify(world, fetcher)["articles"] == 0 and not route.called


def test_an_identical_page_is_not_parsed_again(world: World, fetcher: Fetcher) -> None:
    import hashlib

    quote = world.quote("a", "Mark Rutte", 0, text=ONE)
    html = page("Nothing that contains the quote, but the bytes are the stored ones.")
    world.articles["a"].content_sha256 = hashlib.sha256(html.encode()).hexdigest()
    respx.get("https://site.test/a").respond(200, text=html)
    stats = reverify(world, fetcher)
    assert stats["unchanged"] == 1 and quote.last_verified_at == NOW


# ------------------------------------------------------------ dependants ---


def test_duplicates_of_a_withdrawn_quote_are_shown_again(world: World, fetcher: Fetcher) -> None:
    kept = world.quote("a", "Mark Rutte", 0, day=-2, text=ONE)
    first = world.quote("b", "Mark Rutte", 1, day=-1, text=ONE)
    second = world.quote("c", "Mark Rutte", 2, text=ONE)
    first.duplicate_of_id = second.duplicate_of_id = kept.id
    first.duplicate_method = second.duplicate_method = "text"
    world.s.flush()
    respx.get("https://site.test/a").respond(200, text=page("The quote was removed."))
    respx.get("https://site.test/b").respond(200, text=page(ONE))
    respx.get("https://site.test/c").respond(200, text=page(ONE))

    stats = reverify(world, fetcher)

    assert kept.status == QuoteStatus.withdrawn and stats["released"] == 1
    assert (first.duplicate_of_id, first.duplicate_method) == (None, None)  # the new kept quote
    assert second.duplicate_of_id == first.id
    [view] = load_quotes(world.s, START, END)
    assert view.quote_id == first.id and view.also_reported == (
        ("Article c", "https://site.test/c"),
    )


def test_a_quote_superseded_by_a_withdrawn_quote_is_current_again(
    world: World, fetcher: Fetcher
) -> None:
    older = world.quote("a", "Kyiv", 0, day=-2, text=ONE)
    newer = world.quote("b", "Kyiv", 5, text=TWO)
    older.superseded_by_id = newer.id
    world.s.flush()
    respx.get("https://site.test/a").respond(200, text=page(ONE))
    respx.get("https://site.test/b").respond(200, text=page("The update was retracted."))

    reverify(world, fetcher)

    assert newer.status == QuoteStatus.withdrawn and older.superseded_by_id is None
    assert [v.quote_id for v in load_quotes(world.s, START, END)] == [older.id]
