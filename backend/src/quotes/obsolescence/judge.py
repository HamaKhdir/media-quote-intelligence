"""Obsolescence judge: the LLM answers "has the newer quote overtaken the older?".

Code has already chosen each pair (find.py). The model sees pairs as P1..Pn,
restricted by the JSON schema, writes its reason first and then a yes/no
verdict. It never writes or edits quote text.

Code applies a "yes" only if the pair still obeys the rules: the newer quote
is strictly newer, verified and shown. Anything else is refused and counted,
and the older quote stays in the report. Supersession is monotonic: once
set it is never cleared, so reports on later days cannot contradict it.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from quotes.db.models import ObsolescenceCheck, Quote, QuoteStatus
from quotes.llm.client import BudgetExceeded, LlmClient, LlmError
from quotes.logging import get_logger
from quotes.obsolescence.find import on_a_later_day

log = get_logger(__name__)

PROMPT_FILE = Path(__file__).resolve().parents[1] / "llm" / "prompts" / "judge_obsolete.v1.md"
SYSTEM_PROMPT = PROMPT_FILE.read_text(encoding="utf-8")
PROMPT_VERSION = "judge_obsolete.v1+" + hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()[:8]
PURPOSE = "judge_obsolete"
BATCH_SIZE = 15


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pair_id: str
    reason: str  # before the verdict, so the model reasons first, then decides
    superseded: bool


class Verdicts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdicts: list[Verdict]


def response_schema(local_ids: list[str]) -> dict[str, Any]:
    item = {
        "type": "object",
        "properties": {
            "pair_id": {"type": "string", "enum": local_ids},
            "reason": {"type": "string"},
            "superseded": {"type": "boolean"},
        },
        "required": ["pair_id", "reason", "superseded"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"verdicts": {"type": "array", "items": item}},
        "required": ["verdicts"],
        "additionalProperties": False,
    }


def _describe(q: Quote) -> str:
    return (
        f"{q.publication_date:%Y-%m-%d} | speaker: {q.speaker or 'unknown'} | "
        f'article: "{q.article_title}"\n    "{q.text}"'
    )


Pair = tuple[ObsolescenceCheck, Quote, Quote]  # (check, older, newer)


def build_user_message(pairs: list[Pair]) -> tuple[str, list[str]]:
    local_ids = [f"P{n}" for n in range(1, len(pairs) + 1)]
    blocks = [
        f"{local_id}\n  OLDER: {_describe(older)}\n  NEWER: {_describe(newer)}"
        for local_id, (_, older, newer) in zip(local_ids, pairs, strict=True)
    ]
    return "<pairs>\n" + "\n\n".join(blocks) + "\n</pairs>", local_ids


@dataclass
class JudgeStats:
    pairs: int = 0
    llm_calls: int = 0
    replayed: int = 0
    yes: int = 0
    no: int = 0
    missing: int = 0
    superseded: int = 0
    refused: int = 0  # a "yes" that broke the rules and was not applied
    cost_usd: float = 0.0
    failed: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        d["cost_usd"] = round(self.cost_usd, 6)
        return d


def _pending(session: Session) -> list[Pair]:
    checks = session.scalars(
        select(ObsolescenceCheck)
        .where(ObsolescenceCheck.verdict.is_(None))
        .order_by(ObsolescenceCheck.id)
    )
    pairs = []
    for check in checks:
        older = session.get_one(Quote, check.quote_id)
        if older.superseded_by_id is None:  # already decided: no need to pay again
            pairs.append((check, older, session.get_one(Quote, check.newer_id)))
    return pairs


def may_supersede(older: Quote, newer: Quote) -> bool:
    """The deterministic guard on every "yes"."""
    return (
        newer.id != older.id
        and on_a_later_day(older.publication_date, newer.publication_date)
        and newer.status == QuoteStatus.verified
        and newer.duplicate_of_id is None
    )


def _apply(session: Session, pairs: list[Pair], stats: JudgeStats) -> None:
    """Apply this run's "yes" verdicts: the nearest valid newer quote wins."""
    yes = sorted((p for p in pairs if p[0].verdict is True), key=lambda p: (p[0].distance, p[0].id))
    for _check, older, newer in yes:
        if older.superseded_by_id is not None:
            continue
        if not may_supersede(older, newer):
            stats.refused += 1
            log.warning("supersession_refused", quote_id=older.id, newer_id=newer.id)
            continue
        older.superseded_by_id = newer.id
        stats.superseded += 1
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
            log.error("obsolescence_judge_failed", error=str(exc))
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
            check.verdict = answer.superseded
            check.reason = answer.reason
            check.llm_call_id = result.call.id
            stats.yes += int(answer.superseded)
            stats.no += int(not answer.superseded)
        session.flush()
    _apply(session, pending, stats)
    log.info("obsolescence_judged", **stats.as_dict())
    return stats
