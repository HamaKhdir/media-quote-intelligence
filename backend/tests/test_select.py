"""LLM selection with a fake Anthropic client: no network, no cost."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from quotes.db.models import Article, Base, LlmCall, QuoteCandidate, Run, RunStatus, RunType, Source
from quotes.llm.client import BudgetExceeded, LlmClient, LlmError, cost_usd
from quotes.pipeline.candidates import extract_pending
from quotes.select.quotes import response_schema, select_for_article, select_pending

MODEL = "claude-haiku-5-5"
PARAGRAPHS = [
    '"We will defend every metre of our land," said Defence Minister Anna Kovalenko.',
    "Residents gathered in the square on Sunday.",
    '"The weather was lovely and everyone enjoyed the afternoon," a local man said.',
]


class FakeMessages:
    def __init__(self, replies: list[dict[str, Any]], stop_reason: str = "end_turn") -> None:
        self.replies = replies
        self.stop_reason = stop_reason
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        body = self.replies[len(self.calls) - 1]
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            content=[SimpleNamespace(type="text", text=json.dumps(body))],
            usage=SimpleNamespace(
                input_tokens=2_000,
                output_tokens=400,
                cache_read_input_tokens=0,
                cache_creation_input_tokens=0,
            ),
            _request_id="req_test",
        )


def fake_llm(
    replies: list[dict[str, Any]], *, budget: float = 1.0, stop: str = "end_turn"
) -> LlmClient:
    messages = FakeMessages(replies, stop)
    return LlmClient(None, daily_budget_usd=budget, client=SimpleNamespace(messages=messages))  # type: ignore[arg-type]


def decision(cid: str, *, keep: bool, speaker: str | None = None) -> dict[str, Any]:
    return {
        "candidate_id": cid,
        "on_topic": keep,
        "material": keep,
        "self_explanatory": True,
        "speaker": speaker,
        "speaker_role": None,
        "topic_tags": ["war_intensity"] if keep else [],
        "reason": "test",
    }


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        src = Source(slug="t", name="Test News", base_url="https://site.test")
        run = Run(type=RunType.daily, status=RunStatus.running, params={}, stats={})
        s.add_all([src, run])
        s.flush()
        s.add(
            Article(
                source_id=src.id,
                canonical_url="https://site.test/a",
                fetched_url="https://site.test/a",
                title="Kyiv vows to hold the line",
                published_at=datetime(2026, 12, 1, tzinfo=UTC),
                discovered_via="rss",
                relevance_score=5,
                matched_rules=[],
                http_status=200,
                content_sha256="0" * 64,
                raw_html_path="x",
                text="",
                run_id=run.id,
                paragraphs=PARAGRAPHS,
            )
        )
        s.flush()
        extract_pending(s)
        yield s


def article(session: Session) -> Article:
    return session.scalars(select(Article)).one()


def candidates(session: Session) -> list[QuoteCandidate]:
    return list(session.scalars(select(QuoteCandidate).order_by(QuoteCandidate.paragraph_index)))


# ------------------------------------------------------------------ cost ---


def test_cost_uses_haiku_rates() -> None:
    usage = {"input_tokens": 10_000, "output_tokens": 2_000}
    assert cost_usd(MODEL, usage) == pytest.approx(10_000 * 0.10 / 1e6 + 2_000 * 0.50 / 1e6)


def test_cost_switches_to_long_prompt_rates_above_100k() -> None:
    usage = {"input_tokens": 200_000, "output_tokens": 0}
    assert cost_usd(MODEL, usage) == pytest.approx(200_000 * 0.50 / 1_000_000)


def test_unknown_model_has_no_silent_price() -> None:
    with pytest.raises(LlmError, match="no price"):
        cost_usd("some-other-model", {"input_tokens": 1})


# ------------------------------------------------------------- selection ---


def test_schema_only_allows_this_articles_ids() -> None:
    schema = response_schema(["C1", "C2"])
    item = schema["properties"]["decisions"]["items"]
    assert item["properties"]["candidate_id"]["enum"] == ["C1", "C2"]
    assert item["additionalProperties"] is False


def test_decisions_are_mapped_back_by_id(session: Session) -> None:
    llm = fake_llm(
        [
            {
                "decisions": [
                    decision("C1", keep=True, speaker="Anna Kovalenko"),
                    decision("C2", keep=False),
                ]
            }
        ]
    )
    stats = select_for_article(session, llm, article(session), model=MODEL, run_id=None)
    c1, c2 = candidates(session)
    assert c1.selected and not c2.selected
    assert c1.selection is not None and c1.selection["speaker"] == "Anna Kovalenko"
    assert c1.text == "We will defend every metre of our land,"  # text always from code
    assert stats.selected == 1 and stats.llm_calls == 1


def test_prompt_wraps_article_as_data(session: Session) -> None:
    llm = fake_llm([{"decisions": [decision("C1", keep=True), decision("C2", keep=False)]}])
    select_for_article(session, llm, article(session), model=MODEL, run_id=None)
    sent = llm.client.messages.calls[0]  # type: ignore[attr-defined]
    user = sent["messages"][0]["content"]
    assert user.startswith("<article>") and "<candidates>" in user
    assert "C1 | quote | paragraph P0" in user
    assert sent["output_config"]["format"]["type"] == "json_schema"


def test_invented_speaker_is_rejected(session: Session) -> None:
    llm = fake_llm(
        [
            {
                "decisions": [
                    decision("C1", keep=True, speaker="Vladimir Putin"),
                    decision("C2", keep=False),
                ]
            }
        ]
    )
    stats = select_for_article(session, llm, article(session), model=MODEL, run_id=None)
    c1 = candidates(session)[0]
    assert c1.selection is not None
    assert c1.selection["speaker"] is None  # not in the article: discarded
    assert c1.selection["speaker_proposed"] == "Vladimir Putin"  # kept for audit
    assert stats.speakers_rejected == 1


def test_missing_decision_is_recorded_not_guessed(session: Session) -> None:
    llm = fake_llm([{"decisions": [decision("C1", keep=True)]}])
    stats = select_for_article(session, llm, article(session), model=MODEL, run_id=None)
    c2 = candidates(session)[1]
    assert not c2.selected
    assert c2.selection == {"local_id": "C2", "missing": True}
    assert c2.selection_llm_call_id is not None  # judged (by omission), not left pending
    assert stats.missing_decisions == 1


def test_identical_request_is_replayed_without_calling_the_api(session: Session) -> None:
    reply = {"decisions": [decision("C1", keep=True), decision("C2", keep=False)]}
    llm = fake_llm([reply])
    select_for_article(session, llm, article(session), model=MODEL, run_id=None)
    # Simulate a run that stopped after the LLM call but before the decisions
    # were stored: the candidates are unjudged again, the call is recorded.
    for c in candidates(session):
        c.selection_llm_call_id = None
    session.flush()
    again = select_for_article(session, llm, article(session), model=MODEL, run_id=None)
    assert len(llm.client.messages.calls) == 1  # type: ignore[attr-defined]
    assert again.replayed == 1 and again.cost_usd == 0.0


def test_budget_guard_stops_before_spending(session: Session) -> None:
    session.add(
        LlmCall(
            purpose="x",
            model=MODEL,
            prompt_version="v",
            input_sha256="f" * 64,
            cost_usd=0.5,
            created_at=datetime.now(UTC),
        )
    )
    session.flush()
    llm = fake_llm([{"decisions": []}], budget=0.5)
    with pytest.raises(BudgetExceeded):
        select_for_article(session, llm, article(session), model=MODEL, run_id=None)
    assert llm.client.messages.calls == []  # type: ignore[attr-defined]


def test_budget_stops_the_batch_and_leaves_articles_pending(session: Session) -> None:
    llm = fake_llm([{"decisions": []}], budget=0.0)
    stats = select_pending(session, llm, model=MODEL, run_id=None)
    assert stats.failed == {"budget": 1}
    assert all(c.selection_llm_call_id is None for c in candidates(session))


def test_unexpected_stop_reason_is_an_error_but_the_cost_is_recorded(session: Session) -> None:
    llm = fake_llm([{"decisions": []}], stop="max_tokens")
    with pytest.raises(LlmError, match="max_tokens"):
        select_for_article(session, llm, article(session), model=MODEL, run_id=None)
    call = session.scalars(select(LlmCall)).one()
    assert call.cost_usd > 0 and call.response["ok"] is False


def test_only_unjudged_candidates_are_sent_again(session: Session) -> None:
    # S2: statements are added to articles whose quotes were judged in S1.
    first = fake_llm([{"decisions": [decision("C1", keep=True), decision("C2", keep=False)]}])
    select_for_article(session, first, article(session), model=MODEL, run_id=None)
    judged = {c.id: c.selection for c in candidates(session)}

    new = QuoteCandidate(
        article_id=article(session).id,
        paragraph_index=0,
        char_start=0,
        char_end=60,
        text="Officials said the talks would resume in Geneva next week.",
        kind="statement",
        word_count=10,
        extractor_version="s1",
    )
    session.add(new)
    session.flush()
    second = fake_llm([{"decisions": [decision("C1", keep=True)]}])
    stats = select_for_article(session, second, article(session), model=MODEL, run_id=None)

    user = second.client.messages.calls[0]["messages"][0]["content"]  # type: ignore[attr-defined]
    assert "C1 | statement | paragraph P0" in user and "C2" not in user
    assert stats.candidates_judged == 1 and new.selected
    assert {c.id: c.selection for c in candidates(session) if c.id in judged} == judged
