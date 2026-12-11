"""Deterministic key-statement candidates: reported speech without quotation marks.

Journalists often report what someone said without quoting them:

    Ukraine will not give up any territory, President Zelensky said.
    Kremlin spokesman Dmitry Peskov said Moscow was ready for talks.
    Russia has lost 1,000 tanks this year, according to the UK MoD.

Code splits each paragraph into sentences (pysbd, which knows abbreviations
such as "Mr." and "U.S."), keeps whole sentences that attribute speech to
someone, and records their exact character offsets in `plain_text(paragraph)`.
As with direct quotes, the LLM later picks candidates by ID only, so a stored
statement is always a whole, verbatim sentence of the article.

Design decisions
- Whole sentences only: never a clause, so nothing can be cut out of context.
- Sentences containing double quotation marks are left to the quote
  extractor, so the two kinds never overlap.
- The speaker must be a short phrase next to the attribution verb. A pronoun
  ("He said...") is not resolved here: the LLM proposes a speaker and code
  checks that the name occurs in the article.
"""

from __future__ import annotations

import re
import warnings

from quotes.parse.candidates import (
    _MAX_SPEAKER_WORDS,
    _VERB_RE,
    _WORD,
    MIN_WORDS,
    Candidate,
    _clean_speaker,
    _is_named,
    _speaker_before_verb,
)
from quotes.parse.text import is_heading, plain_text

with warnings.catch_warnings():
    # pysbd's source has invalid escape sequences; Python reports them as a
    # SyntaxWarning on every run, which looks like an error but is harmless.
    warnings.simplefilter("ignore", SyntaxWarning)
    import pysbd

STATEMENT_EXTRACTOR_VERSION = "s2"  # s2: "posted" is not a speech verb
MAX_WORDS = 120  # longer "sentences" are usually lists or broken segmentation

_QUOTE_MARKS = re.compile('["\\u201c\\u201d]')
_ACCORDING = re.compile(r"\baccording to (?P<sp>[^,.;:]+)", re.IGNORECASE)
_SEGMENTER = pysbd.Segmenter(language="en", clean=False, char_span=True)


def _sentences(text: str) -> list[tuple[int, int]]:
    """(start, end) of each sentence, with surrounding whitespace trimmed."""
    spans = []
    for span in _SEGMENTER.segment(text):
        raw = text[span.start : span.end]
        start = span.start + (len(raw) - len(raw.lstrip()))
        end = span.start + len(raw.rstrip())
        if start < end:
            spans.append((start, end))
    return spans


def _attribution(sentence: str) -> tuple[str | None, str] | None:
    """(speaker or None, verb) when the sentence attributes speech; None otherwise."""
    if m := _ACCORDING.search(sentence):
        speaker = _clean_speaker(m.group("sp"))
        return (speaker, "according to") if speaker else None
    m = _VERB_RE.search(sentence)
    # "Pictures posted online showed...": in reported speech "posted" is far more
    # often a participle than a speech verb (quotes keep it: "...," he posted).
    if m is None or m.group("verb") == "posted":
        return None
    head = sentence[: m.start()]
    if not head.strip(" ,"):
        return None
    speaker = _speaker_before_verb(head)
    if speaker is None or len(speaker.split()) > _MAX_SPEAKER_WORDS:
        return None  # the verb is deep inside narrative text, not an attribution
    return (speaker if _is_named(speaker) else None), m.group("verb")


def extract_statements(paragraphs: list[str]) -> list[Candidate]:
    found: list[Candidate] = []
    for p_idx, raw in enumerate(paragraphs):
        if is_heading(raw):
            continue
        text = plain_text(raw)
        for start, end in _sentences(text):
            sentence = text[start:end]
            if _QUOTE_MARKS.search(sentence):
                continue
            words = len(_WORD.findall(sentence))
            if not MIN_WORDS <= words <= MAX_WORDS:
                continue
            attribution = _attribution(sentence)
            if attribution is None:
                continue
            speaker, verb = attribution
            found.append(
                Candidate(
                    paragraph_index=p_idx,
                    char_start=start,
                    char_end=end,
                    text=sentence,
                    kind="statement",
                    word_count=words,
                    speaker_guess=speaker,
                    attribution_verb=verb,
                    speaker_method="attribution" if speaker else None,
                )
            )
    return found
