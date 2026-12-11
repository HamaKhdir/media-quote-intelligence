"""Precision and recall from a small, stratified sample, with honest intervals.

A gold sample is drawn in groups (strata), and a group may be sampled more
heavily than its share of the real data: all 13 pairs the judge called
duplicates, but only 17 of the 101 it kept apart. Counted as they stand, the
sample overstates the heavy groups. Each item therefore stands for
``population / sampled`` real items of its group, and the rates are computed
from those weighted counts.

Two kinds of interval are reported:

- Wilson score intervals on the raw sample counts: the textbook interval for
  a proportion, well-behaved for small samples and rates near 0 or 1.
- Conservative bounds for the weighted rates. In every group, the share of
  gold yeses among the items the system said yes to, and among those it said
  no to, gets its own Wilson interval (none if the whole group was taken);
  the low bound of recall combines the fewest true yeses with the most
  misses that those intervals allow, and so on. The bounds are wider
  than a 95% interval, on purpose: a resampling interval would claim
  certainty where a group showed no error only because few of its items were
  drawn (no miss among 16 of 374 refused articles does not prove there is none).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

Interval = tuple[float, float]

Z95 = 1.959964


@dataclass(frozen=True)
class Stratum:
    """One group of the sample: how many real items it stands for, and its items.

    Each item is ``(system, gold)``: what the system decided and the final answer.
    """

    name: str
    population: int
    items: tuple[tuple[bool, bool], ...]

    @property
    def weight(self) -> float:
        return self.population / len(self.items) if self.items else 0.0


@dataclass(frozen=True)
class Counts:
    tp: float = 0.0
    fp: float = 0.0
    fn: float = 0.0
    tn: float = 0.0

    @property
    def precision(self) -> float | None:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else None

    @property
    def recall(self) -> float | None:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else None

    @property
    def accuracy(self) -> float | None:
        total = self.tp + self.fp + self.fn + self.tn
        return (self.tp + self.tn) / total if total else None


def count(items: Sequence[tuple[bool, bool]], weight: float = 1.0) -> Counts:
    tp = sum(1 for s, g in items if s and g)
    fp = sum(1 for s, g in items if s and not g)
    fn = sum(1 for s, g in items if not s and g)
    tn = sum(1 for s, g in items if not s and not g)
    return Counts(tp * weight, fp * weight, fn * weight, tn * weight)


def raw_counts(strata: Sequence[Stratum]) -> Counts:
    return count([item for stratum in strata for item in stratum.items])


def weighted_counts(strata: Sequence[Stratum]) -> Counts:
    parts = [count(s.items, s.weight) for s in strata]
    return Counts(
        sum(p.tp for p in parts),
        sum(p.fp for p in parts),
        sum(p.fn for p in parts),
        sum(p.tn for p in parts),
    )


def wilson(successes: float, total: float) -> Interval | None:
    if total <= 0:
        return None
    p = successes / total
    denominator = 1 + Z95**2 / total
    centre = (p + Z95**2 / (2 * total)) / denominator
    half = Z95 * math.sqrt(p * (1 - p) / total + Z95**2 / (4 * total**2)) / denominator
    return (max(0.0, centre - half), min(1.0, centre + half))


def outcomes(stratum: Stratum) -> tuple[int, int, int, int]:
    items = stratum.items
    return (
        sum(1 for s, g in items if s and g),
        sum(1 for s, g in items if s and not g),
        sum(1 for s, g in items if not s and g),
        sum(1 for s, g in items if not s and not g),
    )


def _gold_yes_bounds(stratum: Stratum, system: bool) -> tuple[float, Interval]:
    """For the items of a group with one system decision: their estimated real number,
    and bounds on the share of them that are yes in the gold set."""
    chosen = [gold for decided, gold in stratum.items if decided == system]
    if not chosen:
        return 0.0, (0.0, 0.0)
    real = stratum.population * len(chosen) / len(stratum.items)
    hits = sum(chosen)
    if len(stratum.items) >= stratum.population:  # the whole group was taken
        return real, (hits / len(chosen), hits / len(chosen))
    return real, wilson(hits, len(chosen)) or (0.0, 1.0)


def weighted_bounds(strata: Sequence[Stratum]) -> dict[str, Interval | None]:
    """Conservative bounds of weighted precision and recall (see the module docstring).

    Only an outcome the system's decisions allow is bounded: a group in which
    the system said no to everything can hide missed items, never false yeses.
    """
    said_yes = [_gold_yes_bounds(s, True) for s in strata]
    said_no = [_gold_yes_bounds(s, False) for s in strata]
    yes_total = sum(real for real, _ in said_yes)
    tp = [sum(real * bounds[side] for real, bounds in said_yes) for side in (0, 1)]
    fn = [sum(real * bounds[side] for real, bounds in said_no) for side in (0, 1)]
    precision = (tp[0] / yes_total, tp[1] / yes_total) if yes_total else None
    recall = None
    if tp[0] + fn[1] and tp[1] + fn[0]:
        recall = (tp[0] / (tp[0] + fn[1]), tp[1] / (tp[1] + fn[0]))
    return {"precision": precision, "recall": recall}


@dataclass(frozen=True)
class TaskResult:
    task: str
    strata: tuple[Stratum, ...]
    raw: Counts
    weighted: Counts
    raw_precision_ci: Interval | None
    raw_recall_ci: Interval | None
    weighted_ci: dict[str, Interval | None]

    @property
    def items(self) -> int:
        return sum(len(s.items) for s in self.strata)


def evaluate(task: str, strata: Sequence[Stratum]) -> TaskResult:
    raw = raw_counts(strata)
    return TaskResult(
        task=task,
        strata=tuple(strata),
        raw=raw,
        weighted=weighted_counts(strata),
        raw_precision_ci=wilson(raw.tp, raw.tp + raw.fp),
        raw_recall_ci=wilson(raw.tp, raw.tp + raw.fn),
        weighted_ci=weighted_bounds(strata),
    )
