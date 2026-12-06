"""Claim extraction: one structured claim per verified quote, written by the LLM.

A claim states what a quote asserts in a comparable form, for example
{subject: "US-Russia peace talks", key: "talks status", claim_type: forecast,
value: "to start next week"}. Claims let later steps group quotes about the
same matter and decide which ones newer facts have overtaken.

Claims are metadata, never quote text: the quote shown in a report is always
the verbatim span found by code. As in selection, the model sees local IDs
(Q1..Qn) that the JSON schema restricts to this article's quotes, and code
keeps the parts that must not depend on the model:
- the as-of date is the article's publication date,
- the topic key is "<allowed topic>.<normalised key>",
- only verified quotes are sent, and a quote that has a claim is never sent again.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from quotes.db.models import Article, Claim, ClaimType, Quote, QuoteStatus
from quotes.llm.client import BudgetExceeded, LlmClient, LlmError
from quotes.logging import get_logger
from quotes.parse.text import plain_text
from quotes.select.quotes import TOPIC_TAGS

log = get_logger(__name__)

PROMPT_FILE = Path(__file__).resolve().parents[1] / "llm" / "prompts" / "extract_claims.v1.md"
SYSTEM_PROMPT = PROMPT_FILE.read_text(encoding="utf-8")
PROMPT_VERSION = "extract_claims.v1+" + hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()[:8]
PURPOSE = "extract_claims"

_NON_KEY = re.compile(r"[^a-z0-9]+")
_MAX_KEY = 60


class ClaimOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quote_id: str
    subject: str
    topic: str
    key: str
    claim_type: ClaimType
    value: str


class ClaimsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[ClaimOut]


def response_schema(local_ids: list[str]) -> dict[str, Any]:
    item = {
        "type": "object",
        "properties": {
            "quote_id": {"type": "string", "enum": local_ids},
            "subject": {"type": "string"},
            "topic": {"type": "string", "enum": list(TOPIC_TAGS)},
            "key": {"type": "string"},
            "claim_type": {"type": "string", "enum": [t.value for t in ClaimType]},
            "value": {"type": "string"},
        },
        "required": ["quote_id", "subject", "topic", "key", "claim_type", "value"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"claims": {"type": "array", "items": item}},
        "required": ["claims"],
        "additionalProperties": False,
    }


def normalise_key(raw: str) -> str:
    """Lowercase snake_case, so equal keys compare equal whatever the model's spelling."""
    key = _NON_KEY.sub("_", raw.lower()).strip("_")[:_MAX_KEY].strip("_")
    return key or "general"


def build_user_message(article: Article, quotes: list[Quote]) -> tuple[str, list[str]]:
    paragraphs = [f"[P{i}] {plain_text(p)}" for i, p in enumerate(article.paragraphs)]
    local_ids = [f"Q{n}" for n in range(1, len(quotes) + 1)]
    lines = [
        f'{local_id} | speaker: {q.speaker or "unknown"} | "{q.text}"'
        for local_id, q in zip(local_ids, quotes, strict=True)
    ]
    message = (
        "<article>\n"
        f"Title: {article.title}\n"
        f"Published: {article.published_at:%Y-%m-%d}\n\n"
        + "\n".join(paragraphs)
        + "\n</article>\n\n<quotes>\n"
        + "\n".join(lines)
        + "\n</quotes>\n\n"
        "Allowed topics: " + ", ".join(TOPIC_TAGS)
    )
    return message, local_ids


@dataclass
class ClaimStats:
    articles: int = 0
    llm_calls: int = 0
    replayed: int = 0
    claims: int = 0
    missing: int = 0  # the model returned no claim for a quote
    empty: int = 0  # the model returned a blank subject or value
    cost_usd: float = 0.0
    failed: dict[str, int] = field(default_factory=dict)

    def add(self, other: ClaimStats) -> None:
        for key in ("articles", "llm_calls", "replayed", "claims", "missing", "empty"):
            setattr(self, key, getattr(self, key) + getattr(other, key))
        self.cost_usd += other.cost_usd

    def as_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        d["cost_usd"] = round(self.cost_usd, 6)
        return d


def pending_quotes(session: Session) -> dict[int, list[Quote]]:
    """Verified quotes without a claim, grouped by article."""
    stmt = (
        select(Quote)
        .outerjoin(Claim, Claim.quote_id == Quote.id)
        .where(Quote.status == QuoteStatus.verified, Claim.id.is_(None))
        .order_by(Quote.article_id, Quote.paragraph_index, Quote.char_start)
    )
    grouped: dict[int, list[Quote]] = {}
    for quote in session.scalars(stmt):
        grouped.setdefault(quote.article_id, []).append(quote)
    return grouped


def extract_for_article(
    session: Session,
    llm: LlmClient,
    article: Article,
    quotes: list[Quote],
    *,
    model: str,
    run_id: int | None,
) -> ClaimStats:
    stats = ClaimStats(articles=1)
    user, local_ids = build_user_message(article, quotes)
    result = llm.structured(
        session,
        purpose=PURPOSE,
        model=model,
        prompt_version=PROMPT_VERSION,
        system=SYSTEM_PROMPT,
        user=user,
        schema=response_schema(local_ids),
        output_type=ClaimsOut,
        run_id=run_id,
    )
    stats.llm_calls, stats.replayed = (0, 1) if result.replayed else (1, 0)
    stats.cost_usd = 0.0 if result.replayed else result.call.cost_usd

    by_local = dict(zip(local_ids, quotes, strict=True))
    returned: dict[str, ClaimOut] = {}
    for c in result.parsed.claims:
        returned.setdefault(c.quote_id, c)  # the first claim per ID wins

    for local_id, quote in by_local.items():
        out = returned.get(local_id)
        if out is None:
            stats.missing += 1
            continue  # stays pending; an identical retry is replayed for free
        if not out.subject.strip() or not out.value.strip():
            stats.empty += 1
            continue
        session.add(
            Claim(
                quote_id=quote.id,
                subject=out.subject.strip(),
                topic_key=f"{out.topic}.{normalise_key(out.key)}",
                claim_type=out.claim_type,
                value=out.value.strip(),
                as_of=quote.publication_date,
                llm_call_id=result.call.id,
            )
        )
        stats.claims += 1
    return stats


def extract_pending_claims(
    session: Session, llm: LlmClient, *, model: str, run_id: int | None
) -> ClaimStats:
    total = ClaimStats()
    for article_id, quotes in pending_quotes(session).items():
        article = session.get_one(Article, article_id)
        try:
            stats = extract_for_article(session, llm, article, quotes, model=model, run_id=run_id)
        except BudgetExceeded as exc:
            log.warning("llm_budget_reached", error=str(exc))
            total.failed["budget"] = total.failed.get("budget", 0) + 1
            break  # stop spending; the remaining quotes stay pending
        except LlmError as exc:
            log.error("claims_failed", article_id=article_id, error=str(exc))
            total.failed["llm_error"] = total.failed.get("llm_error", 0) + 1
            continue
        total.add(stats)
        session.flush()
    log.info("claims_extracted", **total.as_dict())
    return total
