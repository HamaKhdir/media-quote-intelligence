"""How far the two labellers agree, before any dispute is settled.

Raw agreement flatters a skewed task: if nine answers in ten are "no", two
labellers who always say "no" agree 90% of the time. Cohen's kappa removes
the agreement expected by chance from each labeller's own yes-rate:

    kappa = (observed - expected) / (1 - expected)

1 is perfect agreement, 0 is what chance alone would give, below 0 is worse
than chance.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from quotes.evaluation.gold import Labelled


@dataclass(frozen=True)
class Agreement:
    items: int  # items both labellers answered
    agreed: int
    both_yes: int
    both_no: int
    human_only_yes: int
    model_only_yes: int
    kappa: float | None  # None when chance agreement is already 1 (one answer everywhere)

    @property
    def observed(self) -> float:
        return self.agreed / self.items if self.items else 0.0

    @property
    def disputed(self) -> int:
        return self.items - self.agreed


def cohen_kappa(pairs: Sequence[tuple[bool, bool]]) -> float | None:
    if not pairs:
        return None
    n = len(pairs)
    observed = sum(a == b for a, b in pairs) / n
    first_yes = sum(a for a, _ in pairs) / n
    second_yes = sum(b for _, b in pairs) / n
    expected = first_yes * second_yes + (1 - first_yes) * (1 - second_yes)
    if expected >= 1.0:
        return None
    return (observed - expected) / (1 - expected)


def agreement(items: Sequence[Labelled]) -> Agreement:
    pairs = [
        (item.human, item.model)
        for item in items
        if item.human is not None and item.model is not None
    ]
    return Agreement(
        items=len(pairs),
        agreed=sum(h == m for h, m in pairs),
        both_yes=sum(h and m for h, m in pairs),
        both_no=sum(not h and not m for h, m in pairs),
        human_only_yes=sum(h and not m for h, m in pairs),
        model_only_yes=sum(m and not h for h, m in pairs),
        kappa=cohen_kappa(pairs),
    )
