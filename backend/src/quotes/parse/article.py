"""Article parsing: metadata from JSON-LD, body text from trafilatura.

Metadata is read only from the publisher's own structured data
(schema.org NewsArticle in JSON-LD; for the section, the Open Graph
article:section meta tag when JSON-LD has none, as on live BBC pages).
If the publication date is missing we refuse the article rather than
guess: the brief forbids empty or incorrect metadata, and an LLM must
never be asked to "find" a date.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import extruct
import trafilatura
from lxml import html as lxml_html

NEWS_TYPES = frozenset(
    {"newsarticle", "reportagenewsarticle", "analysisnewsarticle", "article", "liveblogposting"}
)


class ParseError(Exception):
    """The page is not a usable article (no JSON-LD, no date, no body...)."""


@dataclass(frozen=True)
class ParsedArticle:
    title: str
    published_at: datetime
    modified_at: datetime | None
    authors: list[str]
    canonical_url: str | None
    section: str | None
    paragraphs: list[str]
    text: str = field(repr=False)


def _types(node: dict[str, Any]) -> set[str]:
    raw = node.get("@type", [])
    values = raw if isinstance(raw, list) else [raw]
    return {str(v).lower() for v in values}


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else None  # a date without timezone is ambiguous: reject


def _authors(node: dict[str, Any]) -> list[str]:
    raw = node.get("author") or []
    items = raw if isinstance(raw, list) else [raw]
    names = [i.get("name") if isinstance(i, dict) else i for i in items]
    return [str(n).strip() for n in names if n]


def _find_news_node(html: str, url: str) -> dict[str, Any]:
    data = extruct.extract(html, base_url=url, syntaxes=["json-ld"], uniform=True)
    nodes: list[dict[str, Any]] = []
    for item in data.get("json-ld", []):
        # Some publishers wrap several entities in an @graph.
        nodes.extend(item.get("@graph", [item]) if isinstance(item, dict) else [])
    for node in nodes:
        if isinstance(node, dict) and _types(node) & NEWS_TYPES:
            return node
    raise ParseError("no schema.org NewsArticle found in JSON-LD")


def _canonical_link(html: str) -> str | None:
    tree = lxml_html.fromstring(html)
    hrefs = tree.xpath('//link[@rel="canonical"]/@href')
    return str(hrefs[0]) if hrefs else None


def _section(node: dict[str, Any], html: str) -> str | None:
    value = node.get("articleSection")
    if isinstance(value, list):
        value = value[0] if value else None
    if not (isinstance(value, str) and value.strip()):
        tree = lxml_html.fromstring(html)
        metas = tree.xpath('//meta[@property="article:section"]/@content')
        value = str(metas[0]) if metas else None
    return value.strip() if value and value.strip() else None


def parse_section(html: str, url: str) -> str | None:
    """Only the section, for re-deriving metadata from a stored snapshot."""
    return _section(_find_news_node(html, url), html)


def extract_paragraphs(html: str, boilerplate: list[re.Pattern[str]]) -> list[str]:
    """Body paragraphs with inline formatting kept as Markdown (bold/italic/links).

    trafilatura removes navigation, ads and related links; per-source
    boilerplate patterns then remove what it leaves behind (e.g. BBC's
    leading "Published" line found in the S0 spike).
    """
    md = trafilatura.extract(
        html,
        output_format="markdown",
        include_formatting=True,
        include_links=False,
        include_comments=False,
        include_tables=False,
        favor_precision=True,
    )
    if not md:
        raise ParseError("trafilatura found no article body")
    paragraphs = []
    for block in re.split(r"\n\s*\n|\n(?=- )", md):
        p = block.strip()
        if p and not any(rx.fullmatch(p) for rx in boilerplate):
            paragraphs.append(p)
    if not paragraphs:
        raise ParseError("article body is empty after boilerplate removal")
    return paragraphs


def parse_article(
    html: str, url: str, *, boilerplate: list[re.Pattern[str]] | None = None
) -> ParsedArticle:
    node = _find_news_node(html, url)
    title = str(node.get("headline") or "").strip()
    if not title:
        raise ParseError("JSON-LD has no headline")
    published = _parse_dt(node.get("datePublished"))
    if published is None:
        raise ParseError("JSON-LD has no valid timezone-aware datePublished")

    paragraphs = extract_paragraphs(html, boilerplate or [])
    return ParsedArticle(
        title=title,
        published_at=published,
        modified_at=_parse_dt(node.get("dateModified")),
        authors=_authors(node),
        canonical_url=_canonical_link(html),
        section=_section(node, html),
        paragraphs=paragraphs,
        text="\n\n".join(paragraphs),
    )
