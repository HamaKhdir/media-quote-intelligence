"""Deterministic quote verification (no LLM; import-linter forbids it).

Every check returns a CheckResult. A quote is stored as verified only if all
checks pass; otherwise the failure is recorded on the candidate. By design
(code finds, LLM selects) these checks should never fail: if one does, it
points to a bug, and the evidence is kept for audit.

Checks in this module
- V1  exact substring: the quote is exactly the stored paragraph's text at its
      offsets, and it also occurs in the raw HTML snapshot (an independent
      source, so a parser bug cannot hide a mismatch).
- V2  single paragraph: offsets lie inside one paragraph; no line breaks.
- V5  complete metadata: every field the brief requires is present and well
      formed (https URL, timezone-aware dates, non-empty text).
- V10 speaker known: the quote has a speaker verified to appear in the
      article. A quote without a speaker is not self-explanatory.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lxml import html as lxml_html

from quotes.parse.text import plain_text

_SPACE = re.compile(r"\s+")
_QUOTE_CHARS = str.maketrans({"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'"})


@dataclass(frozen=True)
class CheckResult:
    check: str
    ok: bool
    detail: str = ""


@dataclass
class Verification:
    results: list[CheckResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.results)

    @property
    def failed(self) -> list[str]:
        return [r.check for r in self.results if not r.ok]

    def as_dict(self) -> dict[str, Any]:
        return {r.check: {"ok": r.ok, "detail": r.detail} for r in self.results}


def normalise(text: str) -> str:
    """Whitespace and quotation-mark normalisation used only for comparisons."""
    return _SPACE.sub(" ", text.translate(_QUOTE_CHARS)).strip()


def snapshot_text(raw_html: bytes) -> str:
    # lxml's HTML parser does not resolve external entities (no XXE).
    tree = lxml_html.fromstring(raw_html)
    for bad in tree.xpath("//script|//style|//noscript"):
        bad.drop_tree()
    return normalise(html.unescape(tree.text_content()))


def v1_exact_substring(
    text: str, paragraphs: list[str], index: int, start: int, end: int, snapshot: Path | None
) -> CheckResult:
    if not 0 <= index < len(paragraphs):
        return CheckResult("V1", False, f"paragraph {index} does not exist")
    if plain_text(paragraphs[index])[start:end] != text:
        return CheckResult("V1", False, "text differs from the stored paragraph at its offsets")
    if snapshot is None or not snapshot.is_file():
        return CheckResult("V1", False, "raw HTML snapshot is missing")
    if normalise(text) not in snapshot_text(snapshot.read_bytes()):
        return CheckResult("V1", False, "text not found in the raw HTML snapshot")
    return CheckResult("V1", True, "matches paragraph offsets and raw snapshot")


def v2_single_paragraph(
    text: str, paragraphs: list[str], index: int, start: int, end: int
) -> CheckResult:
    if not 0 <= index < len(paragraphs):
        return CheckResult("V2", False, f"paragraph {index} does not exist")
    length = len(plain_text(paragraphs[index]))
    if not 0 <= start < end <= length:
        return CheckResult("V2", False, f"offsets {start}:{end} outside paragraph of {length}")
    if "\n" in text:
        return CheckResult("V2", False, "quote contains a line break")
    return CheckResult("V2", True)


def v5_metadata(fields: dict[str, Any]) -> CheckResult:
    problems = []
    for name in ("text", "source_name", "article_title", "article_url"):
        value = fields.get(name)
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{name} empty")
    if not isinstance(fields.get("source_id"), int):
        problems.append("source_id missing")
    for name in ("publication_date", "extraction_date"):
        value = fields.get(name)
        if not isinstance(value, datetime) or value.tzinfo is None:
            problems.append(f"{name} missing or not timezone-aware")
    url = fields.get("article_url") or ""
    parts = urlsplit(url)
    # No whitespace, brackets or angle brackets: the URL is written into
    # Markdown links as-is, so it must not be able to break out of them.
    unsafe = any(c.isspace() or c in "()<>" for c in url)
    if parts.scheme != "https" or not parts.netloc or unsafe:
        problems.append("article_url is not a clean https URL")
    pub, extracted = fields.get("publication_date"), fields.get("extraction_date")
    if (
        isinstance(pub, datetime)
        and isinstance(extracted, datetime)
        and pub.tzinfo
        and extracted.tzinfo
        and pub > extracted
    ):
        problems.append("publication_date is after extraction_date")
    return CheckResult("V5", not problems, "; ".join(problems))


def v10_speaker_known(speaker: str | None) -> CheckResult:
    if speaker and speaker.strip():
        return CheckResult("V10", True, speaker)
    return CheckResult("V10", False, "no speaker verified in the article")
