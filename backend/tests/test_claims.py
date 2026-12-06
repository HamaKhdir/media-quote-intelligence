"""Claims: one structured claim per verified quote, plus its embedding.

The LLM (faked here) writes the claim fields; code owns the quote IDs, the
as-of date and the topic key format. Embeddings come from a port, faked here.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from quotes.claims.embed import claim_text, embed_pending
from quotes.claims.extract import extract_pending_claims, normalise_key, response_schema
from quotes.db.models import (
    Article,
    Base,
    Claim,
    ClaimType,
    Quote,
    QuoteStatus,
    QuoteType,
    Run,
    RunStatus,
    RunType,
    Source,
)
from tests.fakes import FakeEmbedder, fake_llm, sent_calls

PUBLISHED = datetime(2026, 11, 20, 14, 30, tzinfo=UTC)
TEXTS = [
    "Talks with Russian officials will start in Istanbul next week.",
    "Ukraine shot down 400 drones overnight over the central regions.",
    "This one failed verification and must never reach the claims step.",
]


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        src = Source(slug="t", name="Test News", base_url="https://site.test")
        run = Run(type=RunType.daily, status=RunStatus.running, params={}, stats={})
        s.add_all([src, run])
        s.flush()
        art = Article(
            source_id=src.id,
            canonical_url="https://site.test/a",
            fetched_url="https://site.test/a",
            title="Peace talks to resume",
            published_at=PUBLISHED,
            discovered_via="rss",
            relevance_score=5,
            matched_rules=[],
            http_status=200,
            content_sha256="0" * 64,
            raw_html_path="x",
            text="",
            run_id=run.id,
            paragraphs=list(TEXTS),
        )
        s.add(art)
        s.flush()
        for n, text in enumerate(TEXTS):
            s.add(
                Quote(
                    text=text,
                    source_id=src.id,
                    source_name="Test News",
                    publication_date=PUBLISHED,
                    article_title=art.title,
                    article_url=art.canonical_url,
                    extraction_date=PUBLISHED,
                    quote_type=QuoteType.direct,
                    speaker="Andrii Sybiha",
                    paragraph_index=n,
                    char_start=0,
                    char_end=len(text),
                    topic_tags=[],
                    article_id=art.id,
                    article_sha256=art.content_sha256,
                    run_id=run.id,
                    status=QuoteStatus.rejected if n == 2 else QuoteStatus.verified,
                    verification={},
                )
            )
        s.flush()
        yield s


def claim(qid: str, **overrides: Any) -> dict[str, Any]:
    body = {
        "quote_id": qid,
        "subject": "Russia-Ukraine peace talks",
        "topic": "peace_initiatives",
        "key": "talks status",
        "claim_type": "forecast",
        "value": "to start in Istanbul next week",
    }
    return body | overrides


def claims(session: Session) -> list[Claim]:
    return list(session.scalars(select(Claim).order_by(Claim.quote_id)))


# ------------------------------------------------------------- extraction ---


def test_schema_only_allows_this_articles_quote_ids() -> None:
    item = response_schema(["Q1", "Q2"])["properties"]["claims"]["items"]
    assert item["properties"]["quote_id"]["enum"] == ["Q1", "Q2"]
    assert item["properties"]["claim_type"]["enum"] == [t.value for t in ClaimType]
    assert item["additionalProperties"] is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("talks status", "talks_status"),
        ("  Talks-Status!! ", "talks_status"),
        ("drones_shot_down", "drones_shot_down"),
        ("???", "general"),
    ],
)
def test_keys_are_normalised_by_code(raw: str, expected: str) -> None:
    assert normalise_key(raw) == expected


def test_claims_are_stored_with_a_code_owned_date_and_key(session: Session) -> None:
    llm = fake_llm(
        [
            {
                "claims": [
                    claim("Q1"),
                    claim(
                        "Q2",
                        subject="Russian drone attacks",
                        topic="war_intensity",
                        key="Drones Shot Down",
                        claim_type="figure",
                        value="400 drones shot down overnight",
                    ),
                ]
            }
        ]
    )
    stats = extract_pending_claims(session, llm, model="claude-haiku-5-5", run_id=None)

    first, second = claims(session)
    assert first.topic_key == "peace_initiatives.talks_status"
    assert first.claim_type == ClaimType.forecast
    assert second.topic_key == "war_intensity.drones_shot_down"
    # The date a claim was true on is the article's publication date, never the LLM's.
    assert first.as_of == PUBLISHED and second.as_of == PUBLISHED
    assert first.llm_call_id is not None and first.embedding is None
    assert stats.claims == 2 and stats.llm_calls == 1


def test_only_verified_quotes_are_sent(session: Session) -> None:
    llm = fake_llm([{"claims": [claim("Q1"), claim("Q2")]}])
    extract_pending_claims(session, llm, model="claude-haiku-5-5", run_id=None)

    user = sent_calls(llm)[0]["messages"][0]["content"]
    assert TEXTS[0] in user and TEXTS[1] in user
    assert "failed verification" not in user.split("<quotes>")[1]


def test_quotes_with_a_claim_are_never_sent_again(session: Session) -> None:
    extract_pending_claims(
        session,
        fake_llm([{"claims": [claim("Q1"), claim("Q2")]}]),
        model="claude-haiku-5-5",
        run_id=None,
    )
    again = fake_llm([])
    stats = extract_pending_claims(session, again, model="claude-haiku-5-5", run_id=None)
    assert sent_calls(again) == [] and stats.claims == 0


def test_missing_or_empty_claims_are_skipped(session: Session) -> None:
    llm = fake_llm([{"claims": [claim("Q1", value="   ")]}])
    stats = extract_pending_claims(session, llm, model="claude-haiku-5-5", run_id=None)
    assert claims(session) == []
    assert stats.missing == 1 and stats.empty == 1


def test_duplicate_ids_keep_only_the_first_claim(session: Session) -> None:
    llm = fake_llm([{"claims": [claim("Q1"), claim("Q1", value="something else"), claim("Q2")]}])
    extract_pending_claims(session, llm, model="claude-haiku-5-5", run_id=None)
    assert [c.value for c in claims(session)] == [
        "to start in Istanbul next week",
        "to start in Istanbul next week",
    ]


def test_budget_stop_leaves_quotes_pending(session: Session) -> None:
    llm = fake_llm([], budget=0.0)
    stats = extract_pending_claims(session, llm, model="claude-haiku-5-5", run_id=None)
    assert stats.failed == {"budget": 1} and claims(session) == []


# -------------------------------------------------------------- embedding ---


def _two_claims(session: Session) -> None:
    extract_pending_claims(
        session,
        fake_llm([{"claims": [claim("Q1"), claim("Q2", value="400 drones")]}]),
        model="claude-haiku-5-5",
        run_id=None,
    )


def test_claim_text_is_subject_and_value(session: Session) -> None:
    _two_claims(session)
    assert claim_text(claims(session)[0]) == (
        "Russia-Ukraine peace talks: to start in Istanbul next week"
    )


def test_embeddings_are_stored_with_their_model(session: Session) -> None:
    _two_claims(session)
    embedder = FakeEmbedder()
    stats = embed_pending(session, embedder)

    assert stats.embedded == 2 and len(embedder.batches) == 1
    for c in claims(session):
        assert c.embedding is not None and len(c.embedding) == 3
        assert c.embedding_model == "fake:v1"


def test_embedding_is_idempotent_until_the_model_changes(session: Session) -> None:
    _two_claims(session)
    embed_pending(session, FakeEmbedder())
    assert embed_pending(session, FakeEmbedder()).embedded == 0
    # A different model makes old vectors incomparable, so all are redone.
    assert embed_pending(session, FakeEmbedder("fake:v2")).embedded == 2


def test_re_embedding_clears_the_cluster(session: Session) -> None:
    _two_claims(session)
    embed_pending(session, FakeEmbedder())
    for c in claims(session):
        c.cluster_id = c.id
    embed_pending(session, FakeEmbedder("fake:v2"))
    assert [c.cluster_id for c in claims(session)] == [None, None]
