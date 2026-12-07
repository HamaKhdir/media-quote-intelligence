"""Claim-level grouping: clusters for obsolescence and same-claim duplicates.

Embeddings are hand-made 2-D unit vectors, so every cosine distance in these
tests is known exactly: distance = 1 - cos(angle between the vectors).
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from quotes.claims.dedup import Thresholds, group_pending, near_verbatim, same_speaker
from quotes.db.models import (
    Article,
    Base,
    Claim,
    ClaimType,
    DuplicateCheck,
    Quote,
    QuoteStatus,
    QuoteType,
    Run,
    RunStatus,
    RunType,
    Source,
)
from quotes.pipeline.report import load_quotes
from quotes.report.render import QuoteView, render_report

MODEL = "fake:v1"
LIMITS = Thresholds(duplicate=0.15, cluster=0.30)
DAY = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SAME = "Russia will never win this war against a free and independent Ukraine"


def vec(degrees: float) -> list[float]:
    rad = math.radians(degrees)
    return [math.cos(rad), math.sin(rad)]


class World:
    def __init__(self, session: Session) -> None:
        self.s = session
        self.src = Source(slug="t", name="Test News", base_url="https://site.test")
        self.run = Run(type=RunType.daily, status=RunStatus.running, params={}, stats={})
        session.add_all([self.src, self.run])
        session.flush()
        self.articles: dict[str, Article] = {}

    def article(self, name: str) -> Article:
        if name not in self.articles:
            art = Article(
                source_id=self.src.id,
                canonical_url=f"https://site.test/{name}",
                fetched_url=f"https://site.test/{name}",
                title=f"Article {name}",
                published_at=DAY,
                discovered_via="rss",
                relevance_score=5,
                matched_rules=[],
                http_status=200,
                content_sha256="0" * 64,
                raw_html_path="x",
                text="",
                run_id=self.run.id,
                paragraphs=["p"],
            )
            self.s.add(art)
            self.s.flush()
            self.articles[name] = art
        return self.articles[name]

    def quote(
        self,
        article: str,
        speaker: str | None,
        degrees: float,
        *,
        day: int = 0,
        statement: bool = False,
        model: str = MODEL,
        text: str = SAME,
        claim_type: ClaimType = ClaimType.position,
    ) -> Quote:
        art = self.article(article)
        published = DAY + timedelta(days=day)
        q = Quote(
            text=text,
            source_id=self.src.id,
            source_name="Test News",
            publication_date=published,
            article_title=art.title,
            article_url=art.canonical_url,
            extraction_date=published,
            quote_type=QuoteType.key_statement if statement else QuoteType.direct,
            speaker=speaker,
            paragraph_index=0,
            char_start=0,
            char_end=1,
            topic_tags=["war_intensity"],
            article_id=art.id,
            article_sha256="0" * 64,
            run_id=self.run.id,
            status=QuoteStatus.verified,
            verification={},
        )
        self.s.add(q)
        self.s.flush()
        self.s.add(
            Claim(
                quote_id=q.id,
                subject="s",
                topic_key="war_intensity.x",
                claim_type=claim_type,
                value="v",
                as_of=published,
                embedding=vec(degrees),
                embedding_model=model,
            )
        )
        self.s.flush()
        return q

    def claim(self, quote: Quote) -> Claim:
        return self.s.scalars(select(Claim).where(Claim.quote_id == quote.id)).one()


@pytest.fixture
def world() -> Iterator[World]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield World(s)


def group(world: World) -> dict[str, int]:
    return group_pending(world.s, model=MODEL, thresholds=LIMITS).as_dict()


# --------------------------------------------------------------- speakers ---


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("Marco Rubio", "Marco Rubio", True),
        ("Rubio", "Marco Rubio", True),
        ("marco rubio", "Mr Rubio", True),
        ("Marco Rubio", "Marco Polo", False),
        ("Rubio", "Rubio's spokesman", False),
        (None, "Marco Rubio", False),
        (None, None, False),
    ],
)
def test_speakers_match_on_full_name_or_surname(a: str | None, b: str | None, same: bool) -> None:
    assert same_speaker(a, b) is same
    assert same_speaker(b, a) is same


# ------------------------------------------------------------- duplicates ---


def test_same_speaker_in_two_articles_is_a_duplicate(world: World) -> None:
    first = world.quote("a", "Marco Rubio", 0)
    later = world.quote("b", "Rubio", 5, day=1)  # distance 0.004
    stats = group(world)
    assert later.duplicate_of_id == first.id and first.duplicate_of_id is None
    assert stats["duplicates"] == 1


def test_different_speakers_are_never_duplicates(world: World) -> None:
    world.quote("a", "Marco Rubio", 0)
    other = world.quote("b", "Kaja Kallas", 2, day=1)
    group(world)
    assert other.duplicate_of_id is None


def test_two_quotes_in_one_article_are_not_duplicates(world: World) -> None:
    world.quote("a", "Marco Rubio", 0)
    second = world.quote("a", "Marco Rubio", 2)
    group(world)
    assert second.duplicate_of_id is None  # two things one person said in one article


def test_distance_above_the_threshold_is_not_a_duplicate(world: World) -> None:
    world.quote("a", "Marco Rubio", 0)
    far = world.quote("b", "Marco Rubio", 40, day=1)  # distance 0.234
    group(world)
    assert far.duplicate_of_id is None


def test_a_direct_quote_is_kept_over_a_key_statement(world: World) -> None:
    statement = world.quote("a", "Steve Witkoff", 0, statement=True)
    direct = world.quote("b", "Steve Witkoff", 3, day=1)
    group(world)
    assert statement.duplicate_of_id == direct.id and direct.duplicate_of_id is None


def test_earlier_decisions_are_never_reversed(world: World) -> None:
    statement = world.quote("a", "Steve Witkoff", 0, statement=True)
    group(world)
    direct = world.quote("b", "Steve Witkoff", 3, day=1)
    group(world)
    # The statement was already in a report as the kept quote: it stays kept.
    assert statement.duplicate_of_id is None and direct.duplicate_of_id == statement.id


def test_a_duplicate_points_to_the_nearest_kept_quote(world: World) -> None:
    world.quote("a", "Marco Rubio", 0)
    nearer = world.quote("b", "Marco Rubio", 20, day=1)  # 0.060 from the first
    third = world.quote("c", "Marco Rubio", 22, day=2)  # 0.073 and 0.0006
    group(world)
    assert nearer.duplicate_of_id is not None  # duplicate of the first
    assert third.duplicate_of_id == nearer.duplicate_of_id  # only kept quotes are targets


# ----------------------------------------------------- text rule and review ---


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (  # one is a fragment of the other
            "the only thing worse than the war that currently exists is a war that spreads",
            "The only thing worse than the war that currently exists is a war that spreads "
            "into other countries, is a war that starts to impact other countries,",
            True,
        ),
        (  # small wording differences between two outlets' transcripts
            "Peace will come when Putin is convinced there is a stalemate, that he cannot "
            "advance any further,",
            "Peace will be achieved when Putin will be convinced that there is a stalemate... "
            "that he cannot advance anymore",
            True,
        ),
        (  # two different remarks on one topic
            "Zelensky doesn't know what he's talking about,",
            "time for Ukraine to get a new president",
            False,
        ),
        ("This is unacceptable", "This is unacceptable", False),  # too short to be sure
    ],
)
def test_near_verbatim_text(a: str, b: str, expected: bool) -> None:
    assert near_verbatim(a, b) is expected
    assert near_verbatim(b, a) is expected


def test_close_claims_with_different_words_are_sent_for_review(world: World) -> None:
    first = world.quote(
        "a", "Donald Trump", 0, text="Zelensky doesn't know what he's talking about"
    )
    later = world.quote(
        "b", "Donald Trump", 5, day=1, text="It is time for Ukraine to get a new president"
    )
    stats = group(world)

    assert later.duplicate_of_id is None  # undecided until the review
    check = world.s.scalars(select(DuplicateCheck)).one()
    assert (check.quote_id, check.candidate_id, check.verdict) == (later.id, first.id, None)
    assert check.distance == pytest.approx(1 - math.cos(math.radians(5)))
    assert stats["reviews"] == 1 and stats["duplicates"] == 0


def test_at_most_three_candidates_are_reviewed_per_quote(world: World) -> None:
    remarks = [
        "We will make a deal very soon, believe me",
        "Sanctions on Moscow could be lifted next spring",
        "Kyiv must hold elections before any agreement",
        "Europe should pay far more for its own defence",
        "Both leaders hate each other and that is the problem",
    ]
    for n, remark in enumerate(remarks):
        world.quote(f"a{n}", "Donald Trump", n, text=remark)
    world.quote("z", "Donald Trump", 2.5, day=1, text="a completely different sentence on talks")
    group(world)
    last = world.s.scalars(select(Quote).order_by(Quote.id.desc())).first()
    assert last is not None
    checks = world.s.scalars(select(DuplicateCheck).where(DuplicateCheck.quote_id == last.id))
    assert len(list(checks)) == 3


# --------------------------------------------------------------- clusters ---


def test_clusters_join_the_nearest_claim_or_start_a_new_one(world: World) -> None:
    founder = world.quote("a", "Marco Rubio", 0)
    member = world.quote("b", "Kaja Kallas", 30, day=1)  # 0.134: same matter
    loner = world.quote("c", "Kaja Kallas", 90, day=2)  # 1.0: unrelated
    stats = group(world)
    f, m, lone = (world.claim(q) for q in (founder, member, loner))
    assert f.cluster_id == f.id and m.cluster_id == f.id and lone.cluster_id == lone.id
    assert stats["claims"] == 3 and stats["new_clusters"] == 2


def test_grouping_is_incremental_and_idempotent(world: World) -> None:
    world.quote("a", "Marco Rubio", 0)
    group(world)
    assert group(world) == {"claims": 0, "new_clusters": 0, "duplicates": 0, "reviews": 0}


def test_claims_from_another_embedding_model_are_ignored(world: World) -> None:
    world.quote("a", "Marco Rubio", 0)
    other = world.quote("b", "Marco Rubio", 1, day=1, model="fake:v2")
    group(world)
    assert world.claim(other).cluster_id is None and other.duplicate_of_id is None


def test_an_unknown_model_has_no_silent_threshold(world: World) -> None:
    with pytest.raises(ValueError, match="no grouping thresholds"):
        group_pending(world.s, model="unknown:model")


# ----------------------------------------------------------------- report ---


def test_report_shows_a_duplicate_once_with_its_other_articles(world: World) -> None:
    kept = world.quote("a", "Marco Rubio", 0)
    world.quote("b", "Marco Rubio", 4, day=1)
    world.quote("c", "Marco Rubio", 6, day=2)
    group(world)

    views = load_quotes(world.s, DAY - timedelta(days=1), DAY + timedelta(days=5))
    assert [v.quote_id for v in views] == [kept.id]
    assert views[0].also_reported == (
        ("Article b", "https://site.test/b"),
        ("Article c", "https://site.test/c"),
    )


def test_also_reported_links_are_rendered() -> None:
    view = QuoteView(
        quote_id=1,
        text="We will not be intimidated by anyone at all.",
        speaker="Marco Rubio",
        speaker_role=None,
        source_name="Test News",
        publication=None,
        published_at=DAY,
        article_title="Article a",
        article_url="https://site.test/a",
        topic_tags=("war_intensity",),
        also_reported=(("Article b", "https://site.test/b"),),
    )
    md = render_report([view], period_start=DAY.date(), period_end=DAY.date(), generated_at=DAY)
    assert "Also reported in: [Article b](https://site.test/b)" in md
