# Spike S0 — Source access

**Date:** 2026-12-05 · **Branch:** `spike/s0-source-access` · **Code:** [`spikes/s0/`](../../spikes/s0/)

**Question:** Can each source be reached legally and technically, and which discovery channels give enough recall for (a) the daily run and (b) a backfill from 1 October 2026?

Run any probe with `uv run spikes/s0/<probe>.py` (dependencies are declared inline, PEP 723). Raw outputs are written to `data/spike_s0/` and are git-ignored.

---

## Summary

| Source | robots.txt | Daily discovery | Backfill discovery | Article parsing | Verdict |
|---|---|---|---|---|---|
| **BBC** | ✅ allowed | ✅ RSS + news sitemap | ✅ editor-curated topic pages ("War in Ukraine" reaches 1 Oct in ~10 pages) | ✅ JSON-LD + trafilatura | **In scope** |
| **Reuters** | ⛔ automated collection prohibited without written consent | — | — (GDELT unusable, see §3) | not attempted | **Blocked pending licence** |
| The Guardian | ✅ allowed (+ official Open Platform API) | API | API | API returns body text | In scope (S4) |
| ISW | ✅ allowed | sitemap | sitemap | to verify in S4 | In scope (S4) |
| GDELT DOC API | ✅ allowed | — | ⚠️ throttled + sparse | — | **Optional fallback only** |

---

## Findings

### 1. Reuters prohibits automated collection
`https://www.reuters.com/robots.txt` opens with a notice that automated collection of content is prohibited without prior written consent from Reuters, and it disallows generic user agents. **We did not fetch any Reuters page beyond robots.txt**, and we will not bypass this (no browser impersonation, no proxying through syndication partners without permission).

**Consequences for the design**
- We hoped to at least *discover* Reuters coverage via GDELT without contacting reuters.com; GDELT proved unusable (§3), so this is not available either.
- Quote extraction for Reuters needs a licensed feed (Reuters Connect / Reuters API via reutersagency.com). The Reuters adapter will target that interface and stay disabled until credentials exist.
- This limitation will be stated prominently in the README.

### 2. BBC is fully accessible and well structured
- **RSS** (`/news/world/europe/rss.xml`): 23 items, 5 Ukraine-related on the day of the probe. Good for the daily run, shallow.
- **News sitemap** (`https-index-uk-news.xml`): ~1,250 URLs covering about the last 48 hours, with `news:publication_date`. Primary daily channel.
- **Archive sitemap** (`https-index-uk-archive.xml`): 61 child sitemaps reaching back years. The most recent children contain ~17,600 `/news/articles/` URLs modified since 1 October 2026. However:
  - BBC article URLs are opaque IDs (`/news/articles/c6kgvyl8405jo`), so they cannot be filtered by keyword.
  - There are no titles in the archive sitemap.
  - `lastmod` is a *modification* date, not a publication date.
  → Brute-force fetching every URL to find Ukraine stories is wasteful and impolite. Backfill needs a titled index.
- **Topic pages** (`/news/topics/c1vw6q14rzqt` "War in Ukraine", `/news/topics/cx1m7zg0gzdt` "Ukraine"): server-rendered, paginated (`?page=N`, 42 pages × 24 items, capped at 1,000), with title, URL, type and `lastPublished` embedded in `window.__INITIAL_DATA__` (no JavaScript rendering needed).
  - "War in Ukraine" page 10 spans 23 Sep – 4 Oct 2026 → **1 October to today ≈ 10 requests, ~240 items**; page 42 reaches October 2025, so user-requested backfills (e.g. Aug–Sep 2026) are covered too.
  - Items are chosen by BBC editors → high precision. Recall is complemented by the news sitemap + title keyword rules, and by additional topics (Russia, Vladimir Putin, Volodymyr Zelensky).
- **Article parsing** (sample: a 2026-12-03 article on the Kremlin's reaction to a fake transcript):
  - JSON-LD type `ReportageNewsArticle` with `headline`, `datePublished`, `dateModified` and `author` → deterministic metadata.
  - trafilatura extracted 46 paragraphs (7.8k chars) of clean text; 23 direct-quote spans were detectable with a simple quotation-mark pattern, which supports the "code finds, LLM selects" design.
  - Residual boilerplate: a leading `- Published` line from BBC's UI → per-source boilerplate list + verification check V8.
  - RSS links carry tracking parameters (`?at_medium=RSS&at_campaign=rss`) → URLs must be canonicalised before de-duplication.

### 3. GDELT is not reliable enough to depend on
- **Slow:** the TLS handshake alone takes ~8–9 s (our initial 10 s connect timeout failed).
- **Heavily throttled:** HTTP 429 ("limit requests to one every 5 seconds") on most calls even with 6 s spacing, exponential backoff (6→12→24→48 s), and later with 90 s / 30 s pauses. Of 14 calls, 4 succeeded.
- **Sparse for our sources:** successful calls returned 3–4 BBC articles for 1 Oct 2026 and 0 for 4 Dec 2026, although the BBC RSS feed alone listed several Ukraine stories that week; `reuters.com` returned 0 for 15 Oct 2026.
- Error responses are plain text, not JSON (must be handled explicitly).

**Decision:** GDELT is dropped from the critical path. It stays a pluggable, optional discovery source (off by default) for publishers that lack sitemaps or topic pages.

---

## Decisions

1. **BBC:** daily = news sitemap + RSS + topic page 1 (union, de-duplicated by canonical URL); backfill = topic-page pagination until items are older than the requested start date. Every candidate is confirmed by fetching the page and reading `datePublished` from JSON-LD.
2. **Publication date** always comes from the article's JSON-LD, never from sitemap `lastmod`, topic-page `lastPublished` or GDELT `seendate`.
3. **Reuters:** out of scope until a licence is available; the adapter interface is ready for a licensed feed. No requests to reuters.com other than robots.txt.
4. **Coverage replacement:** The Guardian (official Open Platform API) and ISW (robots.txt allows) are added in S4 so that the system still covers more than one authoritative source.
5. **HTTP client:** per-source connect timeouts, exponential backoff on 429/5xx, honest User-Agent, robots.txt checked before every fetch.
6. **Untrusted input:** XML parsed with entity resolution and network access disabled (XXE); downloaded content stored outside the code tree and never committed.

## Open questions
- Does the company hold a Reuters licence or prefer a specific access route?
- Guardian Open Platform requires a (free) developer key — to be registered before S4.
