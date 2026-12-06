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
- V3  no ellipsis stitching: an ellipsis is allowed only where the source
      itself has one at that position (no "A ... B" joins of separate parts).
- V4  speaker present: the speaker is named in the title, before the quote,
      or in the next paragraph (BBC style: '"...," she said. ... Ms X added').
- V5  complete metadata: every field the brief requires is present and well
      formed (https URL, timezone-aware dates, non-empty text).
- V6  date sanity: timezone-aware, not in the future, not before the
      full-scale invasion, and never modified before it was published.
- V7  URL integrity: the quote links to its article's canonical URL, which
      was fetched with HTTP 200 and belongs to the source's own domain.
- V8  length and cleanliness: 6-300 words, and no boilerplate, table
      symbols, markup residue, links or control characters.
- V9  not a duplicate: the same words (ignoring case, spacing, quote style and
      edge punctuation) are not already stored as another quote.
- V10 speaker known: the quote has a speaker verified to appear in the
      article. A quote without a speaker is not self-explanatory.
"""

from __future__ import annotations

import hashlib
import html
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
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


# ------------------------------------------------------------- V3 to V9 ---

_ELLIPSIS = re.compile(r"\u2026|\.\.\.")
_WORD = re.compile(r"\w[\w'\u2019-]*")
_BOILERPLATE = re.compile(
    r"\b(read more|getty images|image source|image caption|advertisement|follow us on)\b",
    re.IGNORECASE,
)
_MARKUP = re.compile(r"\*\*|__|\\[\[\]*_#]|^#|</?[a-z][^>]*>", re.IGNORECASE)
_LINK = re.compile(r"https?://|\bwww\.", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_EDGE_PUNCT = " \t\n.,;:!?\"'"

FULL_SCALE_INVASION = datetime(2022, 2, 24, tzinfo=UTC)
CLOCK_SKEW = timedelta(minutes=5)
MIN_WORDS, MAX_WORDS = 6, 300


def v3_no_stitching(
    text: str, paragraphs: list[str], index: int, start: int, end: int
) -> CheckResult:
    if not _ELLIPSIS.search(text):
        return CheckResult("V3", True)
    if not 0 <= index < len(paragraphs):
        return CheckResult("V3", False, f"paragraph {index} does not exist")
    if plain_text(paragraphs[index])[start:end] != text:
        return CheckResult("V3", False, "ellipsis does not occur at this position in the source")
    return CheckResult("V3", True, "ellipsis is part of the source text")


def v4_speaker_present(
    speaker: str | None, title: str, paragraphs: list[str], index: int
) -> CheckResult:
    if not speaker or not speaker.strip():
        return CheckResult("V4", False, "no speaker")
    name = speaker.strip()
    # Search outward from the quote: the same paragraph first, then earlier ones,
    # then the paragraph right after it.
    last = min(index + 1, len(paragraphs) - 1)
    hits = [j for j in range(0, last + 1) if name in plain_text(paragraphs[j])]
    if hits:
        nearest = min(hits, key=lambda j: abs(index - j))
        return CheckResult("V4", True, f"paragraph {nearest}, distance {abs(index - nearest)}")
    if name in title:
        return CheckResult("V4", True, "named in the title")
    return CheckResult("V4", False, f"{name!r} is not named before or next to the quote")


def v6_date_sanity(
    published_at: datetime, modified_at: datetime | None, extraction_date: datetime
) -> CheckResult:
    if published_at.tzinfo is None or (modified_at is not None and modified_at.tzinfo is None):
        return CheckResult("V6", False, "date without timezone")
    if published_at > extraction_date + CLOCK_SKEW:
        return CheckResult("V6", False, "publication date is in the future")
    if published_at < FULL_SCALE_INVASION:
        return CheckResult("V6", False, "published before the full-scale invasion (2022-02-24)")
    if modified_at is not None and modified_at < published_at:
        return CheckResult("V6", False, "modified before published")
    return CheckResult("V6", True)


def _registrable(host: str) -> str:
    return host.removeprefix("www.")


def v7_url_integrity(
    quote_url: str, canonical_url: str, http_status: int, source_base_url: str
) -> CheckResult:
    if quote_url != canonical_url:
        return CheckResult("V7", False, "link differs from the article's canonical URL")
    if http_status != 200:
        return CheckResult("V7", False, f"article was fetched with HTTP status {http_status}")
    host = (urlsplit(quote_url).hostname or "").lower()
    domain = _registrable((urlsplit(source_base_url).hostname or "").lower())
    if not domain or not (host == domain or host.endswith("." + domain)):
        return CheckResult("V7", False, f"{host!r} is not on the source's domain {domain!r}")
    return CheckResult("V7", True)


def v8_clean(text: str) -> CheckResult:
    words = len(_WORD.findall(text))
    problems = []
    if not MIN_WORDS <= words <= MAX_WORDS:
        problems.append(f"{words} words (allowed {MIN_WORDS}-{MAX_WORDS})")
    if _BOILERPLATE.search(text):
        problems.append("boilerplate text")
    if "|" in text:
        problems.append("table symbols")
    if _MARKUP.search(text):
        problems.append("markup residue")
    if _LINK.search(text):
        problems.append("link inside the quote")
    if _CONTROL.search(text):
        problems.append("control characters")
    return CheckResult("V8", not problems, "; ".join(problems))


def dedup_key(text: str) -> str:
    """Hash of the words only: case, spacing, quote style and edge punctuation ignored."""
    key = normalise(text).casefold().strip(_EDGE_PUNCT)
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def v9_not_duplicate(text: str, seen: Mapping[str, int]) -> CheckResult:
    existing = seen.get(dedup_key(text))
    if existing is not None:
        return CheckResult("V9", False, f"same words already stored as Q{existing}")
    return CheckResult("V9", True)
