"""Markdown rendering of the daily report (deterministic; no LLM access).

Quote text and metadata are written exactly as stored. Markdown control
characters are backslash-escaped so that the *rendered* text is identical to
the stored text, and `unescape_md` reverses the escaping exactly: the
self-check after rendering uses it to prove every quote appears byte-for-byte.

Section assignment (S1): a fixed priority over the topic tags chosen at
selection time. More specific sections come first and "War Intensity" is the
catch-all, so every quote lands in exactly one section.

Section summaries are the only LLM-written text in a report. This module
does not produce them: it receives text that code has already checked
(report/summarise.py) and prints it under the heading, labelled as generated.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")
REPORT_TITLE = "Russia\u2013Ukraine War: Material Quotes"

# (section title, tags that place a quote in it), in priority order.
SECTIONS: tuple[tuple[str, frozenset[str]], ...] = (
    ("Peace Initiatives & Diplomacy", frozenset({"peace_initiatives"})),
    ("Sanctions & Economic Pressure", frozenset({"sanctions", "economy", "energy"})),
    ("Hybrid Threats & Escalation Risks", frozenset({"hybrid_threats", "nuclear"})),
    ("International Support", frozenset({"international_support"})),
    ("Conflicting Parties' Resources", frozenset({"resources"})),
    ("Humanitarian Impact", frozenset({"humanitarian"})),
    ("Domestic Politics", frozenset({"domestic_politics"})),
    ("War Intensity & Battlefield", frozenset({"war_intensity", "frontline"})),
)
FALLBACK_SECTION = "War Intensity & Battlefield"

_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>|#])")
_MD_ESCAPED = re.compile(r"\\([\\`*_\[\]<>|#])")


def escape_md(text: str) -> str:
    return _MD_SPECIAL.sub(r"\\\1", text)


def unescape_md(text: str) -> str:
    return _MD_ESCAPED.sub(r"\1", text)


@dataclass(frozen=True)
class QuoteView:
    quote_id: int
    text: str
    speaker: str | None
    speaker_role: str | None
    source_name: str
    publication: str | None
    published_at: datetime
    article_title: str
    article_url: str
    topic_tags: tuple[str, ...]
    is_statement: bool = False  # reported speech: never shown in quotation marks
    # (title, url) of other articles that reported the same claim by the same speaker
    also_reported: tuple[tuple[str, str], ...] = ()
    is_new: bool = False  # not in the report of the previous day


@dataclass(frozen=True)
class Changes:
    """What differs from the previous day's report, and what is deliberately not shown.

    Counts only: all of it comes from the database, none of it from the LLM.
    """

    previous_day: date | None  # None for the very first report
    new: int = 0
    left_window: int = 0  # older than the 14 days now
    superseded: int = 0  # overtaken by a newer quote since the previous report
    merged: int = 0  # found since to repeat another quote
    withdrawn: int = 0  # no longer verified
    hidden_duplicates: int = 0  # in the window, shown as "Also reported in"
    hidden_superseded: int = 0  # in the window, overtaken by a newer quote


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _change_lines(changes: Changes) -> list[str]:
    lines = []
    if changes.previous_day is not None:
        parts = [f"{_plural(changes.new, 'new quote')}"]
        parts.append(f"{changes.left_window} left the 14-day window")
        parts.append(f"{changes.superseded} superseded by newer quotes")
        if changes.merged:
            parts.append(f"{changes.merged} merged as duplicates")
        if changes.withdrawn:
            parts.append(f"{changes.withdrawn} withdrawn")
        lines.append(f"_Since the report of {changes.previous_day:%d %b %Y}: {', '.join(parts)}._")
    lines.append(
        f"_Not shown: {_plural(changes.hidden_duplicates, 'duplicate')} "
        f'(linked as "Also reported in"), '
        f"{changes.hidden_superseded} superseded by newer quotes._"
    )
    return lines


def section_for(tags: tuple[str, ...]) -> str:
    tagset = set(tags)
    for title, section_tags in SECTIONS:
        if tagset & section_tags:
            return title
    return FALLBACK_SECTION


def _body(q: QuoteView) -> str:
    # A key statement is the journalist's sentence, not the speaker's words,
    # so it is labelled and never wrapped in quotation marks.
    return f"*Reported:* {escape_md(q.text)}" if q.is_statement else f'"{escape_md(q.text)}"'


def _quote_line(q: QuoteView) -> str:
    who = escape_md(q.speaker or "Unattributed")
    if q.speaker_role and q.speaker_role not in (q.speaker or ""):
        who += f", {escape_md(q.speaker_role)}"
    published = q.published_at.astimezone(LONDON).strftime("%Y-%m-%d")
    publication = f" · Publication: {escape_md(q.publication)}" if q.publication else ""
    also = ""
    if q.also_reported:
        links = ", ".join(f"[{escape_md(title)}]({url})" for title, url in q.also_reported)
        also = f" · Also reported in: {links}"
    new = "**New** · " if q.is_new else ""
    return (
        f"- {new}{_body(q)} — **{who}** · Source: {escape_md(q.source_name)}"
        f"{publication} · Published: {published} · "
        f"[{escape_md(q.article_title)}]({q.article_url}){also} `Q{q.quote_id}`"
    )


def group_by_section(quotes: list[QuoteView]) -> list[tuple[str, list[QuoteView]]]:
    """Non-empty sections in report order, each newest first."""
    by_section: dict[str, list[QuoteView]] = {}
    for q in quotes:
        by_section.setdefault(section_for(q.topic_tags), []).append(q)
    # Quote ID breaks date ties so the output is fully deterministic.
    return [
        (title, sorted(by_section[title], key=lambda q: (-q.published_at.timestamp(), q.quote_id)))
        for title, _tags in SECTIONS
        if title in by_section
    ]


def _summary_line(summary: str | None) -> str:
    if summary is None:
        return "> **AI summary:** not available for this section."
    return f"> **AI summary** (generated, not a quote): {escape_md(summary)}"


def render_report(
    quotes: list[QuoteView],
    *,
    period_start: date,
    period_end: date,
    generated_at: datetime,
    summaries: Mapping[str, str | None] | None = None,
    changes: Changes | None = None,
    rebuilt: bool = False,
) -> str:
    """Render the report. `summaries` maps a section title to its checked summary,
    or to None when one was attempted and not accepted; omit it for no summaries.
    A rebuilt report of a past day says so and carries no generation time."""
    sources = sorted({q.source_name for q in quotes})
    articles = {q.article_url for q in quotes}
    statements = sum(q.is_statement for q in quotes)
    stamp = (
        f"Rebuilt for {period_end:%d %b %Y} from stored data"
        if rebuilt
        else f"Generated {generated_at.astimezone(LONDON):%Y-%m-%d %H:%M} Europe/London"
    )
    lines = [
        f"# {REPORT_TITLE} — {period_start:%d %b %Y} to {period_end:%d %b %Y}",
        "",
        f"_{stamp} · "
        f"{len(quotes) - statements} verified quotes and {statements} key statements "
        f"from {len(articles)} articles · "
        f"sources: {', '.join(sources) or 'none'}_",
        "",
    ]
    if rebuilt:
        lines += [
            "_Duplicates and superseded quotes follow the stored decisions, applied only "
            "where the other quote had been published by that day._",
            "",
        ]
    if changes is not None:
        for line in _change_lines(changes):
            lines += [line, ""]  # a blank line each, so Markdown keeps them apart
    if not quotes:
        lines += ["No verified quotes in this period.", ""]
        return "\n".join(lines)

    for title, items in group_by_section(quotes):
        lines += [f"## {title}", ""]
        if summaries is not None:
            lines += [_summary_line(summaries.get(title)), ""]
        lines += [_quote_line(q) for q in items]
        lines.append("")
    return "\n".join(lines)


def missing_quotes(markdown: str, quotes: list[QuoteView]) -> list[int]:
    """Return IDs of quotes whose exact text does not appear in the rendered report."""
    plain = unescape_md(markdown)

    def shown(q: QuoteView) -> str:
        return f"*Reported:* {q.text}" if q.is_statement else f'"{q.text}"'

    return [q.quote_id for q in quotes if shown(q) not in plain]
