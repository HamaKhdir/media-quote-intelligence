"""Embeddings for claims, behind a small port.

An embedding turns a short text into a vector of numbers so that texts with
similar meaning get nearby vectors, even when their words differ. Claims are
embedded so that later steps can group claims about the same thing.

The `Embedder` port keeps the provider swappable. The default runs a small
local model (fastembed, ONNX on the CPU): no API key, no cost, no network
after the first model download. A hosted provider such as Voyage AI would be
one more class with the same two members.

Each vector is stored with the name of the model that produced it. Vectors
from different models are not comparable, so a model change re-embeds every
claim instead of mixing them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from quotes.db.models import Claim
from quotes.logging import get_logger

log = get_logger(__name__)


class Embedder(Protocol):
    name: str  # provider and model, e.g. "fastembed:BAAI/bge-small-en-v1.5"

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class FastEmbedder:
    """Local embeddings with fastembed; the model loads on first use."""

    def __init__(self, model: str, cache_dir: Path) -> None:
        self.name = f"fastembed:{model}"
        self._model_name = model
        self._cache_dir = cache_dir
        self._model: Any = None

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self._model is None:
            from fastembed import TextEmbedding  # heavy import, only when embedding

            self._model = TextEmbedding(self._model_name, cache_dir=str(self._cache_dir))
        return [[float(x) for x in vector] for vector in self._model.embed(list(texts))]


def claim_text(claim: Claim) -> str:
    """The text that is embedded: what the claim is about and what it says."""
    return f"{claim.subject}: {claim.value}"


@dataclass
class EmbedStats:
    embedded: int = 0

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def embed_pending(session: Session, embedder: Embedder, *, batch_size: int = 64) -> EmbedStats:
    """Embed claims that have no vector, or a vector from another model."""
    pending = list(
        session.scalars(
            select(Claim)
            .where(or_(Claim.embedding.is_(None), Claim.embedding_model != embedder.name))
            .order_by(Claim.id)
        )
    )
    for start in range(0, len(pending), batch_size):
        batch = pending[start : start + batch_size]
        vectors = embedder.embed([claim_text(c) for c in batch])
        for claim, vector in zip(batch, vectors, strict=True):
            claim.embedding = vector
            claim.embedding_model = embedder.name
            claim.cluster_id = None  # clusters depend on the vectors: regroup
    session.flush()
    stats = EmbedStats(embedded=len(pending))
    log.info("claims_embedded", model=embedder.name, **stats.as_dict())
    return stats
