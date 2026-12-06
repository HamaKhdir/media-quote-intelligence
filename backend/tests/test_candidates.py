"""Deterministic quote-candidate extraction.

All sentences below are written for these tests (no copyrighted article text),
but each one mirrors a pattern observed in real BBC articles during S1.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from quotes.db.models import Article, Base, QuoteCandidate, Run, RunStatus, RunType, Source
from quotes.parse.candidates import MIN_WORDS, extract_candidates, find_quote_spans
from quotes.parse.text import plain_text
from quotes.pipeline.candidates import CANDIDATES_VERSION, extract_pending


def one(paragraph: str) -> list[tuple[str, str | None, str | None]]:
    r = extract_candidates([paragraph])
    return [(c.text, c.speaker_guess, c.speaker_method) for c in r.candidates]


# ------------------------------------------------------------ plain text ---


@pytest.mark.parametrize(
    ("raw", "plain"),
    [
        (
            "**The minister has warned of a long winter.**",
            "The minister has warned of a long winter.",
        ),
        ('She said: "\\[They\\] will not return."', 'She said: "[They] will not return."'),
        ("A *military aid* package", "A military aid package"),
        ("A poster called wellwisher_81 wrote", "A poster called wellwisher_81 wrote"),
    ],
)
def test_plain_text(raw: str, plain: str) -> None:
    assert plain_text(raw) == plain


# ----------------------------------------------------------- span finding ---


def test_straight_and_curly_quotes_are_found() -> None:
    text = 'He said "one two" and “three four”.'
    assert [text[s:e] for s, e, _ in find_quote_spans(text)] == ["one two", "three four"]


def test_unclosed_quote_runs_to_end_of_paragraph() -> None:
    text = '"We will rebuild every school and every hospital in the region. '
    [(s, e, closed)] = find_quote_spans(text)
    assert not closed
    assert text[s:e].endswith("region.")


def test_single_quotes_inside_double_quotes_stay_in_the_outer_quote() -> None:
    text = "\"Only the two 'ringleaders' had agreed everything in advance,\" he said."
    [(s, e, _)] = find_quote_spans(text)
    assert "'ringleaders'" in text[s:e]


# ------------------------------------------------------------ attribution ---


@pytest.mark.parametrize(
    ("paragraph", "speaker"),
    [
        (
            '"We will defend every metre of our land," said Defence Minister Anna Kovalenko.',
            "Defence Minister Anna Kovalenko",
        ),
        (
            '"We will defend every metre of our land," Anna Kovalenko told reporters.',
            "Anna Kovalenko",
        ),
        (
            'Foreign Secretary John Smith said: "Nothing will be agreed without Ukraine."',
            "Foreign Secretary John Smith",
        ),
        (
            "Government spokesman Ivan Petrov, who was summoned on Monday, said: "
            '"The talks are over for now and will not resume."',
            "Government spokesman Ivan Petrov",
        ),
        (
            '"We should prepare", said Ms Jones, "for a long period of disruption ahead".',
            "Ms Jones",
        ),
        (
            'Foreign Minister Ivan Petrov said late on Thursday: "Talks will not resume this year"',
            "Foreign Minister Ivan Petrov",
        ),
        ('"The ceasefire must hold for everyone involved," according to Ms Jones.', "Ms Jones"),
    ],
)
def test_speaker_is_found_from_attribution_verbs(paragraph: str, speaker: str) -> None:
    [(_text, found, method)] = one(paragraph)
    assert found == speaker
    assert method == "attribution"


def test_pronoun_is_resolved_to_last_named_speaker() -> None:
    r = extract_candidates(
        [
            'Ivan Petrov said the plan "would never be accepted by our government".',
            '"There will be consequences for anyone involved in this," he told journalists.',
        ]
    )
    assert r.candidates[1].speaker_guess == "Ivan Petrov"
    assert r.candidates[1].speaker_method == "pronoun"


def test_unresolvable_pronoun_is_kept_as_written() -> None:
    [(_t, speaker, _m)] = one('"There will be consequences for anyone involved," she said.')
    assert speaker == "she"


def test_quote_only_paragraph_continues_previous_speaker() -> None:
    r = extract_candidates(
        [
            'UK envoy John Smith said: "Yes, of course this is a fake."',
            '"The real question is why it was done, and by whom."',
        ]
    )
    assert r.candidates[1].speaker_guess == "UK envoy John Smith"
    assert r.candidates[1].speaker_method == "previous_paragraph"


def test_no_speaker_is_better_than_a_wrong_one() -> None:
    [(_t, speaker, method)] = one(
        'The newspaper made a point of showing that "all the talk about peace was a bluff".'
    )
    assert speaker is None and method is None


# ------------------------------------------------------- kinds and filters ---


def test_scare_quotes_and_short_fragments_are_dropped() -> None:
    r = extract_candidates(['The timing of this "leak" raised suspicions, she called it "a fake".'])
    assert r.candidates == []
    assert r.dropped_short == 2


def test_kinds() -> None:
    r = extract_candidates(
        [
            '"This is a decision for the people of Ukraine alone," he said.',
            'He said the plan "would never be accepted by our government".',
            '"We will rebuild every school and every hospital in the region.',
        ]
    )
    assert [c.kind for c in r.candidates] == ["full", "partial", "open"]


def test_headings_are_ignored() -> None:
    assert (
        extract_candidates(['## "A long and difficult winter is coming for everyone"']).candidates
        == []
    )


def test_every_candidate_is_an_exact_substring_of_the_plain_paragraph() -> None:
    # The core guarantee the LLM step relies on: offsets point at the exact text.
    paragraphs = [
        '**The minister said "\\[the plan\\] will not be accepted under any circumstances".**',
        '"We should prepare", said Ms Jones, "for a long period of disruption ahead".',
        '"We will rebuild every school and every hospital in the region. ',
    ]
    r = extract_candidates(paragraphs)
    assert r.candidates
    for c in r.candidates:
        assert plain_text(paragraphs[c.paragraph_index])[c.char_start : c.char_end] == c.text
        assert c.word_count >= MIN_WORDS


# --------------------------------------------------------------- pipeline ---


@pytest.fixture
def session() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        src = Source(slug="t", name="Test", base_url="https://site.test")
        run = Run(type=RunType.daily, status=RunStatus.running, params={}, stats={})
        s.add_all([src, run])
        s.flush()
        s.add(
            Article(
                source_id=src.id,
                canonical_url="https://site.test/a",
                fetched_url="https://site.test/a",
                title="T",
                published_at=datetime(2026, 12, 1, tzinfo=UTC),
                discovered_via="rss",
                relevance_score=5,
                matched_rules=[],
                http_status=200,
                content_sha256="0" * 64,
                raw_html_path="x",
                text="",
                run_id=run.id,
                paragraphs=[
                    '"This is a decision for the people of Ukraine alone," said Ivan Petrov.'
                ],
            )
        )
        s.flush()
        yield s


def test_pipeline_stores_candidates_once(session: Session) -> None:
    first = extract_pending(session)
    second = extract_pending(session)
    assert first.candidates == 1 and first.with_speaker == 1
    assert second.articles == 0  # idempotent: already-processed articles are skipped
    stored = session.scalars(select(QuoteCandidate)).all()
    assert len(stored) == 1
    assert stored[0].speaker_guess == "Ivan Petrov"
    assert stored[0].extractor_version


def test_pronoun_is_not_resolved_to_a_distant_speaker() -> None:
    # Regression (live run): a pronoun several paragraphs after the last named
    # speaker referred to a different person introduced in narrative text.
    r = extract_candidates(
        [
            'Ivan Petrov said the plan "would never be accepted by our government".',
            "Many residents disagree with the decision.",
            "Andrei, a driver from the border town, believes the closure changes nothing.",
            '"We will just look for other routes and other solutions," he adds.',
        ]
    )
    assert r.candidates[1].speaker_guess == "he"
    assert r.candidates[1].speaker_method == "attribution"


def test_leading_time_phrase_is_not_part_of_the_speaker() -> None:
    [(_t, speaker, _m)] = one(
        'However, a day later the prime minister said he "had confirmed his full support for it".'
    )
    assert speaker == "the prime minister"


def test_older_articles_gain_statements_without_touching_existing_candidates(
    session: Session,
) -> None:
    # An article processed by an older extractor (quotes only, no version marker).
    article = session.scalars(select(Article)).one()
    article.paragraphs = [
        *article.paragraphs,
        "Kremlin spokesman Dmitry Peskov said Moscow was ready for talks without conditions.",
    ]
    old = QuoteCandidate(
        article_id=article.id,
        paragraph_index=0,
        char_start=1,
        char_end=50,
        text="This is a decision for the people of Ukraine alone,",
        kind="full",
        word_count=10,
        extractor_version="1",
        selected=True,
    )
    session.add(old)
    session.flush()

    stats = extract_pending(session)
    assert stats.articles == 1 and stats.candidates == 1 and stats.statements == 1
    kinds = sorted(c.kind for c in session.scalars(select(QuoteCandidate)))
    assert kinds == ["full", "statement"]
    assert old.selected is True  # the earlier judgement is kept
    assert article.candidates_version == CANDIDATES_VERSION
    assert extract_pending(session).articles == 0
