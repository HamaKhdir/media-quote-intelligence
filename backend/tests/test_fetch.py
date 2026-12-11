from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest
import respx

from quotes.fetch.http import DisallowedByRobots, Fetcher, FetchError, TooLarge

UA = "media-quote-intelligence/test"
ROBOTS_OK = "User-agent: *\nDisallow: /private/\n"


@pytest.fixture
def fetcher(tmp_path: Path) -> Fetcher:
    # No delay between requests and no real backoff sleeps in unit tests.
    f = Fetcher(user_agent=UA, snapshots_dir=tmp_path, per_host_delay_s=0, max_attempts=3)
    return f


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tenacity.nap.time.sleep", lambda _s: None)


@respx.mock
def test_robots_disallow_is_never_fetched(fetcher: Fetcher) -> None:
    respx.get("https://site.test/robots.txt").respond(200, text=ROBOTS_OK)
    page = respx.get("https://site.test/private/a").respond(200, text="secret")
    with pytest.raises(DisallowedByRobots):
        fetcher.get("https://site.test/private/a")
    assert not page.called


@respx.mock
def test_robots_403_means_stay_out(fetcher: Fetcher) -> None:
    respx.get("https://site.test/robots.txt").respond(403)
    with pytest.raises(DisallowedByRobots):
        fetcher.get("https://site.test/anything")


@respx.mock
def test_retries_on_429_then_succeeds(fetcher: Fetcher) -> None:
    respx.get("https://site.test/robots.txt").respond(200, text=ROBOTS_OK)
    route = respx.get("https://site.test/a").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "1"}),
            httpx.Response(200, text="ok"),
        ]
    )
    result = fetcher.get("https://site.test/a")
    assert result.status == 200
    assert route.call_count == 2


@respx.mock
def test_gives_up_after_max_attempts(fetcher: Fetcher) -> None:
    respx.get("https://site.test/robots.txt").respond(200, text=ROBOTS_OK)
    route = respx.get("https://site.test/a").respond(503)
    with pytest.raises(FetchError, match="gave up"):
        fetcher.get("https://site.test/a")
    assert route.call_count == 3


@respx.mock
def test_404_is_not_retried(fetcher: Fetcher) -> None:
    respx.get("https://site.test/robots.txt").respond(200, text=ROBOTS_OK)
    route = respx.get("https://site.test/missing").respond(404)
    with pytest.raises(FetchError, match="404"):
        fetcher.get("https://site.test/missing")
    assert route.call_count == 1


@respx.mock
def test_snapshot_is_content_addressed(fetcher: Fetcher, tmp_path: Path) -> None:
    respx.get("https://site.test/robots.txt").respond(200, text=ROBOTS_OK)
    respx.get("https://site.test/a").respond(200, content=b"<html>same</html>")
    respx.get("https://site.test/b").respond(200, content=b"<html>same</html>")
    a = fetcher.get("https://site.test/a")
    b = fetcher.get("https://site.test/b")
    assert a.sha256 == hashlib.sha256(b"<html>same</html>").hexdigest()
    assert a.snapshot_path == b.snapshot_path  # identical content stored once
    assert a.snapshot_path.read_bytes() == b"<html>same</html>"


@respx.mock
def test_robots_is_fetched_once_per_host(fetcher: Fetcher) -> None:
    robots = respx.get("https://site.test/robots.txt").respond(200, text=ROBOTS_OK)
    respx.get(url__regex=r"https://site\.test/p\d").respond(200, text="ok")
    for i in range(3):
        fetcher.get(f"https://site.test/p{i}", snapshot=False)
    assert robots.call_count == 1


@respx.mock
def test_a_body_larger_than_the_cap_is_refused_while_it_downloads(tmp_path: Path) -> None:
    fetcher = Fetcher(user_agent=UA, snapshots_dir=tmp_path, per_host_delay_s=0, max_bytes=1000)
    respx.get("https://site.test/robots.txt").respond(200, text=ROBOTS_OK)
    # No Content-Length: the body arrives in chunks and the cap is counted as it grows.
    chunks = iter([b"x" * 600, b"x" * 600, b"x" * 600])
    respx.get("https://site.test/big").mock(return_value=httpx.Response(200, content=chunks))
    with pytest.raises(TooLarge, match="larger than 1000 bytes"):
        fetcher.get("https://site.test/big")
    assert next(chunks) == b"x" * 600  # it stopped reading after the second chunk
    assert list(tmp_path.rglob("*.html")) == []  # nothing stored


@respx.mock
def test_a_declared_size_over_the_cap_is_refused_before_reading(tmp_path: Path) -> None:
    fetcher = Fetcher(user_agent=UA, snapshots_dir=tmp_path, per_host_delay_s=0, max_bytes=1000)
    respx.get("https://site.test/robots.txt").respond(200, text=ROBOTS_OK)
    route = respx.get("https://site.test/big").respond(200, content=b"x" * 5000)
    with pytest.raises(TooLarge, match="declares 5000 bytes"):
        fetcher.get("https://site.test/big")
    assert route.call_count == 1  # refused, not retried


@respx.mock
def test_a_body_at_the_cap_is_accepted(tmp_path: Path) -> None:
    fetcher = Fetcher(user_agent=UA, snapshots_dir=tmp_path, per_host_delay_s=0, max_bytes=1000)
    respx.get("https://site.test/robots.txt").respond(200, text=ROBOTS_OK)
    respx.get("https://site.test/ok").respond(200, content=b"x" * 1000)
    assert len(fetcher.get("https://site.test/ok").content) == 1000
