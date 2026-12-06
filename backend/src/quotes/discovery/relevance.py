"""Deterministic relevance scoring for discovered articles.

Rules live in config/relevance_rules.yaml so they can be reviewed, versioned
and tuned against the evaluation set without touching code. The result
carries the ids of the rules that fired, which makes every decision auditable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from quotes.config import REPO_ROOT

DEFAULT_RULES_PATH = REPO_ROOT / "config" / "relevance_rules.yaml"

Field_ = Literal["title", "summary", "url", "discovered_via"]


class Rule(BaseModel):
    id: str
    field: Field_
    pattern: str
    weight: int
    description: str | None = None


class RuleSet(BaseModel):
    version: int
    threshold: int
    rules: list[Rule] = Field(min_length=1)


@dataclass(frozen=True)
class RelevanceResult:
    score: int
    matched_rules: tuple[str, ...]
    relevant: bool
    rules_version: int


class RelevanceScorer:
    def __init__(self, ruleset: RuleSet) -> None:
        self.ruleset = ruleset
        # Word boundaries stop "russian" rules matching inside unrelated words,
        # and compiling once keeps scoring fast on thousands of sitemap entries.
        self._compiled = [
            (rule, re.compile(rf"\b(?:{rule.pattern})", re.IGNORECASE)) for rule in ruleset.rules
        ]

    def score(
        self, *, title: str, url: str, summary: str = "", discovered_via: str = ""
    ) -> RelevanceResult:
        values = {"title": title, "url": url, "summary": summary, "discovered_via": discovered_via}
        matched = [rule for rule, rx in self._compiled if rx.search(values[rule.field])]
        total = sum(r.weight for r in matched)
        return RelevanceResult(
            score=total,
            matched_rules=tuple(r.id for r in matched),
            relevant=total >= self.ruleset.threshold,
            rules_version=self.ruleset.version,
        )


def load_ruleset(path: Path = DEFAULT_RULES_PATH) -> RuleSet:
    return RuleSet.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


@lru_cache
def default_scorer() -> RelevanceScorer:
    return RelevanceScorer(load_ruleset())
