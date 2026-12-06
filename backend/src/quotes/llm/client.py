"""The only gateway to a language model in this codebase.

Every request is recorded in `llm_calls` with its purpose, model, prompt
version, input hash, token usage, cost and latency. Two guards run before
any request is sent:

- Replay: an identical request (same model, prompt version and input hash)
  that already succeeded is answered from the database. Re-running the
  pipeline is free and reproducible.
- Budget: if today's recorded spend has reached the daily budget, the call
  is refused before any money is spent.

Responses are constrained with JSON-schema structured outputs and then
validated again with pydantic, so malformed output can never reach the
pipeline.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from datetime import time as dtime
from typing import Any, Literal, TypeVar

import anthropic
from anthropic.types import MessageParam, OutputConfigParam
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from quotes.db.models import LlmCall
from quotes.logging import get_logger

log = get_logger(__name__)

T = TypeVar("T", bound=BaseModel)

# USD per million tokens, Claude API first-party rates (checked 2026-12-06).
# Haiku 5.5 has a second, higher rate card for prompts above 100K tokens.
PRICES: dict[str, dict[str, float]] = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "input_long": 0.50, "output_long": 2.50},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00},
}
CACHE_READ_MULTIPLIER = 0.1
CACHE_WRITE_MULTIPLIER = 1.25
LONG_PROMPT_TOKENS = 100_000


class LlmError(RuntimeError):
    pass


class BudgetExceeded(LlmError):
    pass


@dataclass(frozen=True)
class LlmResult[T: BaseModel]:
    parsed: T
    call: LlmCall
    replayed: bool


def cost_usd(model: str, usage: dict[str, int]) -> float:
    price = PRICES.get(model)
    if price is None:
        raise LlmError(f"no price configured for model {model!r}")
    prompt_tokens = (
        usage.get("input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
    )
    long_prompt = prompt_tokens > LONG_PROMPT_TOKENS and "input_long" in price
    per_token_in = price["input_long" if long_prompt else "input"] / 1_000_000
    per_token_out = price["output_long" if long_prompt else "output"] / 1_000_000
    return (
        usage.get("input_tokens", 0) * per_token_in
        + usage.get("cache_creation_input_tokens", 0) * per_token_in * CACHE_WRITE_MULTIPLIER
        + usage.get("cache_read_input_tokens", 0) * per_token_in * CACHE_READ_MULTIPLIER
        + usage.get("output_tokens", 0) * per_token_out
    )


def spent_today(session: Session, now: datetime | None = None) -> float:
    now = now or datetime.now(UTC)
    start = datetime.combine(now.date(), dtime.min, tzinfo=UTC)
    total = session.scalar(select(func.sum(LlmCall.cost_usd)).where(LlmCall.created_at >= start))
    return float(total or 0.0)


def input_hash(
    model: str, prompt_version: str, system: str, user: str, schema: dict[str, Any]
) -> str:
    payload = json.dumps(
        {
            "model": model,
            "prompt": prompt_version,
            "system": system,
            "user": user,
            "schema": schema,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class LlmClient:
    def __init__(
        self,
        api_key: str | None,
        *,
        daily_budget_usd: float,
        client: anthropic.Anthropic | None = None,
    ) -> None:
        self._client = client
        self._api_key = api_key
        self.daily_budget_usd = daily_budget_usd

    @property
    def client(self) -> anthropic.Anthropic:
        if self._client is None:
            if not self._api_key:
                raise LlmError("QUOTES_ANTHROPIC_API_KEY is not set")
            self._client = anthropic.Anthropic(api_key=self._api_key, timeout=120.0)
        return self._client

    def structured(
        self,
        session: Session,
        *,
        purpose: str,
        model: str,
        prompt_version: str,
        system: str,
        user: str,
        schema: dict[str, Any],
        output_type: type[T],
        run_id: int | None,
        effort: Literal["low", "medium", "high", "xhigh", "max"] = "low",
        max_tokens: int = 16_000,
    ) -> LlmResult[T]:
        digest = input_hash(model, prompt_version, system, user, schema)

        cached = session.scalar(
            select(LlmCall)
            .where(
                LlmCall.input_sha256 == digest,
                LlmCall.model == model,
                LlmCall.prompt_version == prompt_version,
            )
            .order_by(LlmCall.id.desc())
        )
        if cached is not None and cached.response.get("ok"):
            log.info("llm_replayed", purpose=purpose, llm_call_id=cached.id)
            return LlmResult(output_type.model_validate(cached.response["parsed"]), cached, True)

        spent = spent_today(session)
        if spent >= self.daily_budget_usd:
            raise BudgetExceeded(
                f"daily LLM budget reached: ${spent:.4f} of ${self.daily_budget_usd:.2f}"
            )

        started = time.monotonic()
        try:
            messages: list[MessageParam] = [{"role": "user", "content": user}]
            output_config: OutputConfigParam = {
                "effort": effort,
                "format": {"type": "json_schema", "schema": schema},
            }
            message = self.client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
                output_config=output_config,
            )
        except anthropic.APIStatusError as exc:
            # The SDK has already retried transient errors (429, 5xx).
            raise LlmError(f"{purpose}: API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LlmError(f"{purpose}: connection error: {exc}") from exc
        latency_ms = int((time.monotonic() - started) * 1000)

        usage = {
            "input_tokens": message.usage.input_tokens or 0,
            "output_tokens": message.usage.output_tokens or 0,
            "cache_read_input_tokens": message.usage.cache_read_input_tokens or 0,
            "cache_creation_input_tokens": message.usage.cache_creation_input_tokens or 0,
        }
        call = LlmCall(
            run_id=run_id,
            purpose=purpose,
            model=model,
            prompt_version=prompt_version,
            input_sha256=digest,
            input_tokens=usage["input_tokens"],
            output_tokens=usage["output_tokens"],
            cache_read_tokens=usage["cache_read_input_tokens"],
            cost_usd=cost_usd(model, usage),
            latency_ms=latency_ms,
            response={
                "ok": False,
                "stop_reason": message.stop_reason,
                "request_id": getattr(message, "_request_id", None),
            },
        )
        session.add(call)
        session.flush()  # the call and its cost are recorded even if parsing fails below

        if message.stop_reason != "end_turn":
            raise LlmError(f"{purpose}: unexpected stop_reason {message.stop_reason!r}")
        text = next((b.text for b in message.content if b.type == "text"), None)
        if text is None:
            raise LlmError(f"{purpose}: response has no text block")
        try:
            parsed = output_type.model_validate_json(text)
        except ValidationError as exc:
            call.response = {**call.response, "raw": text, "error": str(exc)[:2000]}
            raise LlmError(f"{purpose}: response failed validation") from exc

        call.response = {**call.response, "ok": True, "parsed": parsed.model_dump(mode="json")}
        log.info(
            "llm_called",
            purpose=purpose,
            llm_call_id=call.id,
            model=model,
            input_tokens=usage["input_tokens"],
            output_tokens=usage["output_tokens"],
            cost_usd=round(call.cost_usd, 6),
            latency_ms=latency_ms,
        )
        return LlmResult(parsed, call, False)
