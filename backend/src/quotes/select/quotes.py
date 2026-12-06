"""Select material quotes and key statements: the LLM judges candidates by ID only.

Flow for one article
1. Code numbers the article's candidates C1..Cn (local IDs; database IDs are
   never shown to the model).
2. The model receives the article (as data, inside tags) and the candidate
   list, and returns one decision per ID. The JSON schema restricts IDs to
   exactly this article's list, so an invented ID is impossible.
3. Code maps decisions back to candidates. Quote text is never taken from
   the model. The speaker the model names is kept only if that exact string
   occurs in the article; otherwise it is discarded (LLM proposes, code verifies).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from quotes.db.models import Article, QuoteCandidate
from quotes.llm.client import BudgetExceeded, LlmClient, LlmError
from quotes.logging import get_logger
from quotes.parse.text import plain_text

log = get_logger(__name__)

PROMPT_FILE = Path(__file__).resolve().parents[1] / "llm" / "prompts" / "select_quotes.v2.md"
SYSTEM_PROMPT = PROMPT_FILE.read_text(encoding="utf-8")
# The version names the prompt file and pins its exact content: editing the
# prompt without bumping the file name still produces a new version string.
PROMPT_VERSION = "select_quotes.v2+" + hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()[:8]
PURPOSE = "select_quotes"

TOPIC_TAGS = (
    "war_intensity",
    "frontline",
    "international_support",
    "peace_initiatives",
    "sanctions",
    "resources",
    "energy",
    "hybrid_threats",
    "nuclear",
    "domestic_politics",
    "humanitarian",
    "economy",
)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    on_topic: bool
    material: bool
    self_explanatory: bool
    speaker: str | None
    speaker_role: str | None
    topic_tags: list[str]
    reason: str


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decisions: list[Decision]


def _nullable_string() -> dict[str, Any]:
    return {"anyOf": [{"type": "string"}, {"type": "null"}]}


def response_schema(local_ids: list[str]) -> dict[str, Any]:
    decision = {
        "type": "object",
        "properties": {
            "candidate_id": {"type": "string", "enum": local_ids},
            "on_topic": {"type": "boolean"},
            "material": {"type": "boolean"},
            "self_explanatory": {"type": "boolean"},
            "speaker": _nullable_string(),
            "speaker_role": _nullable_string(),
            "topic_tags": {"type": "array", "items": {"type": "string", "enum": list(TOPIC_TAGS)}},
            "reason": {"type": "string"},
        },
        "required": [
            "candidate_id",
            "on_topic",
            "material",
            "self_explanatory",
            "speaker",
            "speaker_role",
            "topic_tags",
            "reason",
        ],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"decisions": {"type": "array", "items": decision}},
        "required": ["decisions"],
        "additionalProperties": False,
    }


def build_user_message(
    article: Article, source_name: str, candidates: list[QuoteCandidate]
) -> tuple[str, list[str]]:
    paragraphs = [f"[P{i}] {plain_text(p)}" for i, p in enumerate(article.paragraphs)]
    lines = []
    local_ids = []
    for n, c in enumerate(candidates, start=1):
        local_id = f"C{n}"
        local_ids.append(local_id)
        hint = c.speaker_guess or "unknown"
        kind = "statement" if c.kind == "statement" else "quote"
        lines.append(
            f"{local_id} | {kind} | paragraph P{c.paragraph_index} | "
            f'speaker hint: {hint} | "{c.text}"'
        )
    message = (
        "<article>\n"
        f"Title: {article.title}\n"
        f"Source: {source_name}\n"
        f"Published: {article.published_at:%Y-%m-%d}\n\n"
        + "\n".join(paragraphs)
        + "\n</article>\n\n<candidates>\n"
        + "\n".join(lines)
        + "\n</candidates>\n\n"
        "Allowed topic_tags: " + ", ".join(TOPIC_TAGS)
    )
    return message, local_ids


def verify_speaker(speaker: str | None, article_text: str) -> str | None:
    """Keep the model's speaker only if it is literally present in the article."""
    if speaker and speaker.strip() and speaker.strip() in article_text:
        return speaker.strip()
    return None


@dataclass
class SelectStats:
    articles: int = 0
    llm_calls: int = 0
    replayed: int = 0
    candidates_judged: int = 0
    selected: int = 0
    missing_decisions: int = 0
    speakers_rejected: int = 0
    cost_usd: float = 0.0
    failed: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        d["cost_usd"] = round(self.cost_usd, 6)
        return d


def pending_article_ids(session: Session) -> list[int]:
    stmt = (
        select(QuoteCandidate.article_id)
        .where(QuoteCandidate.selection_llm_call_id.is_(None))
        .distinct()
        .order_by(QuoteCandidate.article_id)
    )
    return list(session.scalars(stmt))


def select_for_article(
    session: Session, llm: LlmClient, article: Article, *, model: str, run_id: int | None
) -> SelectStats:
    stats = SelectStats(articles=1)
    candidates = list(
        session.scalars(
            select(QuoteCandidate)
            .where(
                QuoteCandidate.article_id == article.id,
                # Judged candidates are never sent again (no double cost, and an
                # earlier decision is never silently replaced).
                QuoteCandidate.selection_llm_call_id.is_(None),
            )
            .order_by(QuoteCandidate.paragraph_index, QuoteCandidate.char_start)
        )
    )
    if not candidates:
        return stats
    user, local_ids = build_user_message(article, article.source.name, candidates)
    result = llm.structured(
        session,
        purpose=PURPOSE,
        model=model,
        prompt_version=PROMPT_VERSION,
        system=SYSTEM_PROMPT,
        user=user,
        schema=response_schema(local_ids),
        output_type=Selection,
        run_id=run_id,
    )
    stats.llm_calls, stats.replayed = (0, 1) if result.replayed else (1, 0)
    stats.cost_usd = 0.0 if result.replayed else result.call.cost_usd

    by_local = dict(zip(local_ids, candidates, strict=True))
    decided: dict[str, Decision] = {}
    for d in result.parsed.decisions:
        if d.candidate_id in by_local and d.candidate_id not in decided:
            decided[d.candidate_id] = d

    article_text = "\n".join([article.title, *(plain_text(p) for p in article.paragraphs)])
    for local_id, cand in by_local.items():
        cand.selection_llm_call_id = result.call.id
        decision = decided.get(local_id)
        if decision is None:
            stats.missing_decisions += 1
            cand.selected = False
            cand.selection = {"local_id": local_id, "missing": True}
            continue
        speaker = verify_speaker(decision.speaker, article_text)
        role = verify_speaker(decision.speaker_role, article_text)
        if decision.speaker and speaker is None:
            stats.speakers_rejected += 1
        cand.selected = decision.on_topic and decision.material and decision.self_explanatory
        cand.selection = {
            "local_id": local_id,
            "on_topic": decision.on_topic,
            "material": decision.material,
            "self_explanatory": decision.self_explanatory,
            "speaker": speaker,
            "speaker_role": role,
            "speaker_proposed": decision.speaker,
            "topic_tags": sorted(set(decision.topic_tags)),
            "reason": decision.reason,
        }
        stats.candidates_judged += 1
        stats.selected += int(cand.selected)
    return stats


def select_pending(
    session: Session, llm: LlmClient, *, model: str, run_id: int | None, limit: int | None = None
) -> SelectStats:
    total = SelectStats()
    for article_id in pending_article_ids(session)[:limit]:
        article = session.get_one(Article, article_id)
        try:
            s = select_for_article(session, llm, article, model=model, run_id=run_id)
        except BudgetExceeded as exc:
            log.warning("llm_budget_reached", error=str(exc))
            total.failed["budget"] = total.failed.get("budget", 0) + 1
            break  # stop spending; the remaining articles stay pending for tomorrow
        except LlmError as exc:
            log.error("selection_failed", article_id=article_id, error=str(exc))
            total.failed["llm_error"] = total.failed.get("llm_error", 0) + 1
            continue
        for key in (
            "articles",
            "llm_calls",
            "replayed",
            "candidates_judged",
            "selected",
            "missing_decisions",
            "speakers_rejected",
        ):
            setattr(total, key, getattr(total, key) + getattr(s, key))
        total.cost_usd += s.cost_usd
        session.flush()
    return total
