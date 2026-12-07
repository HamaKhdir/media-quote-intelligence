"""Section summaries: the LLM writes them, code decides whether they are printed."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from quotes.db.models import Base, SectionSummary
from quotes.pipeline.report import build_report
from quotes.report.render import QuoteView, group_by_section, render_report
from quotes.report.summarise import (
    MAX_ATTEMPTS,
    Faithfulness,
    build_user_message,
    check_schema,
    check_summary,
    explain,
    response_schema,
    summarise_sections,
    unfaithful_claims,
)
from tests.fakes import fake_llm, sent_calls
from tests.test_dedup import DAY, World

SECTION = "War Intensity & Battlefield"
MODEL = "claude-haiku-5-5"
GOOD = "Kyiv and Zelensky report that Russian strikes cut power to 600,000 people."


def view(n: int, text: str, speaker: str = "Volodymyr Zelensky", **changes: Any) -> QuoteView:
    base = QuoteView(
        quote_id=n,
        text=text,
        speaker=speaker,
        speaker_role=None,
        source_name="Test News",
        publication=None,
        published_at=DAY,
        article_title=f"Article {n}",
        article_url=f"https://site.test/{n}",
        topic_tags=("war_intensity",),
    )
    return replace(base, **changes)


QUOTES = [
    view(1, "At least 600,000 people are without power after the strikes"),
    view(2, "Russian strikes hit energy sites in four regions", speaker="Kyiv"),
]


# ------------------------------------------------------------------ checks ---


def test_a_grounded_summary_passes() -> None:
    assert check_summary(GOOD, QUOTES, supporting=2) == []


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("", "empty"),
        ("One thing. Two things. Three things.", "sentences:3"),
        ("word " * 61, "too_long:61"),
        ('Zelensky said "600,000 people" lost power.', "quotation_marks"),
        ("Zelensky said “power” was lost.", "quotation_marks"),
        ("Strikes cut power to 900,000 people.", "unknown_number:900000"),
        ("Strikes cut power, and Macron condemned them.", "unknown_name:Macron"),
    ],
)
def test_problems_are_named(text: str, problem: str) -> None:
    assert problem in check_summary(text, QUOTES, supporting=2)


def test_names_match_whatever_their_ending_or_case() -> None:
    quotes = [
        view(1, "Putin will not stop", speaker="NATO chief"),
        view(2, "the kremlin denies it"),
    ]
    text = "Officials say Putin's aims are unchanged, while NATO and the Kremlin disagree."
    assert check_summary(text, quotes, supporting=2) == []


def test_the_reports_own_subject_is_always_a_known_name() -> None:
    quotes = [view(1, "They struck again overnight"), view(2, "We will respond")]
    assert check_summary("Both sides describe Russian and Ukrainian strikes.", quotes, 2) == []
    assert check_summary("Kyiv and Western officials describe strikes.", QUOTES, 2) == []


def test_a_place_and_its_adjective_are_one_name() -> None:
    quotes = [view(1, "France and Britain will send troops"), view(2, "Europe must pay")]
    text = "Kyiv welcomes French and British troops, and the UK urges Europeans to pay."
    assert check_summary(text, quotes, 2) == []
    # Only forms of a name the quotes use: Germany is still unknown here.
    assert check_summary("Kyiv welcomes German troops.", quotes, 2) == ["unknown_name:German"]


def test_a_word_after_a_colon_is_capitalised_by_grammar_not_a_name() -> None:
    text = "The picture is mixed: Commentators see more strikes, and Kyiv agrees."
    assert check_summary(text, QUOTES, 2) == []
    assert "unknown_name:Macron" in check_summary("The picture: Some say Macron agrees.", QUOTES, 2)


def test_a_summary_must_rest_on_two_quotes_when_there_are_two() -> None:
    assert "too_few_supporting_quotes:1" in check_summary(GOOD, QUOTES, supporting=1)
    assert check_summary("Zelensky reports a power cut.", QUOTES[:1], supporting=1) == []


# -------------------------------------------------------------- summariser ---


@pytest.fixture
def session() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def reply(summary: str, ids: list[str]) -> dict[str, Any]:
    return {"supporting_ids": ids, "summary": summary}


def claim(text: str, ids: list[str], supported: bool = True) -> dict[str, Any]:
    return {"claim": text, "supporting_ids": ids, "note": "checked", "supported": supported}


FAITHFUL = {"claims": [claim("strikes cut power", ["Q1"])], "faithful": True}
WRONG_SPEAKER = {
    "claims": [claim("Kyiv fears the war will spread", [], supported=False)],
    "faithful": False,
}


def test_the_schema_grounds_before_it_writes_and_only_allows_this_sections_ids() -> None:
    schema = response_schema(["Q1", "Q2"])
    assert list(schema["properties"]) == ["supporting_ids", "summary"]
    assert schema["properties"]["supporting_ids"]["items"]["enum"] == ["Q1", "Q2"]


def test_the_model_sees_only_this_sections_quotes() -> None:
    statement = view(3, "Moscow said it would respond", speaker="Kremlin", is_statement=True)
    user, ids = build_user_message(SECTION, [*QUOTES, statement])
    assert ids == ["Q1", "Q2", "Q3"]
    assert "Q1 | 2026-12-01 | quote | speaker: Volodymyr Zelensky" in user
    assert "Q3 | 2026-12-01 | reported | speaker: Kremlin" in user
    assert "Article 1" not in user  # titles are not evidence for a summary


def test_an_accepted_summary_keeps_the_quotes_it_rests_on(session: Session) -> None:
    llm = fake_llm([reply(GOOD, ["Q2", "Q1", "Q1"]), FAITHFUL])
    [result] = summarise_sections(session, llm, [(SECTION, QUOTES)], model=MODEL, run_id=None)
    assert (result.status, result.text, result.quote_ids) == ("ok", GOOD, [1, 2])
    assert result.llm_call_id is not None and result.check_call_id is not None
    writer, checker = sent_calls(llm)
    assert GOOD in checker["messages"][0]["content"]  # the checker sees quotes and summary
    assert QUOTES[0].text in checker["messages"][0]["content"]
    assert GOOD not in writer["messages"][0]["content"]


def test_a_rejected_summary_is_kept_for_audit_but_not_printed(session: Session) -> None:
    bad = "Strikes cut power to 900,000 people."
    llm = fake_llm(
        [reply(f"{n}. Two. Three.", ["Q1", "Q2"]) for n in ("One", "Uno")]
        + [reply(bad, ["Q1"] * 2)]
    )
    [result] = summarise_sections(session, llm, [(SECTION, QUOTES)], model=MODEL, run_id=None)
    assert (result.status, result.text, result.raw_text) == ("rejected", None, bad)
    assert result.attempts == MAX_ATTEMPTS == 3
    assert "unknown_number:900000" in result.problems
    assert len(sent_calls(llm)) == 3  # never more than the limit


def test_a_rejected_summary_is_retried_with_the_reasons(session: Session) -> None:
    bad = "Strikes cut power, and Macron condemned them."
    llm = fake_llm([reply(bad, ["Q1", "Q2"]), reply(GOOD, ["Q1", "Q2"]), FAITHFUL])
    [result] = summarise_sections(session, llm, [(SECTION, QUOTES)], model=MODEL, run_id=None)
    assert (result.status, result.text, result.attempts) == ("ok", GOOD, 2)
    assert len(sent_calls(llm)) == 3  # text refused by code is never sent to the checker
    second = sent_calls(llm)[1]["messages"][0]["content"]
    assert bad in second and 'the name "Macron" does not appear in the quotes' in second


@pytest.mark.parametrize(
    "problem",
    [
        "empty",
        "sentences:3",
        "too_long:70",
        "quotation_marks",
        "too_few_supporting_quotes:1",
        "unfaithful:a claim (why)",
    ],
)
def test_every_problem_can_be_explained_to_the_model(problem: str) -> None:
    assert explain(problem)


def test_an_llm_failure_does_not_stop_the_other_sections(session: Session) -> None:
    llm = fake_llm([reply(GOOD, ["Q1", "Q2"])], budget=0.0)
    results = summarise_sections(
        session, llm, [(SECTION, QUOTES), ("Sanctions", QUOTES)], model=MODEL, run_id=None
    )
    assert [r.status for r in results] == ["failed", "failed"]
    assert sent_calls(llm) == []


# ------------------------------------------------------------ faithfulness ---


def test_a_claim_given_to_the_wrong_speaker_is_not_printed(session: Session) -> None:
    llm = fake_llm([reply(GOOD, ["Q1", "Q2"]), WRONG_SPEAKER] * 3)
    [result] = summarise_sections(session, llm, [(SECTION, QUOTES)], model=MODEL, run_id=None)
    assert (result.status, result.text, result.raw_text) == ("rejected", None, GOOD)
    assert result.problems == ["unfaithful:Kyiv fears the war will spread (checked)"]
    retry = sent_calls(llm)[2]["messages"][0]["content"]
    assert "a checker found this is not supported by the quotes: Kyiv fears" in retry


def test_a_retry_that_the_checker_accepts_is_printed(session: Session) -> None:
    better = "Zelensky and Kyiv report Russian strikes on energy sites."
    llm = fake_llm(
        [reply(GOOD, ["Q1", "Q2"]), WRONG_SPEAKER, reply(better, ["Q1", "Q2"]), FAITHFUL]
    )
    [result] = summarise_sections(session, llm, [(SECTION, QUOTES)], model=MODEL, run_id=None)
    assert (result.status, result.text, result.attempts) == ("ok", better, 2)


@pytest.mark.parametrize(
    ("verdict", "problem"),
    [
        ({"claims": [], "faithful": True}, "the checker listed no claims"),
        # Marked supported but naming no quote: code does not take that on trust.
        ({"claims": [claim("power was cut", [])], "faithful": True}, "power was cut"),
        ({"claims": [claim("x", ["Q1"])], "faithful": False}, "rejected the summary as a whole"),
    ],
)
def test_code_reads_the_checkers_verdict_strictly(verdict: dict[str, Any], problem: str) -> None:
    [found] = unfaithful_claims(Faithfulness.model_validate(verdict))
    assert problem in found
    assert unfaithful_claims(Faithfulness.model_validate(FAITHFUL)) == []


def test_an_unchecked_summary_is_not_printed(session: Session) -> None:
    # The writer's call fits the budget; the checker's call does not.
    llm = fake_llm([reply(GOOD, ["Q1", "Q2"]), FAITHFUL], budget=0.0001)
    [result] = summarise_sections(session, llm, [(SECTION, QUOTES)], model=MODEL, run_id=None)
    assert (result.status, result.text, result.raw_text) == ("failed", None, GOOD)
    assert result.problems == ["unverified:BudgetExceeded"]


def test_the_checkers_schema_puts_the_note_before_the_verdict() -> None:
    schema = check_schema(["Q1", "Q2"])
    item = schema["properties"]["claims"]["items"]
    assert list(item["properties"]) == ["claim", "supporting_ids", "note", "supported"]
    assert item["properties"]["supporting_ids"]["items"]["enum"] == ["Q1", "Q2"]
    assert list(schema["properties"]) == ["claims", "faithful"]


# ------------------------------------------------------------------ render ---


def test_summaries_are_printed_under_the_heading_and_labelled() -> None:
    kwargs = {"period_start": DAY.date(), "period_end": DAY.date(), "generated_at": DAY}
    md = render_report(QUOTES, summaries={SECTION: "Strikes *intensify*."}, **kwargs)  # type: ignore[arg-type]
    heading, _, summary = md.split("\n")[4:7]
    assert heading == f"## {SECTION}"
    assert summary == "> **AI summary** (generated, not a quote): Strikes \\*intensify\\*."

    md = render_report(QUOTES, summaries={SECTION: None}, **kwargs)  # type: ignore[arg-type]
    assert "> **AI summary:** not available for this section." in md
    assert "AI summary" not in render_report(QUOTES, **kwargs)  # type: ignore[arg-type]


def test_sections_are_grouped_the_same_way_for_the_summary_and_the_report() -> None:
    newer = view(3, "Sanctions will tighten", published_at=DAY + timedelta(days=1))
    sanction = view(4, "Oil revenue is falling", topic_tags=("sanctions",))
    groups = group_by_section([QUOTES[0], newer, sanction])
    assert [(t, [q.quote_id for q in qs]) for t, qs in groups] == [
        ("Sanctions & Economic Pressure", [4]),
        (SECTION, [3, 1]),
    ]


# ------------------------------------------------------------------ report ---


def test_build_report_stores_every_summary_with_its_status(tmp_path: Path) -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        world = World(s)
        world.quote("a", "Volodymyr Zelensky", 0, text=QUOTES[0].text)
        world.quote("b", "Kyiv", 90, text=QUOTES[1].text)
        llm = fake_llm([reply("The strikes were condemned by Macron.", ["Q1", "Q2"])] * 3)
        report = build_report(
            s, reports_dir=tmp_path, run_id=world.run.id, now=DAY, llm=llm, model=MODEL
        )
        [row] = s.scalars(select(SectionSummary).where(SectionSummary.report_id == report.id))
        assert (row.section, row.status, row.text) == (SECTION, "rejected", None)
        assert row.raw_text == "The strikes were condemned by Macron."
        assert row.problems == ["unknown_name:Macron"] and row.llm_call_id is not None
        md = (tmp_path / report.md_path).read_text(encoding="utf-8")
        assert "not available for this section" in md and "Macron" not in md
