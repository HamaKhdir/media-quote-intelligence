from __future__ import annotations

import pytest

from quotes.discovery.relevance import RelevanceScorer, load_ruleset
from quotes.discovery.urls import canonicalize


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # RSS tracking parameters are removed (found in spike S0).
        (
            "https://www.bbc.co.uk/news/articles/c6kg?at_medium=RSS&at_campaign=rss",
            "https://www.bbc.co.uk/news/articles/c6kg",
        ),
        # bbc.com and bbc.co.uk serve the same article.
        ("https://www.bbc.com/news/articles/c6kg", "https://www.bbc.co.uk/news/articles/c6kg"),
        # Fragment, trailing slash, scheme and host case are normalised.
        (
            "http://WWW.BBC.CO.UK/news/articles/c6kg/#comments",
            "https://www.bbc.co.uk/news/articles/c6kg",
        ),
        # Meaningful query parameters are kept, in a stable order.
        ("https://example.org/a?b=2&utm_source=x&a=1", "https://example.org/a?a=1&b=2"),
    ],
)
def test_canonicalize(raw: str, expected: str) -> None:
    assert canonicalize(raw) == expected


def test_canonicalize_is_idempotent() -> None:
    url = "https://www.bbc.com/news/articles/x1?at_medium=RSS#top"
    assert canonicalize(canonicalize(url)) == canonicalize(url)


@pytest.fixture(scope="module")
def scorer() -> RelevanceScorer:
    return RelevanceScorer(load_ruleset())


def test_ukraine_title_is_relevant(scorer: RelevanceScorer) -> None:
    r = scorer.score(title="Rubio warns Ukraine war risks spreading", url="https://x/y")
    assert r.relevant
    assert "title_ukraine" in r.matched_rules


def test_editor_topic_alone_is_relevant(scorer: RelevanceScorer) -> None:
    r = scorer.score(
        title="Veteran's horror after drone kills animals",
        url="https://x/y",
        discovered_via="topic:war_in_ukraine",
    )
    assert r.relevant
    assert "editor_topic" in r.matched_rules


def test_unrelated_story_is_not_relevant(scorer: RelevanceScorer) -> None:
    r = scorer.score(title="Storm brings flooding to Cornwall", url="https://www.bbc.co.uk/news/uk")
    assert not r.relevant
    assert r.matched_rules == ()


def test_russia_needs_a_second_signal(scorer: RelevanceScorer) -> None:
    weak = scorer.score(title="Russia hosts film festival", url="https://x/y")
    strong = scorer.score(
        title="Russia hosts talks", url="https://x/y", summary="Kremlin and Kyiv envoys"
    )
    assert not weak.relevant
    assert strong.relevant


def test_word_boundaries_prevent_false_matches(scorer: RelevanceScorer) -> None:
    # "kursk" must not match inside other words; "prussian" must not match "russia".
    r = scorer.score(title="Prussian history exhibition opens", url="https://x/y")
    assert "title_russia" not in r.matched_rules


@pytest.mark.parametrize(
    "title",
    [
        "Dorset Council raises concerns over Russian shadow fleet tanker",
        "MI6 chief accuses Russia of sabotage, assassinations and cyber attacks",
    ],
)
def test_russia_with_hybrid_warfare_terms_is_relevant(scorer: RelevanceScorer, title: str) -> None:
    # Regression: missed in the first live run (rules v1), fixed in rules v2.
    assert scorer.score(title=title, url="https://x/y").relevant
