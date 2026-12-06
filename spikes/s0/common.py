"""Shared helpers for the S0 source-access spike.

Spike code is intentionally small and throwaway: its job is to answer
"can we legally and technically reach each source?" before we design
the real adapters in S1/S2. Findings are recorded in docs/spikes/.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

import httpx
from protego import Protego

# An honest, identifiable User-Agent. We never impersonate a browser to get
# past bot protection: if a site refuses us, that is a finding, not a problem
# to work around.
USER_AGENT = "media-quote-intelligence/0.1 (research prototype)"

# Downloaded material is untrusted data: it lives outside the code directory.
REPO_ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = REPO_ROOT / "data" / "spike_s0"
OUT_DIR.mkdir(parents=True, exist_ok=True)

_robots_cache: dict[str, Protego] = {}


def client(connect_timeout: float = 10.0) -> httpx.Client:
    """HTTP client with conservative timeouts and redirects followed.

    Some hosts (GDELT) take ~9s just for the TLS handshake, so the connect
    timeout is configurable per source instead of one global value.
    """
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=httpx.Timeout(60.0, connect=connect_timeout),
        follow_redirects=True,
    )


def robots_for(http: httpx.Client, url: str) -> Protego:
    """Fetch and cache robots.txt for the URL's host.

    A missing robots.txt (404) means "everything allowed" per RFC 9309.
    A 401/403 on robots.txt itself is treated as "disallow all" to stay safe.
    """
    host = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
    if host not in _robots_cache:
        resp = http.get(f"{host}/robots.txt")
        if resp.status_code == 200:
            _robots_cache[host] = Protego.parse(resp.text)
        elif resp.status_code in (401, 403):
            _robots_cache[host] = Protego.parse("User-agent: *\nDisallow: /")
        else:
            _robots_cache[host] = Protego.parse("")
    return _robots_cache[host]


def allowed(http: httpx.Client, url: str) -> bool:
    """True if robots.txt permits our User-Agent to fetch this URL."""
    return robots_for(http, url).can_fetch(url, USER_AGENT)


def save(name: str, content: str | bytes) -> Path:
    """Persist raw downloaded content for later inspection / test fixtures."""
    path = OUT_DIR / name
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def report(name: str, data: dict) -> None:
    """Write a machine-readable result and print a short summary."""
    save(f"{name}.json", json.dumps(data, indent=2, ensure_ascii=False, default=str))
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str)[:4000])
