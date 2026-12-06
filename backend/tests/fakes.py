"""Test doubles shared by several test modules: no network, no cost."""

from __future__ import annotations

import json
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

from quotes.llm.client import LlmClient


class FakeMessages:
    """Stands in for `anthropic.Anthropic().messages`: replies in order, records calls."""

    def __init__(self, replies: list[dict[str, Any]], stop_reason: str = "end_turn") -> None:
        self.replies = replies
        self.stop_reason = stop_reason
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        body = self.replies[len(self.calls) - 1]
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            content=[SimpleNamespace(type="text", text=json.dumps(body))],
            usage=SimpleNamespace(
                input_tokens=2_000,
                output_tokens=400,
                cache_read_input_tokens=0,
                cache_creation_input_tokens=0,
            ),
            _request_id="req_test",
        )


def fake_llm(
    replies: list[dict[str, Any]], *, budget: float = 1.0, stop: str = "end_turn"
) -> LlmClient:
    messages = FakeMessages(replies, stop)
    return LlmClient(None, daily_budget_usd=budget, client=SimpleNamespace(messages=messages))  # type: ignore[arg-type]


def sent_calls(llm: LlmClient) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = llm.client.messages.calls  # type: ignore[attr-defined]
    return calls


class FakeEmbedder:
    """Deterministic 3-dimensional vectors derived from the text length."""

    def __init__(self, name: str = "fake:v1") -> None:
        self.name = name
        self.batches: list[list[str]] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.batches.append(list(texts))
        return [[float(len(t)), 1.0, 0.0] for t in texts]
