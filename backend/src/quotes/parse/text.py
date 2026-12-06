"""Plain-text view of a stored paragraph.

Article paragraphs are stored as Markdown (emphasis kept, special characters
escaped by trafilatura). Quotes must be verbatim as the reader saw them, so
quote extraction and verification both work on this plain view. The function
is deterministic, which means a quote's character offsets can always be
re-checked against `plain_text(article.paragraphs[i])`.
"""

from __future__ import annotations

import re

# trafilatura escapes Markdown control characters, e.g. "\[Russians\]".
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>])")
# Emphasis markers: **bold**, __bold__, *italic*, _italic_.
# A marker counts only when it touches a word on one side and not the other,
# so underscores inside identifiers such as "wellwisher_81" are kept.
_EMPHASIS = re.compile(r"(?<![\w*_])[*_]{1,2}(?=[^\s*_])|(?<=[^\s*_])[*_]{1,2}(?![\w*_])")


def plain_text(paragraph: str) -> str:
    """Return the paragraph as displayed to readers: no emphasis markers, no escapes."""
    text = _EMPHASIS.sub("", paragraph)
    return _ESCAPE.sub(r"\1", text)


def is_heading(paragraph: str) -> bool:
    return paragraph.lstrip().startswith("#")
