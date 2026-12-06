"""Unit tests for checks V3, V4, V6, V7, V8 and V9, written before the code (TDD).

V1, V2, V5 and V10 are covered in test_verify_report_web.py.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from quotes.verify.checks import (
    dedup_key,
    v1_exact_substring,
    v2_single_paragraph,
    v3_no_stitching,
    v4_speaker_present,
    v6_date_sanity,
    v7_url_integrity,
    v8_clean,
    v9_not_duplicate,
)

NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)


# ---------------------------------------------------------------------- V3 ---


def test_v3_accepts_an_ellipsis_that_is_in_the_source() -> None:
    paras = ['"Do voters… realise the scale of it?" the spokesman asked.']
    text = "Do voters… realise the scale of it?"
    assert v3_no_stitching(text, paras, 0, 1, 1 + len(text)).ok


def test_v3_rejects_an_ellipsis_that_joins_separate_parts() -> None:
    paras = ['"We will win. The enemy will lose in the end," he said.']
    stitched = "We will win… in the end,"
    result = v3_no_stitching(stitched, paras, 0, 1, 1 + len(stitched))
    assert not result.ok and "ellipsis" in result.detail


def test_v3_rejects_three_dot_stitching_too() -> None:
    paras = ['"We will win. The enemy will lose in the end," he said.']
    stitched = "We will win... in the end,"
    assert not v3_no_stitching(stitched, paras, 0, 1, 1 + len(stitched)).ok


def test_v3_passes_text_without_ellipsis() -> None:
    paras = ['"We will win," he said.']
    assert v3_no_stitching("We will win,", paras, 0, 1, 13).ok


def test_v3_rejects_a_paragraph_that_does_not_exist() -> None:
    assert not v3_no_stitching("x…y", [], 3, 0, 3).ok


# ---------------------------------------------------------------------- V4 ---

PARAS_V4 = [
    "Andy Burnham spoke to MPs on Monday.",
    "The government has faced questions about the tanker.",
    '"There is no evidence of that," the prime minister said.',
    "Separately, Ivan Petrov criticised the decision.",
]


def test_v4_finds_speaker_in_the_same_paragraph() -> None:
    result = v4_speaker_present("Ivan Petrov", "Title", PARAS_V4, 3)
    assert result.ok and "distance 0" in result.detail


def test_v4_finds_speaker_introduced_earlier() -> None:
    result = v4_speaker_present("Andy Burnham", "Title", PARAS_V4, 2)
    assert result.ok and "distance 2" in result.detail


def test_v4_accepts_speaker_named_in_the_next_paragraph() -> None:
    assert v4_speaker_present("Ivan Petrov", "Title", PARAS_V4, 2).ok


def test_v4_accepts_speaker_named_only_in_the_title() -> None:
    assert v4_speaker_present("Zelensky", "Zelensky warns of winter", PARAS_V4, 2).ok


def test_v4_rejects_speaker_mentioned_only_much_later() -> None:
    paras = ['"We will win," he said.', "Filler.", "Filler again.", "Ivan Petrov later left."]
    assert not v4_speaker_present("Ivan Petrov", "Title", paras, 0).ok


def test_v4_rejects_missing_speaker() -> None:
    assert not v4_speaker_present(None, "Title", PARAS_V4, 0).ok
    assert not v4_speaker_present("Vladimir Putin", "Title", PARAS_V4, 2).ok


# ---------------------------------------------------------------------- V6 ---


def test_v6_accepts_a_plausible_date() -> None:
    assert v6_date_sanity(NOW - timedelta(days=2), None, NOW).ok


@pytest.mark.parametrize(
    ("published", "modified", "problem"),
    [
        (NOW + timedelta(hours=1), None, "future"),
        (datetime(2021, 5, 1, tzinfo=UTC), None, "before"),
        (NOW - timedelta(days=1), NOW - timedelta(days=2), "modified before published"),
        (datetime(2026, 12, 5), None, "timezone"),
    ],
)
def test_v6_rejects_implausible_dates(
    published: datetime, modified: datetime | None, problem: str
) -> None:
    result = v6_date_sanity(published, modified, NOW)
    assert not result.ok and problem in result.detail


def test_v6_tolerates_small_clock_skew() -> None:
    assert v6_date_sanity(NOW + timedelta(minutes=2), None, NOW).ok


# ---------------------------------------------------------------------- V7 ---

BASE = "https://www.bbc.co.uk"
URL = "https://www.bbc.co.uk/news/articles/c1"


def test_v7_accepts_the_articles_own_canonical_url() -> None:
    assert v7_url_integrity(URL, URL, 200, BASE).ok


@pytest.mark.parametrize(
    ("quote_url", "canonical", "status", "problem"),
    [
        ("https://www.bbc.co.uk/news/articles/c2", URL, 200, "differs"),
        (URL, URL, 404, "status"),
        (
            "https://evil.example/news/articles/c1",
            "https://evil.example/news/articles/c1",
            200,
            "domain",
        ),
        (
            "https://www.bbc.co.uk.evil.example/x",
            "https://www.bbc.co.uk.evil.example/x",
            200,
            "domain",
        ),
    ],
)
def test_v7_rejects_wrong_links(quote_url: str, canonical: str, status: int, problem: str) -> None:
    result = v7_url_integrity(quote_url, canonical, status, BASE)
    assert not result.ok and problem in result.detail


def test_v7_accepts_a_subdomain_of_the_source() -> None:
    assert v7_url_integrity("https://news.bbc.co.uk/a", "https://news.bbc.co.uk/a", 200, BASE).ok


# ---------------------------------------------------------------------- V8 ---


def test_v8_accepts_a_normal_quote() -> None:
    assert v8_clean("We will defend every metre of our land, whatever it takes,").ok


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("Too short", "words"),
        (" ".join(["word"] * 301), "words"),
        ("We will win. Read more: how the war began and what comes next", "boilerplate"),
        ("We will win the war, Getty Images and the rest of it all", "boilerplate"),
        ("We will win the war | and the table | continues here", "table"),
        ("We will **win** the war against them all, he said", "markup"),
        ("We will win the war, see https://example.com for more details", "link"),
        ("We will win the war\x00 against them all, he said loudly", "control"),
    ],
)
def test_v8_rejects_dirty_or_odd_text(text: str, problem: str) -> None:
    result = v8_clean(text)
    assert not result.ok and problem in result.detail


# ---------------------------------------------------------------------- V9 ---


def test_dedup_key_ignores_case_spacing_quote_style_and_edge_punctuation() -> None:
    a = dedup_key("We will  defend every metre of our land,")
    b = dedup_key("we will defend every metre of our land.")
    assert a == b
    assert dedup_key("It\u2019s ours") == dedup_key("It's ours")
    assert dedup_key("We will defend") != dedup_key("We will not defend")


def test_v9_flags_a_repeat_of_an_existing_quote() -> None:
    seen = {dedup_key("We will defend every metre of our land,"): 42}
    result = v9_not_duplicate("We will defend every metre of our land.", seen)
    assert not result.ok and "Q42" in result.detail


def test_v9_passes_a_new_quote() -> None:
    assert v9_not_duplicate("Something new entirely", {}).ok


def test_v1_rejects_a_missing_paragraph() -> None:
    result = v1_exact_substring("anything at all here", [], 0, 0, 5, None)
    assert not result.ok and "does not exist" in result.detail


def test_v2_rejects_a_line_break_inside_the_quote() -> None:
    para = "first half of the quote and then the second half"
    result = v2_single_paragraph("first\nhalf", [para], 0, 0, 10)
    assert not result.ok and "line break" in result.detail
