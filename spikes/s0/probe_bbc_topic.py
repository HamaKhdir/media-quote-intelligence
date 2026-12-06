# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27", "protego>=0.3"]
# ///
"""S0 / step 5: can BBC's own topic pages replace GDELT for backfill?

GDELT proved slow, heavily rate-limited and incomplete for BBC (see the
findings doc). BBC curates a "War in Ukraine" topic page whose items are
chosen by BBC editors, which is both a deterministic and a high-precision
discovery channel. This probe checks pagination depth and whether each
page exposes titles, URLs and timestamps without rendering JavaScript.
"""

from __future__ import annotations

import json
import re
import time

from common import allowed, client, report, save

TOPICS = {
    "war_in_ukraine": "https://www.bbc.co.uk/news/topics/c1vw6q14rzqt",
    "ukraine": "https://www.bbc.co.uk/news/topics/cx1m7zg0gzdt",
}
PAGES_TO_SAMPLE = [1, 2, 5, 10, 20, 42]
PAUSE_SECONDS = 2


def items_from_page(page_html: str) -> list[dict]:
    """Extract article items from the page's embedded JSON state.

    BBC topic pages are server-rendered and embed their data as a JSON string
    in window.__INITIAL_DATA__. Reading that is more robust than CSS selectors,
    which change with every redesign.
    """
    m = re.search(r'window\.__INITIAL_DATA__\s*=\s*("(?:[^"\\]|\\.)*")', page_html)
    if not m:
        return []
    data = json.loads(json.loads(m.group(1)))  # JSON string containing JSON
    found: list[dict] = []

    def walk(node):
        if isinstance(node, dict):
            title = node.get("contentTitle") or node.get("title")
            ts = node.get("lastPublished")
            href = node.get("href") or node.get("url") or ""
            if ts and isinstance(title, str) and isinstance(href, str) and href:
                found.append({"title": title, "href": href, "type": node.get("type"),
                              "timestamp": ts})
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    seen, unique = set(), []
    for it in found:
        if it["href"] not in seen:
            seen.add(it["href"])
            unique.append(it)
    return unique


def main() -> None:
    results: dict = {}
    with client() as http:
        for name, base in TOPICS.items():
            results[name] = {"allowed": allowed(http, base), "pages": {}}
            if not results[name]["allowed"]:
                continue
            for page in PAGES_TO_SAMPLE:
                resp = http.get(base, params={"page": page})
                if page == 1:
                    save(f"bbc_topic_{name}_p1.html", resp.text)
                items = items_from_page(resp.text) if resp.status_code == 200 else []
                stamps = sorted(str(i["timestamp"]) for i in items)
                results[name]["pages"][page] = {
                    "status": resp.status_code, "items": len(items),
                    "oldest": stamps[0] if stamps else None,
                    "newest": stamps[-1] if stamps else None,
                    "sample": items[:2],
                }
                time.sleep(PAUSE_SECONDS)
    report("bbc_topic", results)


if __name__ == "__main__":
    main()
