# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27", "protego>=0.3"]
# ///
"""S0 / step 4: can GDELT give us titled article lists for backfill?

BBC archive sitemaps reach back far enough but carry no titles, and BBC
article URLs are opaque IDs, so they cannot be filtered by keyword.
GDELT's DOC 2.0 API returns URL + title + date for a keyword/domain query,
which makes backfill discovery deterministic without fetching every page.

We also query reuters.com here: GDELT is a third-party index, so this tells
us how many Reuters articles exist *without* touching reuters.com itself.
"""

from __future__ import annotations

import time
from collections import Counter

import httpx

from common import client, report

API = "https://api.gdeltproject.org/api/v2/doc/doc"
QUERY = "(ukraine OR kyiv OR zelensky OR kremlin)"
DOMAINS = ["bbc.co.uk", "bbc.com", "reuters.com"]
# One sample day per period of the backfill window, plus a recent day.
DAYS = ["20261001", "20261015", "20261115", "20261204"]
# GDELT asks clients to keep to roughly one request every five seconds.
PAUSE_SECONDS = 6


def get_with_backoff(http, params: dict, attempts: int = 4):
    """GDELT returns 429 when called too often; back off exponentially and retry."""
    delay = PAUSE_SECONDS
    for attempt in range(attempts):
        try:
            resp = http.get(API, params=params)
            if resp.status_code != 429:
                return resp
        except httpx.TransportError:
            if attempt == attempts - 1:
                raise
        time.sleep(delay)
        delay *= 2
    return resp


def query_day(http, domain: str, day: str) -> dict:
    params = {
        "query": f"{QUERY} domainis:{domain} sourcelang:english",
        "mode": "artlist",
        "format": "json",
        "maxrecords": 250,
        "startdatetime": f"{day}000000",
        "enddatetime": f"{day}235959",
    }
    resp = get_with_backoff(http, params)
    try:
        articles = resp.json().get("articles", [])
    except ValueError:
        # GDELT answers errors (e.g. rate limit) as plain text, not JSON.
        return {"status": resp.status_code, "error": resp.text[:200]}
    return {
        "status": resp.status_code,
        "count": len(articles),
        "hit_max": len(articles) == 250,
        "url_prefixes": Counter("/".join(a["url"].split("/")[:5]) for a in articles).most_common(3),
        "sample": [{"title": a.get("title"), "url": a.get("url"), "seendate": a.get("seendate")}
                   for a in articles[:3]],
    }


def main() -> None:
    results: dict = {"query": QUERY, "results": {}}
    with client(connect_timeout=30.0) as http:
        for domain in DOMAINS:
            for day in DAYS:
                results["results"][f"{domain}:{day}"] = query_day(http, domain, day)
                time.sleep(PAUSE_SECONDS)
    report("gdelt", results)


if __name__ == "__main__":
    main()
