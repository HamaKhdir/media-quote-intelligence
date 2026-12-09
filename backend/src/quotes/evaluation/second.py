"""The second labeller: a different model answers the same questions as the person.

Claude Sonnet receives the labelling guide's section for the task and the
same description of each item the person saw (headline, passage, speakers,
dates), never the person's answer and never the pipeline's. The pipeline
runs on Haiku, so the second labeller is not the system under test.

Where the two agree, that answer becomes ``final`` at once. Where they
differ, the person settles it by hand (``resolve_task``), seeing the second
labeller's reason. Agreement is measured before any dispute is settled.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from quotes.config import REPO_ROOT
from quotes.evaluation.gold import (
    LOCK_FILE,
    ArticleItem,
    GoldError,
    Labelled,
    PairItem,
    PassageItem,
    load,
    save,
)
from quotes.evaluation.label import (
    QUESTIONS,
    Ask,
    Show,
    Stop,
    _question,
    describe_article,
    describe_pair,
    describe_passage,
)
from quotes.llm.client import LlmClient, LlmError
from quotes.logging import get_logger

log = get_logger(__name__)

GUIDE_FILE = REPO_ROOT / "eval" / "LABELING_GUIDE.md"
PREAMBLE_FILE = Path(__file__).resolve().parents[1] / "llm" / "prompts" / "second_label.v1.md"
REASONS = "second_labeller.json"
PURPOSE = "eval_second_label"
BATCH_SIZE = 10

TASK_SECTIONS = {
    "articles": "Task 1",
    "passages": "Task 2",
    "obsolescence": "Task 3",
    "duplicates": "Task 4",
}
# Said once, in the prompt, so the second labeller does not guess at text it lacks.
TASK_LIMITS = {
    "articles": (
        "You cannot open the article. Decide from the headline, the URL and the date;"
        " where they do not settle the question, apply the tie-break."
    ),
}


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    reason: str  # before the answer, so the model reasons first, then decides
    answer: bool


class Answers(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: list[Answer]


@dataclass
class SecondStats:
    items: int = 0
    labelled: int = 0
    missing: int = 0
    llm_calls: int = 0
    replayed: int = 0
    cost_usd: float = 0.0
    failed: dict[str, int] = field(default_factory=dict)


# ------------------------------------------------------------------ prompt ---


def guide_section(guide: str, task: str) -> str:
    """The guide's text for one task, from its heading to the next rule."""
    heading = TASK_SECTIONS[task]
    match = re.search(rf"^## {heading}:.*?(?=^---\s*$|^## |\Z)", guide, re.MULTILINE | re.DOTALL)
    if match is None:
        raise GoldError(f"the labelling guide has no section '## {heading}'")
    return match.group(0).strip()


def system_prompt(task: str, guide: str | None = None) -> str:
    guide = guide if guide is not None else GUIDE_FILE.read_text(encoding="utf-8")
    parts = [PREAMBLE_FILE.read_text(encoding="utf-8").strip()]
    if task in TASK_LIMITS:
        parts.append(TASK_LIMITS[task])
    parts.append("<guide>\n" + guide_section(guide, task) + "\n</guide>")
    return "\n\n".join(parts)


def prompt_version(system: str) -> str:
    return "second_label.v1+" + hashlib.sha256(system.encode()).hexdigest()[:8]


def response_schema(item_ids: list[str]) -> dict[str, Any]:
    item = {
        "type": "object",
        "properties": {
            "item_id": {"type": "string", "enum": item_ids},
            "reason": {"type": "string"},
            "answer": {"type": "boolean"},
        },
        "required": ["item_id", "reason", "answer"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"answers": {"type": "array", "items": item}},
        "required": ["answers"],
        "additionalProperties": False,
    }


def build_user_message(task: str, described: list[tuple[str, str]]) -> str:
    blocks = [f'<item id="{item_id}">\n{text}\n</item>' for item_id, text in described]
    return (
        f"Question for every item: {QUESTIONS[task]}\n\n<items>\n"
        + "\n".join(blocks)
        + "\n</items>"
    )


# ------------------------------------------------------------------- files ---


def _items_and_describer(
    session: Session, gold_dir: Path, task: str
) -> tuple[Path, list[Any], Callable[[Any], str]]:
    if task not in TASK_SECTIONS:
        raise GoldError(f"unknown task {task}; choose one of {', '.join(TASK_SECTIONS)}")
    path = gold_dir / f"{task}.jsonl"
    if not path.exists():
        raise GoldError(f"{path.name} does not exist; draw the sample first")
    if task == "articles":
        return path, load(path, ArticleItem), describe_article
    if task == "passages":
        return path, load(path, PassageItem), lambda item: describe_passage(session, item)
    return path, load(path, PairItem), lambda item: describe_pair(session, item, task)


def _read_reasons(gold_dir: Path) -> dict[str, Any]:
    path = gold_dir / REASONS
    if not path.exists():
        return {}
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _write_reasons(gold_dir: Path, data: dict[str, Any]) -> None:
    text = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    (gold_dir / REASONS).write_text(text, encoding="utf-8")


def settle_agreements(items: Sequence[Labelled]) -> int:
    """Where both labellers gave the same answer, that answer is final."""
    settled = 0
    for item in items:
        if item.final is None and item.human is not None and item.human == item.model:
            item.final = item.human
            settled += 1
    return settled


# -------------------------------------------------------------- labelling ---


def second_label_task(
    session: Session,
    gold_dir: Path,
    task: str,
    llm: LlmClient,
    *,
    model: str,
) -> SecondStats:
    """Ask the second labeller every item of one task; save labels and reasons."""
    if (gold_dir / LOCK_FILE).exists():
        raise GoldError("the gold set is locked; second labels can no longer change")
    path, items, describe = _items_and_describer(session, gold_dir, task)
    unlabelled = [item.id for item in items if item.human is None]
    if unlabelled:
        raise GoldError(
            f"{path.name}: {len(unlabelled)} items have no human label yet"
            f" (first: {unlabelled[0]}); the person labels first"
        )

    system = system_prompt(task)
    version = prompt_version(system)
    reasons = _read_reasons(gold_dir)
    task_reasons: dict[str, str] = reasons.setdefault("reasons", {}).setdefault(task, {})
    stats = SecondStats(items=len(items))

    for start in range(0, len(items), BATCH_SIZE):
        batch = items[start : start + BATCH_SIZE]
        ids = [item.id for item in batch]
        user = build_user_message(task, [(item.id, describe(item)) for item in batch])
        try:
            result = llm.structured(
                session,
                purpose=PURPOSE,
                model=model,
                prompt_version=version,
                system=system,
                user=user,
                schema=response_schema(ids),
                output_type=Answers,
                run_id=None,
            )
        except LlmError as exc:
            # Stop at the first failure (budget, API error): what is labelled stays saved.
            stats.failed[type(exc).__name__] = stats.failed.get(type(exc).__name__, 0) + 1
            log.warning("second_label_failed", task=task, error=str(exc))
            break
        stats.llm_calls += 0 if result.replayed else 1
        stats.replayed += int(result.replayed)
        stats.cost_usd += 0.0 if result.replayed else result.call.cost_usd

        answers: dict[str, Answer] = {}
        for answer in result.parsed.answers:
            answers.setdefault(answer.item_id, answer)
        for item in batch:
            got = answers.get(item.id)
            if got is None:
                stats.missing += 1
                continue
            item.model = got.answer
            task_reasons[item.id] = got.reason
            stats.labelled += 1

        settle_agreements(batch)
        save(path, items)
        reasons.setdefault("model", {})[task] = model
        reasons.setdefault("prompt_version", {})[task] = version
        _write_reasons(gold_dir, reasons)

    log.info("second_labelled", task=task, **{k: v for k, v in vars(stats).items()})
    return stats


# ---------------------------------------------------------------- disputes ---


@dataclass
class Resolved:
    settled: int = 0
    kept_own: int = 0
    skipped: int = 0
    stopped: bool = False


def resolve_task(session: Session, gold_dir: Path, task: str, *, ask: Ask, show: Show) -> Resolved:
    """Show each disagreement with the second labeller's reason; the person sets final."""
    if (gold_dir / LOCK_FILE).exists():
        raise GoldError("the gold set is locked; final answers can no longer change")
    path, items, describe = _items_and_describer(session, gold_dir, task)
    settle_agreements(items)
    save(path, items)
    reasons: dict[str, str] = _read_reasons(gold_dir).get("reasons", {}).get(task, {})
    open_disputes = [item for item in items if item.disputed and item.final is None]
    done = Resolved()
    for number, item in enumerate(open_disputes, start=1):
        show(f"\n--- {item.id} (dispute {number} of {len(open_disputes)}) ---")
        show(describe(item))
        show(f"\nYou answered: {'yes' if item.human else 'no'}")
        show(f"Second labeller: {'yes' if item.model else 'no'}: {reasons.get(item.id, '')}")
        try:
            answer, note = _question(ask, show, f"Final answer: {QUESTIONS[task]}")
        except Stop:
            done.stopped = True
            break
        if answer is None:
            done.skipped += 1
            continue
        item.final = answer
        if note:
            item.note = f"{item.note}; {note}" if item.note else note
        done.settled += 1
        done.kept_own += int(answer == item.human)
        save(path, items)
    return done
