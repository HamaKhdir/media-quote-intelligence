"""Section summaries: the LLM writes 1-2 sentences, code decides whether to print them.

This is the one place where LLM-written prose reaches the report, so it is
fenced in on both sides. The model sees only the quotes of one section, as
Q1..Qn, and must name the quotes its summary rests on before writing it.
Code then checks the text (`check_summary`): length, no quotation marks (a
summary must never look like a quote), and every figure and every name in
it must occur in the section's own quotes. A summary that fails is stored
with its problems and not printed; the section then says that no summary is
available. A refused summary is retried, with the reasons shown to the
model, up to MAX_ATTEMPTS attempts in all. A failed or missing summary never stops the report.

The code checks catch invented figures and names, but not a claim given to
the wrong speaker: on live data a remark by the US Secretary of State was
attributed to Kyiv and passed them all. So a summary that passes the code
checks goes to a second LLM call (`verify_faithful`) that lists its claims
and says, for each, which quotes support it and whether the attribution is
right. Code prints the summary only if every claim is marked supported and
names at least one quote. If that call fails, the summary is not printed:
unverified prose does not reach the report.

The checker is the same model family as the writer, so it lowers the
error rate and does not remove it; the evaluation (S7) measures what is left.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from quotes.llm.client import BudgetExceeded, LlmClient, LlmError
from quotes.logging import get_logger
from quotes.report.render import LONDON, QuoteView

log = get_logger(__name__)

PROMPT_FILE = Path(__file__).resolve().parents[1] / "llm" / "prompts" / "summarise_section.v3.md"
SYSTEM_PROMPT = PROMPT_FILE.read_text(encoding="utf-8")
PROMPT_VERSION = "summarise_section.v3+" + hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()[:8]
PURPOSE = "summarise_section"

CHECK_PROMPT_FILE = PROMPT_FILE.with_name("check_summary.v1.md")
CHECK_PROMPT = CHECK_PROMPT_FILE.read_text(encoding="utf-8")
CHECK_VERSION = "check_summary.v1+" + hashlib.sha256(CHECK_PROMPT.encode()).hexdigest()[:8]
CHECK_PURPOSE = "check_summary"

MAX_SENTENCES = 2
MAX_WORDS = 60  # the prompt asks for 45; a little slack avoids rejecting good text
MAX_ATTEMPTS = 3  # at most three writer calls and three checker calls per section
QUOTATION_MARKS = frozenset('"“”„«»')
# The report's own subject: always allowed, whatever the section's quotes say.
# "West" and "Western" are a side in this war as writers name it, not a fact to verify.
ALWAYS_KNOWN = frozenset(
    {"russia", "russian", "russians", "ukraine", "ukrainian", "ukrainians", "west", "western"}
)

# A place and its adjective are one name: a summary may say "French leaders"
# when the quotes say "France". Without this the name check refused correct
# summaries on live data. Each row is one name in its different forms.
SAME_NAME: tuple[frozenset[str], ...] = tuple(
    frozenset(row.split())
    for row in (
        "america american americans us usa",
        "baltic baltics",
        "belarus belarusian belarusians",
        "belgium belgian belgians",
        "britain british briton britons uk",
        "bulgaria bulgarian bulgarians",
        "china chinese",
        "czechia czech czechs",
        "denmark danish danes",
        "estonia estonian estonians",
        "europe european europeans eu",
        "finland finnish finns",
        "france french",
        "germany german germans",
        "hungary hungarian hungarians",
        "india indian indians",
        "iran iranian iranians",
        "italy italian italians",
        "japan japanese",
        "korea korean koreans",
        "latvia latvian latvians",
        "lithuania lithuanian lithuanians",
        "netherlands dutch",
        "norway norwegian norwegians",
        "poland polish poles",
        "romania romanian romanians",
        "slovakia slovak slovaks",
        "spain spanish",
        "sweden swedish swedes",
        "turkey turkish turks",
    )
)

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_CLAUSE_START = re.compile(r":\s+")
_APOSTROPHE = "['\u2019]"  # straight or typographic
_WORD = re.compile(rf"[A-Za-z]+(?:{_APOSTROPHE}[a-z]+)?")
_NUMBER = re.compile(r"\d(?:[\d,.]*\d)?")


class Summary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supporting_ids: list[str]  # before the text, so the model grounds it first
    summary: str


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim: str
    supporting_ids: list[str]
    note: str  # before the verdict, so the model looks before it decides
    supported: bool


class Faithfulness(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[Claim]
    faithful: bool


def check_schema(local_ids: list[str]) -> dict[str, Any]:
    claim = {
        "type": "object",
        "properties": {
            "claim": {"type": "string"},
            "supporting_ids": {"type": "array", "items": {"type": "string", "enum": local_ids}},
            "note": {"type": "string"},
            "supported": {"type": "boolean"},
        },
        "required": ["claim", "supporting_ids", "note", "supported"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "claims": {"type": "array", "items": claim},
            "faithful": {"type": "boolean"},
        },
        "required": ["claims", "faithful"],
        "additionalProperties": False,
    }


def unfaithful_claims(verdict: Faithfulness) -> list[str]:
    """Problems found by the checker, read strictly.

    Code does not take the overall verdict on trust: a claim counts as
    supported only if it is marked so and names a quote, and a verdict with
    no claims at all checked nothing.
    """
    if not verdict.claims:
        return ["unfaithful:the checker listed no claims"]
    problems = [
        f"unfaithful:{c.claim} ({c.note})"
        for c in verdict.claims
        if not (c.supported and c.supporting_ids)
    ]
    if not problems and not verdict.faithful:
        problems.append("unfaithful:the checker rejected the summary as a whole")
    return problems


def response_schema(local_ids: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "supporting_ids": {"type": "array", "items": {"type": "string", "enum": local_ids}},
            "summary": {"type": "string"},
        },
        "required": ["supporting_ids", "summary"],
        "additionalProperties": False,
    }


def _plain(word: str) -> str:
    """Lower-case, without a possessive ending: "Putin's" -> "putin"."""
    return re.sub(rf"{_APOSTROPHE}s?$", "", word).lower()


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUMBER.findall(text)}


def sentences(text: str) -> list[str]:
    return [s for s in _SENTENCE_END.split(text.strip()) if s]


def check_summary(text: str, quotes: list[QuoteView], supporting: int) -> list[str]:
    """Return the problems that stop `text` from being printed; empty means it may be."""
    text = text.strip()
    if not text:
        return ["empty"]
    problems: list[str] = []
    parts = sentences(text)
    if len(parts) > MAX_SENTENCES:
        problems.append(f"sentences:{len(parts)}")
    if len(text.split()) > MAX_WORDS:
        problems.append(f"too_long:{len(text.split())}")
    if QUOTATION_MARKS & set(text):
        problems.append("quotation_marks")
    if supporting < min(2, len(quotes)):
        problems.append(f"too_few_supporting_quotes:{supporting}")

    material = " ".join(f"{q.text} {q.speaker or ''} {q.speaker_role or ''}" for q in quotes)
    known = {_plain(w) for w in _WORD.findall(material)} | ALWAYS_KNOWN
    for forms in SAME_NAME:
        if forms & known:
            known |= forms
    for clause in (c for sentence in parts for c in _CLAUSE_START.split(sentence)):
        # The first word of a sentence, or after a colon, is capitalised by
        # grammar, so it cannot be told from a name.
        for word in _WORD.findall(clause)[1:]:
            if word[0].isupper() and _plain(word) not in known:
                problems.append(f"unknown_name:{word}")
    problems += [f"unknown_number:{n}" for n in sorted(_numbers(text) - _numbers(material))]
    return problems


def build_user_message(section: str, quotes: list[QuoteView]) -> tuple[str, list[str]]:
    local_ids = [f"Q{n}" for n in range(1, len(quotes) + 1)]
    lines = []
    for local_id, q in zip(local_ids, quotes, strict=True):
        who = q.speaker or "unknown"
        if q.speaker_role and q.speaker_role not in who:
            who += f", {q.speaker_role}"
        kind = "reported" if q.is_statement else "quote"
        day = q.published_at.astimezone(LONDON).strftime("%Y-%m-%d")
        lines.append(f"{local_id} | {day} | {kind} | speaker: {who}\n    {q.text}")
    return f'<section name="{section}">\n' + "\n".join(lines) + "\n</section>", local_ids


def explain(problem: str) -> str:
    """A problem code as a sentence the model can act on."""
    kind, _, detail = problem.partition(":")
    return {
        "empty": "the summary was empty",
        "sentences": f"it had {detail} sentences; the limit is {MAX_SENTENCES}",
        "too_long": f"it had {detail} words; the limit is {MAX_WORDS}",
        "quotation_marks": "it contained quotation marks",
        "too_few_supporting_quotes": "it must rest on at least two quotes",
        "unknown_name": f'the name "{detail}" does not appear in the quotes',
        "unknown_number": f'the figure "{detail}" does not appear in the quotes',
        "unfaithful": f"a checker found this is not supported by the quotes: {detail}",
    }[kind]


def retry_message(user: str, text: str, problems: list[str]) -> str:
    reasons = "\n".join(f"- {explain(p)}" for p in problems)
    return f"{user}\n\n<rejected_attempt>\n{text}\n</rejected_attempt>\nReasons:\n{reasons}"


@dataclass
class SectionResult:
    section: str
    status: str  # ok | rejected | failed
    text: str | None = None  # printed only when status is ok
    raw_text: str | None = None  # what the model wrote, kept for audit
    problems: list[str] = field(default_factory=list)
    quote_ids: list[int] = field(default_factory=list)  # the quotes it rests on
    llm_call_id: int | None = None  # the last attempt
    check_call_id: int | None = None  # the faithfulness check of that attempt
    attempts: int = 0
    cost_usd: float = 0.0


def summarise_sections(
    session: Session,
    llm: LlmClient,
    sections: list[tuple[str, list[QuoteView]]],
    *,
    model: str,
    run_id: int | None,
) -> list[SectionResult]:
    results: list[SectionResult] = []
    for section, quotes in sections:
        user, local_ids = build_user_message(section, quotes)
        by_local = dict(zip(local_ids, quotes, strict=True))
        result = SectionResult(section, "failed")
        message = user
        while result.status != "ok" and result.attempts < MAX_ATTEMPTS:
            try:
                answer = llm.structured(
                    session,
                    purpose=PURPOSE,
                    model=model,
                    prompt_version=PROMPT_VERSION,
                    system=SYSTEM_PROMPT,
                    user=message,
                    schema=response_schema(local_ids),
                    output_type=Summary,
                    run_id=run_id,
                )
            except (BudgetExceeded, LlmError) as exc:
                log.warning("section_summary_failed", section=section, error=str(exc))
                result.status, result.text, result.problems = "failed", None, [type(exc).__name__]
                break
            named = {i for i in answer.parsed.supporting_ids if i in by_local}
            chosen = sorted(named, key=local_ids.index)
            text = " ".join(answer.parsed.summary.split())
            problems = check_summary(text, quotes, len(chosen))
            result.attempts += 1
            result.check_call_id = None
            result.cost_usd += 0.0 if answer.replayed else answer.call.cost_usd
            if not problems:
                # Only text that passed the free checks is worth a second call.
                try:
                    check = llm.structured(
                        session,
                        purpose=CHECK_PURPOSE,
                        model=model,
                        prompt_version=CHECK_VERSION,
                        system=CHECK_PROMPT,
                        user=f"{user}\n\n<summary>\n{text}\n</summary>",
                        schema=check_schema(local_ids),
                        output_type=Faithfulness,
                        run_id=run_id,
                    )
                except (BudgetExceeded, LlmError) as exc:
                    log.warning("summary_check_failed", section=section, error=str(exc))
                    result.status, result.text = "failed", None
                    result.raw_text, result.problems = text, [f"unverified:{type(exc).__name__}"]
                    result.llm_call_id = answer.call.id
                    break
                problems = unfaithful_claims(check.parsed)
                result.check_call_id = check.call.id
                result.cost_usd += 0.0 if check.replayed else check.call.cost_usd
            result.status = "rejected" if problems else "ok"
            result.text = None if problems else text
            result.raw_text, result.problems = text, problems
            result.quote_ids = [by_local[i].quote_id for i in chosen]
            result.llm_call_id = answer.call.id
            if problems:
                log.warning("section_summary_rejected", section=section, problems=problems)
                message = retry_message(user, text, problems)
        results.append(result)
    return results
