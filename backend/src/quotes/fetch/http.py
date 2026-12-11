"""Polite, auditable HTTP fetching.

Guarantees for every request:
- robots.txt is honoured for our User-Agent (a disallowed URL is never fetched);
- at most one request per host every `per_host_delay_s` seconds;
- transient failures (network errors, 429, 5xx) are retried with exponential
  backoff, honouring Retry-After when the server sends it;
- a response larger than `max_bytes` is refused while it downloads, so a
  broken or hostile server cannot fill memory or disk;
- every successful page is stored as a raw snapshot named by its SHA-256,
  which is the audit trail behind each quote.
"""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from protego import Protego
from tenacity import (
    RetryCallState,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from quotes.logging import get_logger

log = get_logger(__name__)

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER_S = 120.0
MAX_BYTES = 10_000_000  # article pages are under 1 MB; sitemaps a few MB


class FetchError(Exception):
    """A page could not be fetched; the reason is safe to log and store."""


class DisallowedByRobots(FetchError):
    pass


class TooLarge(FetchError):
    pass


class _Retryable(Exception):
    def __init__(self, status: int, retry_after: float | None) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.retry_after = retry_after


@dataclass(frozen=True)
class FetchResult:
    requested_url: str
    final_url: str
    status: int
    content: bytes
    sha256: str
    snapshot_path: Path

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


def _wait(state: RetryCallState) -> float:
    """Exponential backoff, unless the server told us how long to wait."""
    exc = state.outcome.exception() if state.outcome else None
    if isinstance(exc, _Retryable) and exc.retry_after is not None:
        return min(exc.retry_after, MAX_RETRY_AFTER_S)
    return float(wait_exponential(multiplier=1, min=1, max=30)(state))


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None  # HTTP-date form: fall back to exponential backoff


class Fetcher:
    def __init__(
        self,
        *,
        user_agent: str,
        snapshots_dir: Path,
        timeout_s: float = 30.0,
        per_host_delay_s: float = 1.0,
        max_attempts: int = 4,
        max_bytes: int = MAX_BYTES,
        client: httpx.Client | None = None,
    ) -> None:
        self.user_agent = user_agent
        self.snapshots_dir = snapshots_dir
        self.per_host_delay_s = per_host_delay_s
        self.max_attempts = max_attempts
        self.max_bytes = max_bytes
        self._client = client or httpx.Client(
            headers={"User-Agent": user_agent},
            timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, 15.0)),
            follow_redirects=True,
        )
        self._robots: dict[str, Protego] = {}
        self._last_request: dict[str, float] = {}
        self._lock = threading.Lock()

    # -------------------------------------------------------------- public ---

    def allowed(self, url: str) -> bool:
        return bool(self._robots_for(url).can_fetch(url, self.user_agent))

    def get(self, url: str, *, snapshot: bool = True) -> FetchResult:
        if not self.allowed(url):
            raise DisallowedByRobots(f"robots.txt disallows {url}")
        try:
            resp, content = self._get_with_retries(url)
        except _Retryable as exc:
            raise FetchError(f"gave up after {self.max_attempts} attempts: {exc}") from exc
        except httpx.HTTPError as exc:
            raise FetchError(f"{type(exc).__name__}: {exc}") from exc
        if resp.status_code >= 400:
            raise FetchError(f"HTTP {resp.status_code} for {url}")

        digest = hashlib.sha256(content).hexdigest()
        path = self._store_snapshot(url, digest, content) if snapshot else Path()
        return FetchResult(url, str(resp.url), resp.status_code, content, digest, path)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Fetcher:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ------------------------------------------------------------- private ---

    def _get_with_retries(self, url: str) -> tuple[httpx.Response, bytes]:
        @retry(
            retry=retry_if_exception_type((_Retryable, httpx.TransportError)),
            stop=stop_after_attempt(self.max_attempts),
            wait=_wait,
            reraise=True,
        )
        def attempt() -> tuple[httpx.Response, bytes]:
            self._throttle(url)
            with self._client.stream("GET", url) as resp:
                if resp.status_code in RETRYABLE_STATUS:
                    log.warning("fetch.retryable", url=url, status=resp.status_code)
                    raise _Retryable(
                        resp.status_code, _parse_retry_after(resp.headers.get("Retry-After"))
                    )
                return resp, self._read_capped(url, resp)

        return attempt()

    def _read_capped(self, url: str, resp: httpx.Response) -> bytes:
        """The body, refused as soon as it passes max_bytes (whatever the headers claim)."""
        declared = resp.headers.get("Content-Length", "")
        if declared.isdigit() and int(declared) > self.max_bytes:
            raise TooLarge(f"{url} declares {declared} bytes, more than {self.max_bytes}")
        body = bytearray()
        for chunk in resp.iter_bytes():
            body += chunk
            if len(body) > self.max_bytes:
                raise TooLarge(f"{url} is larger than {self.max_bytes} bytes")
        return bytes(body)

    def _throttle(self, url: str) -> None:
        """Keep at least per_host_delay_s between two requests to the same host."""
        host = urlsplit(url).netloc
        with self._lock:
            wait = self._last_request.get(host, 0.0) + self.per_host_delay_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_request[host] = time.monotonic()

    def _robots_for(self, url: str) -> Protego:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            try:
                self._throttle(origin)
                resp = self._client.get(f"{origin}/robots.txt")
                if resp.status_code == 200:
                    rules = resp.text
                elif resp.status_code in (401, 403):
                    rules = "User-agent: *\nDisallow: /"  # access refused: stay out
                else:
                    rules = ""  # RFC 9309: missing robots.txt means everything is allowed
            except httpx.HTTPError:
                rules = "User-agent: *\nDisallow: /"  # unknown: be conservative
            self._robots[origin] = Protego.parse(rules)
        return self._robots[origin]

    def _store_snapshot(self, url: str, digest: str, content: bytes) -> Path:
        host = urlsplit(url).netloc.replace(":", "_")
        path = self.snapshots_dir / host / f"{digest}.html"
        if not path.exists():  # content-addressed: identical pages are stored once
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        return path
