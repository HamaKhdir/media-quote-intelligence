"""Measure the pipeline against the locked gold set.

For every gold item the system's own decision is read back from where the
pipeline recorded it, then compared with the final answer:

- articles: the relevance rules, re-applied to the listed title, URL and
  channel (refused articles are not stored, so their decision is recomputed);
- passages: whether the model selected the candidate;
- obsolescence: the judge's verdict on the pair;
- duplicates: the judge's verdict, or the exact-text rule.

Every item is also put back in the sampling group it was drawn from, and the
group sizes are checked against SAMPLE.json: if the data has moved since the
sample was drawn, the result says so instead of silently weighting wrongly.
No language model is called.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from quotes.config import REPO_ROOT
from quotes.db.models import DuplicateCheck, ObsolescenceCheck, Quote, QuoteCandidate
from quotes.discovery.relevance import RelevanceScorer
from quotes.evaluation.agreement import Agreement, agreement
from quotes.evaluation.gold import (
    FILES,
    GOLD_DIR,
    ArticleItem,
    Labelled,
    PairItem,
    PassageItem,
    Span,
    check_lock,
    load,
)
from quotes.evaluation.label import article_of
from quotes.evaluation.metrics import Interval, Stratum, TaskResult, evaluate, outcomes
from quotes.evaluation.sample import MANIFEST

RESULTS_DIR = REPO_ROOT / "eval" / "results"

NOTES = {
    "articles": (
        "The system's decision is re-derived from the listed title, URL and channel with the"
        " current rules; refused articles are never stored. Recall covers only articles the"
        " discovery channels listed on the day of the sample."
    ),
    "passages": (
        "Measures selection among the passages the code extracted, in every candidate of 12"
        " random articles. Passages the extractor never offered count as misses only if the"
        " labeller added them; none were added."
    ),
    "obsolescence": (
        "The 'judged current' group is the 40 closest pairs, the hardest cases, not a random"
        " draw: weighting them as typical of all such pairs makes the weighted recall a"
        " pessimistic estimate."
    ),
    "duplicates": (
        "Only pairs the system compared (or matched by exact text) can be sampled; duplicates"
        " it never compared are not measured."
    ),
}


@dataclass
class Measured:
    result: TaskResult
    agreement: Agreement
    # Group -> (sampled per SAMPLE.json, found now); differ if the data moved.
    groups: dict[str, tuple[int, int]] = field(default_factory=dict)
    unknown: int = 0  # items whose system decision could not be found

    @property
    def groups_match(self) -> bool:
        return all(expected == found for expected, found in self.groups.values())


# ------------------------------------------------------ system decisions ---


def quote_at(session: Session, span: Span) -> Quote | None:
    return session.scalar(
        select(Quote).where(
            Quote.article_url == span.article_url,
            Quote.paragraph_index == span.paragraph,
            Quote.char_start == span.start,
        )
    )


def article_decisions(
    items: list[ArticleItem], scorer: RelevanceScorer
) -> list[tuple[str, bool, ArticleItem]]:
    decided = []
    for item in items:
        result = scorer.score(title=item.title, url=item.url, discovered_via=item.discovered_via)
        if result.relevant:
            group = "relevant"
        elif result.score > 0:
            group = "near_miss"
        else:
            group = "no_match"
        decided.append((group, result.relevant, item))
    return decided


def passage_decisions(
    session: Session, items: list[PassageItem]
) -> list[tuple[str, bool | None, PassageItem]]:
    decided: list[tuple[str, bool | None, PassageItem]] = []
    for item in items:
        if not item.found_by_code:
            decided.append(("articles", False, item))  # the code never offered it
            continue
        article = article_of(session, item.span.article_url)
        candidate = session.scalar(
            select(QuoteCandidate).where(
                QuoteCandidate.article_id == article.id,
                QuoteCandidate.paragraph_index == item.span.paragraph,
                QuoteCandidate.char_start == item.span.start,
            )
        )
        if candidate is None or candidate.selection is None:
            decided.append(("articles", None, item))
        else:
            decided.append(("articles", bool(candidate.selected), item))
    return decided


def obsolescence_decisions(
    session: Session, items: list[PairItem]
) -> list[tuple[str, bool | None, PairItem]]:
    decided: list[tuple[str, bool | None, PairItem]] = []
    for item in items:
        older, newer = quote_at(session, item.first), quote_at(session, item.second)
        check = (
            session.scalar(
                select(ObsolescenceCheck)
                .where(
                    ObsolescenceCheck.quote_id == older.id,
                    ObsolescenceCheck.newer_id == newer.id,
                    ObsolescenceCheck.verdict.is_not(None),
                )
                .order_by(ObsolescenceCheck.id.desc())
            )
            if older and newer
            else None
        )
        if check is None or check.verdict is None:
            decided.append(("unknown", None, item))
            continue
        group = "judged_superseded" if check.verdict else "judged_current_closest"
        decided.append((group, check.verdict, item))
    return decided


def duplicate_decisions(
    session: Session, items: list[PairItem]
) -> list[tuple[str, bool | None, PairItem]]:
    decided: list[tuple[str, bool | None, PairItem]] = []
    for item in items:
        a, b = quote_at(session, item.first), quote_at(session, item.second)
        if a is None or b is None:
            decided.append(("unknown", None, item))
            continue
        by_text = (b.duplicate_of_id == a.id and b.duplicate_method == "text") or (
            a.duplicate_of_id == b.id and a.duplicate_method == "text"
        )
        verdicts = list(
            session.scalars(
                select(DuplicateCheck.verdict).where(
                    DuplicateCheck.verdict.is_not(None),
                    or_(
                        (DuplicateCheck.quote_id == a.id) & (DuplicateCheck.candidate_id == b.id),
                        (DuplicateCheck.quote_id == b.id) & (DuplicateCheck.candidate_id == a.id),
                    ),
                )
            )
        )
        if any(verdicts):
            decided.append(("judged_same", True, item))
        elif by_text:
            decided.append(("same_by_text_rule", True, item))
        elif verdicts:
            decided.append(("judged_different", False, item))
        else:
            decided.append(("unknown", None, item))
    return decided


# ---------------------------------------------------------------- measure ---


def _strata(
    task: str,
    decided: list[tuple[str, bool | None, Any]],
    manifest: dict[str, Any],
    *,
    population: int | None = None,
) -> Measured:
    groups_meta: dict[str, dict[str, int]] = manifest.get(f"{task}.jsonl", {}).get("groups", {})
    by_group: dict[str, list[tuple[bool, bool]]] = defaultdict(list)
    unknown = 0
    for group, system, item in decided:
        if system is None or item.final is None:
            unknown += 1
            continue
        by_group[group].append((system, item.final))
    strata = []
    checks: dict[str, tuple[int, int]] = {}
    for name, members in by_group.items():
        meta = groups_meta.get(name)
        # Passages are self-weighting (every candidate of random articles); their
        # population is every judged candidate, so the sample is not a census.
        size = (
            population if population is not None else meta["population"] if meta else len(members)
        )
        strata.append(Stratum(name, size, tuple(members)))
    if task != "passages":
        for name, meta in groups_meta.items():
            checks[name] = (meta["sampled"], len(by_group.get(name, [])))
    items: list[Labelled] = [item for _, _, item in decided]
    return Measured(evaluate(task, strata), agreement(items), checks, unknown)


def judged_candidates(session: Session) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(QuoteCandidate)
            .where(QuoteCandidate.selection.is_not(None))
        )
        or 0
    )


def measure(session: Session, gold_dir: Path, scorer: RelevanceScorer) -> dict[str, Measured]:
    check_lock(gold_dir)  # refuses a gold file that changed after locking
    manifest: dict[str, Any] = json.loads((gold_dir / MANIFEST).read_text(encoding="utf-8"))
    loaded = {
        name: load(gold_dir / name, kind) if (gold_dir / name).exists() else []
        for name, kind in FILES.items()
    }
    articles = [i for i in loaded["articles.jsonl"] if isinstance(i, ArticleItem)]
    passages = [i for i in loaded["passages.jsonl"] if isinstance(i, PassageItem)]
    obsolete = [i for i in loaded["obsolescence.jsonl"] if isinstance(i, PairItem)]
    duplicates = [i for i in loaded["duplicates.jsonl"] if isinstance(i, PairItem)]
    return {
        "articles": _strata(
            "articles",
            [(g, s, i) for g, s, i in article_decisions(articles, scorer)],
            manifest,
        ),
        "passages": _strata(
            "passages",
            list(passage_decisions(session, passages)),
            manifest,
            population=judged_candidates(session),
        ),
        "obsolescence": _strata(
            "obsolescence", list(obsolescence_decisions(session, obsolete)), manifest
        ),
        "duplicates": _strata(
            "duplicates", list(duplicate_decisions(session, duplicates)), manifest
        ),
    }


# ----------------------------------------------------------------- report ---


def git_commit(repo: Path = REPO_ROOT) -> str:
    """The checked-out commit, read from .git without running git."""
    git = repo / ".git"
    head = (git / "HEAD").read_text(encoding="utf-8").strip()
    if not head.startswith("ref: "):
        return head
    ref = head.removeprefix("ref: ")
    loose = git / ref
    if loose.exists():
        return loose.read_text(encoding="utf-8").strip()
    packed = git / "packed-refs"
    if packed.exists():
        for line in packed.read_text(encoding="utf-8").splitlines():
            if line.endswith(" " + ref):
                return line.split(" ", 1)[0]
    return "unknown"


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value:.0%}"


def _ci(interval: Interval | None) -> str:
    return "" if interval is None else f" ({interval[0]:.0%}-{interval[1]:.0%})"


def _num(value: float) -> str:
    return f"{value:.0f}" if value == int(value) else f"{value:.1f}"


def as_json(
    measured: dict[str, Measured], *, commit: str, hashes: dict[str, str]
) -> dict[str, Any]:
    tasks: dict[str, Any] = {}
    for name, m in measured.items():
        r = m.result
        tasks[name] = {
            "items": r.items,
            "unknown_system_decision": m.unknown,
            "groups_match_sample": m.groups_match,
            "groups": {
                s.name: {"population": s.population, "sampled": len(s.items)} for s in r.strata
            },
            "raw": {
                **{k: getattr(r.raw, k) for k in ("tp", "fp", "fn", "tn")},
                "precision": r.raw.precision,
                "recall": r.raw.recall,
                "precision_ci95": r.raw_precision_ci,
                "recall_ci95": r.raw_recall_ci,
            },
            "weighted": {
                **{k: round(getattr(r.weighted, k), 3) for k in ("tp", "fp", "fn", "tn")},
                "precision": r.weighted.precision,
                "recall": r.weighted.recall,
                "precision_ci95": r.weighted_ci["precision"],
                "recall_ci95": r.weighted_ci["recall"],
            },
            "agreement": {
                "items": m.agreement.items,
                "observed": m.agreement.observed,
                "kappa": m.agreement.kappa,
            },
            "note": NOTES[name],
        }
    return {"commit": commit, "gold_sha256": hashes, "tasks": tasks}


def as_markdown(measured: dict[str, Measured], *, day: date, commit: str) -> str:
    lines = [
        f"# Evaluation results, {day.isoformat()}",
        "",
        f"Code at commit `{commit[:12]}`, measured against the locked gold set"
        " (`eval/gold/LOCK.json`). Produced by `quotes eval measure`; no model was called.",
        "",
        "Precision: of the items the system said yes to, the share that are yes in the gold set."
        " Recall: of the items that are yes in the gold set, the share the system said yes to."
        " Brackets hold 95% intervals.",
        "",
        "## Summary",
        "",
        "| Task | Items | Precision (sample) | Recall (sample) |"
        " Precision (weighted) | Recall (weighted) | Labeller kappa |",
        "|---|---:|---|---|---|---|---:|",
    ]
    for name, m in measured.items():
        r = m.result
        kappa = "-" if m.agreement.kappa is None else f"{m.agreement.kappa:.2f}"
        lines.append(
            f"| {name} | {r.items} "
            f"| {_pct(r.raw.precision)}{_ci(r.raw_precision_ci)} "
            f"| {_pct(r.raw.recall)}{_ci(r.raw_recall_ci)} "
            f"| {_pct(r.weighted.precision)}{_ci(r.weighted_ci['precision'])} "
            f"| {_pct(r.weighted.recall)}{_ci(r.weighted_ci['recall'])} "
            f"| {kappa} |"
        )
    lines += [
        "",
        "Sample: counted as drawn, Wilson intervals. Weighted: each item stands for its"
        " group's share of the real data (sizes in `eval/gold/SAMPLE.json`); the brackets are"
        " conservative bounds, wider than 95% intervals, that do not treat a group with no"
        " error in a small draw as free of error.",
    ]
    for name, m in measured.items():
        r = m.result
        lines += [
            "",
            f"## {name}",
            "",
            "| Group | Real size | Sampled | System yes, gold yes | System yes, gold no |"
            " System no, gold yes | System no, gold no |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for s in r.strata:
            cells = [s.name, s.population, len(s.items), *outcomes(s)]
            lines.append("| " + " | ".join(str(cell) for cell in cells) + " |")
        lines += [
            "",
            f"Weighted counts: {_num(r.weighted.tp)} true yes, {_num(r.weighted.fp)} false yes,"
            f" {_num(r.weighted.fn)} missed, {_num(r.weighted.tn)} true no.",
        ]
        if m.unknown:
            lines.append(f"{m.unknown} items had no recorded system decision and are left out.")
        if not m.groups_match:
            lines.append(
                "**Warning:** the groups found now differ from the sample manifest"
                f" (sampled, found): {m.groups}. The data changed after the sample was drawn."
            )
        lines += ["", NOTES[name]]
    return "\n".join(lines) + "\n"


def write_results(
    measured: dict[str, Measured],
    *,
    day: date,
    results_dir: Path = RESULTS_DIR,
    gold_dir: Path = GOLD_DIR,
) -> tuple[Path, Path]:
    commit = git_commit()
    hashes = check_lock(gold_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    md = results_dir / f"{day.isoformat()}.md"
    js = results_dir / f"{day.isoformat()}.json"
    md.write_text(as_markdown(measured, day=day, commit=commit), encoding="utf-8")
    payload = as_json(measured, commit=commit, hashes=hashes)
    js.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return md, js
