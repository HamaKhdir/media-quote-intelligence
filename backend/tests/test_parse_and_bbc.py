from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from quotes.parse.article import ParseError, parse_article
from quotes.sources.bbc import BOILERPLATE, BBCAdapter, parse_topic_page

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://www.bbc.co.uk/news/articles/ctest123abco"


@pytest.fixture(scope="module")
def article_html() -> str:
    return (FIXTURES / "bbc_article.html").read_text(encoding="utf-8")


def test_metadata_comes_from_json_ld(article_html: str) -> None:
    a = parse_article(article_html, URL, boilerplate=BOILERPLATE)
    assert a.title == "Kyiv says talks will resume next week"
    assert a.published_at == datetime(2026, 12, 3, 18, 48, 17, 76000, tzinfo=UTC)
    assert a.authors == ["Test Reporter", "Second Reporter"]
    assert a.section == "Europe"
    assert a.canonical_url == "https://www.bbc.com/news/articles/ctest123abco"


def test_body_is_clean(article_html: str) -> None:
    a = parse_article(article_html, URL, boilerplate=BOILERPLATE)
    joined = "\n".join(a.paragraphs)
    # Boilerplate found in S0 is gone...
    assert not any(p.strip("- ").lower() == "published" for p in a.paragraphs)
    assert "Getty Images" not in a.paragraphs
    # ...navigation, related links and footer are not part of the body...
    assert "Weather" not in joined and "Another story" not in joined and "Copyright" not in joined
    # ...and real content, including direct quotes, is kept verbatim.
    assert (
        '"We will not accept any agreement that rewards aggression," she told reporters' in joined
    )


def test_inline_formatting_is_preserved(article_html: str) -> None:
    a = parse_article(article_html, URL, boilerplate=BOILERPLATE)
    assert any("*military aid*" in p or "_military aid_" in p for p in a.paragraphs)


def test_missing_date_is_refused_not_guessed(article_html: str) -> None:
    html = article_html.replace('"datePublished": "2026-12-03T18:48:17.076Z",', "")
    with pytest.raises(ParseError, match="datePublished"):
        parse_article(html, URL)


def test_date_without_timezone_is_refused(article_html: str) -> None:
    html = article_html.replace("2026-12-03T18:48:17.076Z", "2026-12-03T18:48:17")
    with pytest.raises(ParseError):
        parse_article(html, URL)


def test_page_without_json_ld_is_refused() -> None:
    with pytest.raises(ParseError, match="NewsArticle"):
        parse_article("<html><body><p>hello</p></body></html>", URL)


def test_topic_page_items_are_deduplicated_and_canonical() -> None:
    html = (FIXTURES / "bbc_topic_page.html").read_text(encoding="utf-8")
    items = parse_topic_page(html, "topic:war_in_ukraine")
    urls = [i.url for i in items]
    assert urls.count("https://www.bbc.co.uk/news/articles/ctest123abco") == 1
    first = items[0]
    assert first.title == "Kyiv says talks will resume next week"
    assert first.discovered_via == "topic:war_in_ukraine"
    assert first.listed_at == datetime(2026, 12, 3, 19, 5, tzinfo=UTC)


def test_topic_page_reads_url_key_used_by_live_bbc_data() -> None:
    # Regression: live BBC payloads use "url" rather than "href" (found in the first live run).
    html = (FIXTURES / "bbc_topic_page.html").read_text(encoding="utf-8")
    urls = [i.url for i in parse_topic_page(html, "topic:war_in_ukraine")]
    assert "https://www.bbc.co.uk/news/articles/curlkey456o" in urls


def test_topic_page_without_state_raises() -> None:
    with pytest.raises(ValueError, match="__INITIAL_DATA__"):
        parse_topic_page("<html></html>", "topic:x")


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://www.bbc.co.uk/news/articles/ctest123abco", True),
        ("https://www.bbc.co.uk/news/videos/cvid999zzzo", False),
        ("https://www.bbc.co.uk/news/live/clive1", False),
        ("https://www.bbc.co.uk/sport/football/123", False),
    ],
)
def test_only_text_articles_are_collected(url: str, ok: bool) -> None:
    assert BBCAdapter().is_article_url(url) is ok


# ---------------------------------------------------------------- section ---


def _without_json_ld_section(html: str) -> str:
    out = html.replace('"articleSection": "Europe",', "")
    assert out != html, "fixture changed: update this helper"
    return out


def test_section_falls_back_to_open_graph_meta(article_html: str) -> None:
    # Live BBC pages have no articleSection in JSON-LD, only the meta tag.
    html = _without_json_ld_section(article_html).replace(
        "</head>", '<meta property="article:section" content=" World "/></head>'
    )
    assert parse_article(html, URL, boilerplate=BOILERPLATE).section == "World"


def test_json_ld_section_wins_over_meta(article_html: str) -> None:
    html = article_html.replace(
        "</head>", '<meta property="article:section" content="World"/></head>'
    )
    assert parse_article(html, URL, boilerplate=BOILERPLATE).section == "Europe"


@pytest.mark.parametrize("meta", ["", '<meta property="article:section" content="  "/>'])
def test_section_is_none_when_absent_or_blank(article_html: str, meta: str) -> None:
    html = _without_json_ld_section(article_html).replace("</head>", meta + "</head>")
    assert parse_article(html, URL, boilerplate=BOILERPLATE).section is None


@pytest.mark.parametrize(
    ("section", "expected"),
    [
        ("Europe", "BBC News - Europe"),
        ("Essex", "BBC News - Essex"),
        ("BBC Verify", "BBC Verify"),  # already a BBC brand: no "BBC News - BBC Verify"
        ("BBC InDepth", "BBC InDepth"),
        (None, "BBC News"),
    ],
)
def test_bbc_publication_name(section: str | None, expected: str) -> None:
    assert BBCAdapter().publication_for(URL, section) == expected
