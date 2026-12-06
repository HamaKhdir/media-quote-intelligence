"""Key-statement candidates: reported speech without quotation marks."""

from __future__ import annotations

import pytest

from quotes.parse.statements import extract_statements
from quotes.parse.text import plain_text

PARAS = [
    # 0: reported speech, speaker after the clause
    "Ukraine will not give up any territory in exchange for a ceasefire, "
    "President Volodymyr Zelensky said on Monday.",
    # 1: reported speech, speaker before the verb
    "Kremlin spokesman Dmitry Peskov said Moscow was ready for talks but would not "
    "accept any preconditions from Kyiv.",
    # 2: contains a direct quote: handled by the quote extractor, not here
    '"We will defend every metre of our land," said the defence minister.',
    # 3: narrative, no attribution verb
    "The city was shelled overnight and three people were killed in the attack.",
    # 4: too short to carry a statement
    "Mr Starmer said so.",
    # 5: pronoun subject, previous paragraph names nobody new
    "He said the sanctions would remain in place until Russia withdrew all of its troops.",
    # 6: two sentences; only the second is a statement
    "Russia launched 400 drones overnight. Ukraine's air force said it had shot down "
    "most of them over the central regions of the country.",
    # 7: abbreviations must not split the sentence
    "Mr. Smith, a U.S. official, said the U.S. would send more air defence systems "
    "to Kyiv next month.",
    # 8: "according to" attribution
    "Russia has lost more than 1,000 tanks since the start of the year, according to "
    "the UK Ministry of Defence.",
    # 9: markdown emphasis is removed by plain_text before offsets are taken
    "Nato's secretary general told reporters that the alliance would keep supporting "
    "Ukraine *for as long as it takes*.",
]


@pytest.fixture(scope="module")
def found() -> dict[int, list[tuple[str, str | None]]]:
    out: dict[int, list[tuple[str, str | None]]] = {}
    for c in extract_statements(PARAS):
        out.setdefault(c.paragraph_index, []).append((c.text, c.speaker_guess))
    return out


def test_offsets_are_exact_substrings_of_plain_text() -> None:
    for c in extract_statements(PARAS):
        assert plain_text(PARAS[c.paragraph_index])[c.char_start : c.char_end] == c.text
        assert c.kind == "statement"
        assert c.word_count >= 6


def test_reported_speech_is_found_with_its_speaker(
    found: dict[int, list[tuple[str, str | None]]],
) -> None:
    assert found[0] == [(plain_text(PARAS[0]), "President Volodymyr Zelensky")]
    assert found[1] == [(PARAS[1], "Kremlin spokesman Dmitry Peskov")]
    assert found[8][0][1] == "the UK Ministry of Defence"
    assert found[9][0][1] == "Nato's secretary general"


@pytest.mark.parametrize("index", [2, 3, 4])
def test_quotes_narrative_and_short_sentences_are_not_statements(
    found: dict[int, list[tuple[str, str | None]]], index: int
) -> None:
    assert index not in found


def test_pronoun_speaker_is_left_for_the_llm(
    found: dict[int, list[tuple[str, str | None]]],
) -> None:
    # A wrong speaker is worse than none: the LLM proposes one, code verifies it.
    assert found[5] == [(PARAS[5], None)]


def test_only_the_reporting_sentence_of_a_paragraph_is_taken(
    found: dict[int, list[tuple[str, str | None]]],
) -> None:
    [(text, speaker)] = found[6]
    assert text.startswith("Ukraine's air force said") and text.endswith("country.")
    assert speaker == "Ukraine's air force"


def test_abbreviations_do_not_split_sentences(
    found: dict[int, list[tuple[str, str | None]]],
) -> None:
    [(text, _speaker)] = found[7]
    assert text == PARAS[7]


def test_headings_are_skipped() -> None:
    assert extract_statements(["## Officials said the talks would resume next week"]) == []


def test_posted_as_a_participle_is_not_speech() -> None:
    # Live false positive: "posted" means uploaded here, not said.
    para = "Pictures posted online showed the shattered windows of the opera house in Kyiv."
    assert extract_statements([para]) == []
