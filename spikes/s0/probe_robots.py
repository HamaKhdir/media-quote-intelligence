# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27", "protego>=0.3"]
# ///
"""S0 / step 1: what does each source's robots.txt allow?

robots.txt is checked before anything else because it decides whether a
source is in scope at all (legal + ethical gate), and it often lists the
sitemaps we will use for deterministic discovery.
"""

from __future__ import annotations

from common import USER_AGENT, allowed, client, report, robots_for

# Representative URLs per source: home, a news section, a sitemap and an article path.
PROBES = {
    "bbc.co.uk": [
        "https://www.bbc.co.uk/news",
        "https://www.bbc.co.uk/news/world/europe",
        "https://www.bbc.co.uk/news/articles/example",
    ],
    "bbc.com": [
        "https://www.bbc.com/news",
        "https://www.bbc.com/news/articles/example",
    ],
    "reuters.com": [
        "https://www.reuters.com/world/europe/",
        "https://www.reuters.com/world/europe/example-article-2026-12-01/",
        "https://www.reuters.com/arc/outboundfeeds/sitemap-index/?outputType=xml",
    ],
    "theguardian.com": ["https://www.theguardian.com/world/ukraine"],
    "understandingwar.org": ["https://www.understandingwar.org/backgrounder/example"],
    "api.gdeltproject.org": ["https://api.gdeltproject.org/api/v2/doc/doc"],
}


def main() -> None:
    results: dict[str, dict] = {"user_agent": USER_AGENT, "sources": {}}
    with client() as http:
        for source, urls in PROBES.items():
            rp = robots_for(http, urls[0])
            results["sources"][source] = {
                "allowed": {u: allowed(http, u) for u in urls},
                "sitemaps": list(rp.sitemaps),
                "crawl_delay": rp.crawl_delay(USER_AGENT),
            }
    report("robots", results)


if __name__ == "__main__":
    main()
