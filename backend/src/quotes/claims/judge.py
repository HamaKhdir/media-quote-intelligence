"""Duplicate judge: the LLM answers "same statement?" for pairs code found.

Code has already narrowed each pair down: same speaker, different articles,
close claim embeddings, and not near-verbatim (those are decided by code).
The model sees pairs as P1..Pn, restricted by the JSON schema, and returns
a yes/no verdict with a short reason. It never writes or edits quote text.

A "yes" makes the later quote a duplicate of the earlier one's kept quote.
Duplicates always point to a kept quote: if the earlier quote has itself
just become a duplicate, the later one follows it to the root.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from quotes.db.models import DuplicateCheck, Quote
from quotes.llm.client import BudgetExceeded, LlmClient, LlmError
from quotes.logging import get_logger

log = get_logger(__name__)

PROMPT_FILE = Path(__file__).resolve().parents[1] / "llm" / "prompts" / "judge_duplicates.v3.md"
SYSTEM_PROMPT = PROMPT_FILE.read_text(encoding="utf-8")
PROMPT_VERSION = "judge_duplicates.v3+" + hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()[:8]
PURPOSE = "judge_duplicates"
BATCH_SIZE = 20


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pair_id: str
    reason: str  # before the verdict, so the model reasons first, then decides
    same_statement: bool


class Verdicts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdicts: list[Verdict]


def response_schema(local_ids: list[str]) -> dict[str, Any]:
    item = {
        "type": "object",
        "properties": {
            "pair_id": {"type": "string", "enum": local_ids},
            "reason": {"type": "string"},
            "same_statement": {"type": "boolean"},
        },
        "required": ["pair_id", "reason", "same_statement"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"verdicts": {"type": "array", "items": item}},
        "required": ["verdicts"],
        "additionalProperties": False,
    }


def _describe(q: Quote) -> str:
    kind = "reported speech" if q.quote_type.value == "key_statement" else "direct quote"
    return f'{q.publication_date:%Y-%m-%d} | "{q.article_title}" | {kind}\n    "{q.text}"'


def build_user_message(
    pairs: list[tuple[DuplicateCheck, Quote, Quote]],
) -> tuple[str, list[str]]:
    local_ids = [f"P{n}" for n in range(1, len(pairs) + 1)]
    blocks = [
        f"{local_id} | speaker: {later.speaker}\n  A: {_describe(earlier)}\n  B: {_describe(later)}"
        for local_id, (_, later, earlier) in zip(local_ids, pairs, strict=True)
    ]
    return "<pairs>\n" + "\n\n".join(blocks) + "\n</pairs>", local_ids


@dataclass
class JudgeStats:
    pairs: int = 0
    llm_calls: int = 0
    replayed: int = 0
    same: int = 0
    different: int = 0
    missing: int = 0
    duplicates: int = 0
    cost_usd: float = 0.0
    failed: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        d["cost_usd"] = round(self.cost_usd, 6)
        return d


def _pending(session: Session) -> list[tuple[DuplicateCheck, Quote, Quote]]:
    checks = session.scalars(
        select(DuplicateCheck).where(DuplicateCheck.verdict.is_(None)).order_by(DuplicateCheck.id)
    )
    return [
        (c, session.get_one(Quote, c.quote_id), session.get_one(Quote, c.candidate_id))
        for c in checks
    ]


def _root(session: Session, quote: Quote) -> Quote:
    seen = {quote.id}
    while quote.duplicate_of_id is not None and quote.duplicate_of_id not in seen:
        quote = session.get_one(Quote, quote.duplicate_of_id)
        seen.add(quote.id)
    return quote


def _apply_verdicts(session: Session, stats: JudgeStats) -> None:
    """Turn "yes" verdicts into duplicate links, earliest quotes first."""
    yes = session.scalars(
        select(DuplicateCheck)
        .where(DuplicateCheck.verdict.is_(True))
        .order_by(DuplicateCheck.quote_id, DuplicateCheck.distance, DuplicateCheck.id)
    )
    for check in yes:
        quote = session.get_one(Quote, check.quote_id)
        if quote.duplicate_of_id is not None:
            continue  # already decided, by an earlier verdict or by code
        root = _root(session, session.get_one(Quote, check.candidate_id))
        if root.id == quote.id:
            continue
        quote.duplicate_of_id = root.id
        quote.duplicate_method = "llm"
        stats.duplicates += 1
        # Anything that pointed at this quote now points at its root: no chains.
        for child in session.scalars(select(Quote).where(Quote.duplicate_of_id == quote.id)):
            child.duplicate_of_id = root.id
    session.flush()


def judge_pending(
    session: Session, llm: LlmClient, *, model: str, run_id: int | None
) -> JudgeStats:
    stats = JudgeStats()
    pending = _pending(session)
    for start in range(0, len(pending), BATCH_SIZE):
        batch = pending[start : start + BATCH_SIZE]
        user, local_ids = build_user_message(batch)
        try:
            result = llm.structured(
                session,
                purpose=PURPOSE,
                model=model,
                prompt_version=PROMPT_VERSION,
                system=SYSTEM_PROMPT,
                user=user,
                schema=response_schema(local_ids),
                output_type=Verdicts,
                run_id=run_id,
            )
        except BudgetExceeded as exc:
            log.warning("llm_budget_reached", error=str(exc))
            stats.failed["budget"] = stats.failed.get("budget", 0) + 1
            break  # the remaining pairs stay pending
        except LlmError as exc:
            log.error("judge_failed", error=str(exc))
            stats.failed["llm_error"] = stats.failed.get("llm_error", 0) + 1
            continue
        stats.llm_calls += 0 if result.replayed else 1
        stats.replayed += int(result.replayed)
        stats.cost_usd += 0.0 if result.replayed else result.call.cost_usd

        answers: dict[str, Verdict] = {}
        for v in result.parsed.verdicts:
            answers.setdefault(v.pair_id, v)
        for local_id, (check, _, _) in zip(local_ids, batch, strict=True):
            stats.pairs += 1
            answer = answers.get(local_id)
            if answer is None:
                stats.missing += 1
                continue
            check.verdict = answer.same_statement
            check.reason = answer.reason
            check.llm_call_id = result.call.id
            stats.same += int(answer.same_statement)
            stats.different += int(not answer.same_statement)
        session.flush()
    _apply_verdicts(session, stats)
    log.info("duplicates_judged", **stats.as_dict())
    return stats
