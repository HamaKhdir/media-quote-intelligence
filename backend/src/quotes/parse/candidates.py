"""Deterministic direct-quote candidates ("code finds, the LLM selects").

Every span between double quotation marks is located by code, with its
paragraph index and character offsets in `plain_text(paragraph)`. The LLM is
later shown these candidates by ID and may only pick IDs; it never writes
quote text. So a direct quote in the database is, by construction, an exact
substring of the article.

Speaker attribution here is a *guess* (stored as `speaker_guess`, with the
method that produced it), made from attribution verbs near the quote:

    "...," said Ms Smith.        verb after the quote, speaker after the verb
    "...," he told reporters.    speaker before the verb (pronouns resolved
                                 to the last named speaker in the article)
    Mr Jones said: "..."         verb before the quote

Design decisions
- Only double quotation marks (straight and curly) open a quote. Single
  marks are ambiguous with apostrophes ("it's") and, in British style, mark
  quotes *inside* quotes, which stay part of the outer candidate.
- A quote left open at the end of a paragraph is the British convention for a
  quote that continues in the next paragraph. Each paragraph becomes its own
  candidate (kind "open"), so no candidate ever spans two paragraphs.
- Fragments shorter than MIN_WORDS (scare quotes such as "leak", names,
  titles) are dropped and counted, not stored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from quotes.parse.text import is_heading, plain_text

EXTRACTOR_VERSION = "1"
MIN_WORDS = 6

_OPEN = {'"', "\u201c"}  # " and left double quotation mark
_CLOSE = {'"', "\u201d"}  # " and right double quotation mark
_MASK = "\x00"  # stands in for quoted text when searching for attribution

_VERB = (
    r"said|says|told|tells|added|adds|warned|warns|asked|asks|stressed|insisted|"
    r"claimed|claims|alleged|argued|wrote|writes|stated|declared|noted|explained|"
    r"urged|accused|complained|acknowledged|replied|continued|announced|admitted|"
    r"suggested|posted|quoted as saying"
)
_VERB_RE = re.compile(rf"\b(?P<verb>{_VERB})\b")
_ACCORDING_RE = re.compile(r"^\W*according to (?P<sp>[^,.;:\x00]+)", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?][\"\u201d]?\s+(?=[A-Z\"\u201c])")
_PRONOUNS = {"he", "she", "they", "it", "we", "i"}
_LEADING_NOISE = re.compile(
    r"^(?:and|but|while|as|because|so|then|yet|although|however)\s+", re.IGNORECASE
)
_TRAILING_NOISE = re.compile(
    r"\s+(?:is|was|has|had|have|also|later|then|previously|reportedly|"
    r"himself|herself|themselves|itself)$",
    re.IGNORECASE,
)
_TRAILING_TIME = re.compile(
    r"\s+(?:(?:late|early)\s+)?(?:on|this|last)\s+"
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|month|year|"
    r"night|morning|afternoon|evening)$",
    re.IGNORECASE,
)
_LEADING_TIME = re.compile(
    r"^(?:a|an|one|two|three|\w+) (?:day|week|month|year)s? (?:later|earlier|ago)\s+",
    re.IGNORECASE,
)
_CAPITALISED_RUN = re.compile(r"^(?:[A-Z][\w'\u2019.-]*\s*)+")
_RELATIVE = re.compile(r"^(?:who|which|whose|where)\b", re.IGNORECASE)
_WORD = re.compile(r"\w[\w'\u2019-]*")
_MAX_SPEAKER_WORDS = 8


@dataclass(frozen=True)
class Candidate:
    paragraph_index: int
    char_start: int  # offset of the first quoted character in plain_text(paragraph)
    char_end: int  # exclusive
    text: str
    kind: str  # "full" (starts with a capital), "partial" (embedded fragment), "open"
    word_count: int
    speaker_guess: str | None = None
    attribution_verb: str | None = None
    speaker_method: str | None = None  # attribution | pronoun | same_paragraph | previous_paragraph


@dataclass
class ExtractionResult:
    candidates: list[Candidate] = field(default_factory=list)
    dropped_short: int = 0


def find_quote_spans(text: str) -> list[tuple[int, int, bool]]:
    """Return (start, end, closed) for each double-quoted span; offsets exclude the marks."""
    spans: list[tuple[int, int, bool]] = []
    open_at: int | None = None
    for i, ch in enumerate(text):
        if open_at is None and ch in _OPEN:
            open_at = i
        elif open_at is not None and ch in _CLOSE:
            spans.append((open_at + 1, i, True))
            open_at = None
    if open_at is not None:
        spans.append((open_at + 1, len(text.rstrip()), False))
    return spans


def _mask(text: str, spans: list[tuple[int, int, bool]]) -> str:
    chars = list(text)
    for start, end, _closed in spans:
        for i in range(max(start - 1, 0), min(end + 1, len(chars))):
            chars[i] = _MASK
    return "".join(chars)


def _clean_speaker(phrase: str) -> str | None:
    phrase = phrase.strip(" ,;:-\u2013\u2014\x00")
    phrase = _LEADING_NOISE.sub("", phrase)
    phrase = _LEADING_TIME.sub("", phrase)
    phrase = _TRAILING_TIME.sub("", phrase)
    phrase = _TRAILING_NOISE.sub("", phrase)
    words = phrase.split()
    if not words or len(words) > _MAX_SPEAKER_WORDS:
        return None
    return " ".join(words)


def _speaker_before_verb(clause: str) -> str | None:
    """Speaker is the last comma-separated segment before the verb, skipping relative clauses."""
    segments = [s for s in re.split(r"[,;:(\u2013\u2014]", clause) if s.strip()]
    while segments and _RELATIVE.match(segments[-1].strip()):
        segments.pop()
    if not segments:
        return None
    last = segments[-1].strip()
    if re.search(r"\s(?:and|but)$", last):
        # "Nauseda ridiculed Moscow's rhetoric and asked": the subject opens the clause.
        run = _CAPITALISED_RUN.match(last)
        return _clean_speaker(run.group(0)) if run else None
    return _clean_speaker(last)


def _attribution_after(after: str) -> tuple[str, str] | None:
    """Look for '..., said X' / '..., X said' right after the closing mark."""
    if m := _ACCORDING_RE.match(after):
        speaker = _clean_speaker(m.group("sp"))
        return (speaker, "according to") if speaker else None
    # Only the rest of the current sentence, and never past the next quote.
    sentence = _SENTENCE_END.split(after, maxsplit=1)[0].split(_MASK, 1)[0]
    m = _VERB_RE.search(sentence)
    if m is None:
        return None
    before_verb = sentence[: m.start()]
    if len(_WORD.findall(before_verb)) > _MAX_SPEAKER_WORDS:
        return None  # the verb belongs to a later clause, not to this quote
    if before_verb.strip(" ,"):
        speaker = _clean_speaker(before_verb)
    else:
        speaker = _clean_speaker(re.split(r"[,.;:]", sentence[m.end() :], maxsplit=1)[0])
    return (speaker, m.group("verb")) if speaker else None


def _attribution_before(before: str) -> tuple[str, str] | None:
    """Look for 'X said: "...' / 'X said the plan "...' earlier in the same sentence."""
    parts = _SENTENCE_END.split(before)
    sentence = parts[-1].rsplit(_MASK, 1)[-1]
    matches = list(_VERB_RE.finditer(sentence))
    if not matches:
        return None
    m = matches[-1]
    head = sentence[: m.start()]
    if head.strip(" ,"):
        speaker = _speaker_before_verb(head)
    else:
        # '"...", said Ms Smith, "..."': the speaker follows the verb.
        speaker = _clean_speaker(re.split(r"[,.;:]", sentence[m.end() :], maxsplit=1)[0])
    return (speaker, m.group("verb")) if speaker else None


def _is_named(speaker: str) -> bool:
    return speaker.lower() not in _PRONOUNS


def extract_candidates(paragraphs: list[str]) -> ExtractionResult:
    result = ExtractionResult()
    # (speaker, paragraph index) of the most recent named speaker. Pronouns are
    # resolved only if that speaker is in the same or the previous paragraph:
    # further back, another person may have been introduced in narrative text,
    # and a wrong speaker is worse than an unresolved pronoun.
    last_named: tuple[str, int] | None = None
    prev_para_speaker: tuple[str, str | None] | None = None

    for p_idx, raw in enumerate(paragraphs):
        if is_heading(raw):
            prev_para_speaker = None
            continue
        text = plain_text(raw)
        spans = find_quote_spans(text)
        masked = _mask(text, spans)
        para_speaker: tuple[str, str | None] | None = None

        for start, end, closed in spans:
            quote = text[start:end]
            words = len(_WORD.findall(quote))
            if words < MIN_WORDS:
                result.dropped_short += 1
                continue

            found = _attribution_after(masked[end + 1 :]) if closed else None
            found = found or _attribution_before(masked[: max(start - 1, 0)])
            speaker: str | None = None
            verb: str | None = None
            method: str | None = None
            if found:
                speaker, verb = found
                method = "attribution"
                if not _is_named(speaker) and last_named and p_idx - last_named[1] <= 1:
                    speaker, method = last_named[0], "pronoun"
            elif para_speaker:
                (speaker, verb), method = para_speaker, "same_paragraph"
            elif start == 1 and prev_para_speaker:
                # A paragraph that opens with a quote and names no one continues the
                # previous speaker (common after 'X said:' or a multi-paragraph quote).
                (speaker, verb), method = prev_para_speaker, "previous_paragraph"

            if speaker and _is_named(speaker):
                last_named = (speaker, p_idx)
                para_speaker = (speaker, verb)

            if not closed:
                kind = "open"
            elif quote[:1].isupper() or quote[:1].isdigit():
                kind = "full"
            else:
                kind = "partial"
            result.candidates.append(
                Candidate(
                    paragraph_index=p_idx,
                    char_start=start,
                    char_end=end,
                    text=quote,
                    kind=kind,
                    word_count=words,
                    speaker_guess=speaker,
                    attribution_verb=verb,
                    speaker_method=method,
                )
            )
        prev_para_speaker = para_speaker
    return result
