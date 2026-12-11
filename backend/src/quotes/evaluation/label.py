"""Labelling by hand: one question at a time, saved after every answer.

The labeller sees the passage and where it comes from, never the pipeline's
decision and never the other labeller's answer. Text is read from the local
database; only the answer goes into the gold file.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from quotes.db.models import Article, Quote, QuoteCandidate
from quotes.evaluation.gold import ArticleItem, GoldError, PairItem, PassageItem, Span, load, save
from quotes.parse.text import plain_text

REVIEWED = "passages.reviewed.json"
HELP = "y = yes, n = no, s = skip, q = stop. A note may follow: 'n depends on the headline'."

_QUOTE_MARKS = "\"'\u201c\u201d\u2018\u2019"

Ask = Callable[[str], str]
Show = Callable[[str], None]

QUESTIONS = {
    "articles": "Is this article relevant?",
    "passages": "Is this passage a material quote?",
    "obsolescence": "Does the NEWER quote make the OLDER one obsolete?",
    "duplicates": "Do A and B report the same remark?",
}


@dataclass
class Progress:
    answered: int = 0
    skipped: int = 0
    added: int = 0
    stopped: bool = False


class Stop(Exception):
    """The labeller asked to stop; everything answered so far is saved."""


# Direction marks and zero-width characters arrive with text copied from
# right-to-left documents; they are invisible but break the answer.
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\u2066\u2067\u2068\u2069\ufeff"))


def parse_answer(raw: str) -> tuple[str, str]:
    """Split "n some note" into the answer and the note; an unknown answer is ''."""
    parts = raw.translate(_INVISIBLE).split(maxsplit=1)  # any whitespace, NBSP included
    head = parts[0] if parts else ""
    note = parts[1] if len(parts) > 1 else ""
    key = head.lower().rstrip(":")
    return (key if key in {"y", "n", "s", "q"} else "", note.strip())


def _question(ask: Ask, show: Show, text: str) -> tuple[bool | None, str]:
    """Ask until the answer is usable. None means skipped."""
    while True:
        key, note = parse_answer(ask(f"{text} [y/n/s/q] "))
        if key == "q":
            raise Stop
        if key == "s":
            return None, note
        if key in {"y", "n"}:
            return key == "y", note
        show(HELP)


# ------------------------------------------------------------ what to show ---


def article_of(session: Session, url: str) -> Article:
    article = session.scalar(select(Article).where(Article.canonical_url == url))
    if article is None:
        raise GoldError(f"article not in the local database: {url}")
    return article


def plain_paragraphs(article: Article) -> list[str]:
    """Paragraphs as the offsets count them: stored Markdown is reduced to plain text."""
    return [plain_text(str(paragraph)) for paragraph in article.paragraphs]


def text_of(session: Session, span: Span) -> str:
    paragraphs = plain_paragraphs(article_of(session, span.article_url))
    if span.paragraph >= len(paragraphs):
        raise GoldError(f"no paragraph {span.paragraph} in {span.article_url}")
    return paragraphs[span.paragraph][span.start : span.end]


def describe_article(item: ArticleItem) -> str:
    listed = f"  (listed {item.listed})" if item.listed else ""
    return f"{item.title}\n{item.url}{listed}"


def describe_passage(session: Session, item: PassageItem) -> str:
    article = article_of(session, item.span.article_url)
    paragraph = plain_paragraphs(article)[item.span.paragraph]
    passage = paragraph[item.span.start : item.span.end]
    candidate = session.scalar(
        select(QuoteCandidate).where(
            QuoteCandidate.article_id == article.id,
            QuoteCandidate.paragraph_index == item.span.paragraph,
            QuoteCandidate.char_start == item.span.start,
        )
    )
    kind = "reported statement" if candidate and candidate.kind == "statement" else "quote"
    speaker = (candidate.speaker_guess if candidate else None) or "not found by code"
    marked = paragraph[: item.span.start] + "[[" + passage + "]]" + paragraph[item.span.end :]
    return (
        f"Headline: {article.title}\n"
        f"Kind: {kind}   Speaker (found by code): {speaker}\n\n"
        f"    {passage}\n\n"
        f"In its paragraph: {marked}"
    )


def _quote_line(session: Session, label: str, span: Span) -> str:
    quote = session.scalar(
        select(Quote).where(
            Quote.article_url == span.article_url,
            Quote.paragraph_index == span.paragraph,
            Quote.char_start == span.start,
        )
    )
    text = text_of(session, span)
    if quote is None:
        return f"{label}: {text}"
    who = quote.speaker or "unknown speaker"
    role = f", {quote.speaker_role}" if quote.speaker_role else ""
    return (
        f"{label}  {quote.publication_date:%Y-%m-%d}  {who}{role}\n"
        f"    {text}\n"
        f"    from: {quote.article_title}"
    )


def describe_pair(session: Session, item: PairItem, task: str) -> str:
    names = ("OLDER", "NEWER") if task == "obsolescence" else ("A", "B")
    return (
        _quote_line(session, names[0], item.first)
        + "\n\n"
        + _quote_line(session, names[1], item.second)
    )


# ------------------------------------------------------------------ tasks ---


def label_items[T: (ArticleItem, PassageItem, PairItem)](
    path: Path,
    items: list[T],
    describe: Callable[[T], str],
    question: str,
    *,
    ask: Ask,
    show: Show,
    after: Callable[[T], None] | None = None,
) -> Progress:
    """Ask every unanswered item; `after` runs once an item has been dealt with."""
    progress = Progress()
    todo = [item for item in items if item.human is None]
    show(f"{len(items) - len(todo)} of {len(items)} already answered. {HELP}")
    try:
        for number, item in enumerate(todo, start=1):
            show(f"\n--- {item.id}  ({number} of {len(todo)} left) ---\n{describe(item)}\n")
            answer, note = _question(ask, show, question)
            if answer is None:
                progress.skipped += 1
            else:
                item.human, progress.answered = answer, progress.answered + 1
            if note:
                item.note = note
            save(path, items)
            if after is not None:
                after(item)
    except Stop:
        progress.stopped = True
    return progress


def locate(paragraphs: list[str], text: str) -> tuple[int, int, int] | None:
    """Where `text` stands in the article, as (paragraph, start, end)."""
    wanted = text.strip().strip(_QUOTE_MARKS).strip()
    if not wanted:
        return None
    for index, paragraph in enumerate(paragraphs):
        start = paragraph.find(wanted)
        if start >= 0:
            return index, start, start + len(wanted)
    return None


def _overlapping(items: list[PassageItem], span: Span) -> PassageItem | None:
    for item in items:
        other = item.span
        same_place = other.article_url == span.article_url and other.paragraph == span.paragraph
        if same_place and other.start < span.end and span.start < other.end:
            return item
    return None


def add_missed(
    session: Session, path: Path, items: list[PassageItem], url: str, *, ask: Ask, show: Show
) -> int:
    """Let the labeller add material passages of one article that code never offered."""
    paragraphs = plain_paragraphs(article_of(session, url))
    added = 0
    show(f"\nRead the article once more: {url}")
    while True:
        text = ask("Paste a material passage that was NOT listed (Enter if none): ").strip()
        if not text:
            return added
        found = locate(paragraphs, text)
        if found is None:
            show("Not found word for word in the stored article. Copy it exactly.")
            continue
        span = Span(article_url=url, paragraph=found[0], start=found[1], end=found[2])
        listed = _overlapping(items, span)
        if listed is not None:
            show(f"That overlaps {listed.id}, which was listed. Not added.")
            continue
        number = 1 + max(int(item.id[1:]) for item in items)
        items.append(PassageItem(id=f"P{number:03d}", span=span, found_by_code=False, human=True))
        save(path, items)
        added += 1
        show(f"Added as P{number:03d}.")


def label_passages(session: Session, gold_dir: Path, *, ask: Ask, show: Show) -> Progress:
    path = gold_dir / "passages.jsonl"
    items = load(path, PassageItem)
    reviewed_path = gold_dir / REVIEWED
    reviewed: list[str] = (
        json.loads(reviewed_path.read_text(encoding="utf-8")) if reviewed_path.exists() else []
    )
    progress = Progress()

    def review_finished_articles(_: PassageItem | None = None) -> None:
        open_urls = {i.span.article_url for i in items if i.human is None}
        for url in dict.fromkeys(i.span.article_url for i in items):
            if url in open_urls or url in reviewed:
                continue
            progress.added += add_missed(session, path, items, url, ask=ask, show=show)
            reviewed.append(url)
            reviewed_path.write_text(json.dumps(reviewed, indent=2) + "\n", encoding="utf-8")

    asked = label_items(
        path,
        items,
        lambda item: describe_passage(session, item),
        QUESTIONS["passages"],
        ask=ask,
        show=show,
        after=review_finished_articles,
    )
    progress.answered, progress.skipped, progress.stopped = (
        asked.answered,
        asked.skipped,
        asked.stopped,
    )
    if not progress.stopped:
        try:
            review_finished_articles()
        except Stop:
            progress.stopped = True
    return progress


def label_task(session: Session, gold_dir: Path, task: str, *, ask: Ask, show: Show) -> Progress:
    if task not in QUESTIONS:
        raise GoldError(f"unknown task {task}; choose one of {', '.join(QUESTIONS)}")
    path = gold_dir / f"{task}.jsonl"
    if not path.exists():
        raise GoldError(f"{path.name} does not exist; draw the sample first")
    if task == "passages":
        return label_passages(session, gold_dir, ask=ask, show=show)
    if task == "articles":
        return label_items(
            path, load(path, ArticleItem), describe_article, QUESTIONS[task], ask=ask, show=show
        )
    return label_items(
        path,
        load(path, PairItem),
        lambda item: describe_pair(session, item, task),
        QUESTIONS[task],
        ask=ask,
        show=show,
    )
