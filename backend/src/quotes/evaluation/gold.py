"""The gold set: items with two independent labels and a final answer.

Files are JSON Lines under ``eval/gold/``. They hold no article text, only
URLs and character offsets, so the labels can be published while the scraped
content stays local. Once complete, the files are locked by hash: a result is
only comparable with another if both were measured against the same gold set.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from quotes.config import REPO_ROOT

GOLD_DIR = REPO_ROOT / "eval" / "gold"
LOCK_FILE = "LOCK.json"


class GoldError(ValueError):
    """A gold file that cannot be trusted: bad line, duplicate ID, changed after locking."""


class Labelled(BaseModel):
    """One question with the answers of both labellers.

    ``final`` is the answer the system is measured against. Where the two
    labellers agree it must be their answer; only a disagreement is settled
    by hand.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    human: bool | None = None
    model: bool | None = None
    final: bool | None = None
    note: str = ""

    @model_validator(mode="after")
    def _final_follows_agreement(self) -> Self:
        if self.final is None:
            return self
        if self.human is None or self.model is None:
            raise ValueError("final is set before both labellers have answered")
        if self.human == self.model and self.final != self.human:
            raise ValueError("final differs from an answer both labellers gave")
        return self

    @property
    def disputed(self) -> bool:
        return self.human is not None and self.model is not None and self.human != self.model


class Span(BaseModel):
    """A passage of a stored article, by position rather than by text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    article_url: str
    paragraph: int = Field(ge=0)
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if self.end <= self.start:
            raise ValueError("a span must end after it starts")
        return self


class ArticleItem(Labelled):
    """Task 1: is this article relevant?"""

    url: str
    title: str
    # Where discovery listed it and when; the channel is an input of the rules.
    discovered_via: str = ""
    listed: date | None = None


class PassageItem(Labelled):
    """Task 2: is this passage a material quote?"""

    span: Span
    # False for a passage the labeller added because code never offered it.
    found_by_code: bool = True


class PairItem(Labelled):
    """Tasks 3 and 4: does ``second`` supersede, or repeat, ``first``?"""

    first: Span
    second: Span


FILES: dict[str, type[Labelled]] = {
    "articles.jsonl": ArticleItem,
    "passages.jsonl": PassageItem,
    "obsolescence.jsonl": PairItem,
    "duplicates.jsonl": PairItem,
}


def load[T: Labelled](path: Path, kind: type[T]) -> list[T]:
    items: list[T] = []
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = kind.model_validate_json(line)
        except ValidationError as exc:
            reason = exc.errors()[0]["msg"]
            raise GoldError(f"{path.name} line {number}: {reason}") from exc
        if item.id in seen:
            raise GoldError(f"{path.name} line {number}: duplicate id {item.id}")
        seen.add(item.id)
        items.append(item)
    return items


def save(path: Path, items: Sequence[Labelled]) -> None:
    lines = [item.model_dump_json() for item in items]
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


def is_complete(items: Sequence[Labelled]) -> bool:
    return bool(items) and all(item.final is not None for item in items)


def fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def lock(gold_dir: Path = GOLD_DIR) -> dict[str, str]:
    """Record the hash of every complete gold file; refuse an incomplete one."""
    hashes: dict[str, str] = {}
    for name, kind in FILES.items():
        path = gold_dir / name
        if not path.exists():
            continue
        if not is_complete(load(path, kind)):
            raise GoldError(f"{name}: not every item has a final answer")
        hashes[name] = fingerprint(path)
    (gold_dir / LOCK_FILE).write_text(json.dumps(hashes, indent=2) + "\n", encoding="utf-8")
    return hashes


def check_lock(gold_dir: Path = GOLD_DIR) -> dict[str, str]:
    """The locked hashes, after confirming that no locked file has changed."""
    lock_path = gold_dir / LOCK_FILE
    if not lock_path.exists():
        raise GoldError("the gold set is not locked yet")
    hashes: dict[str, str] = json.loads(lock_path.read_text(encoding="utf-8"))
    for name, expected in hashes.items():
        path = gold_dir / name
        if not path.exists() or fingerprint(path) != expected:
            raise GoldError(f"{name}: changed after the gold set was locked")
    return hashes
