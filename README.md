# Media Quote Intelligence

Collects verbatim media quotes about Russia's war on Ukraine, verifies them deterministically, and publishes a daily 14-day Markdown briefing. Every quote can be traced back to the exact bytes it came from.

> **Status:** S1, S2, S5 and S6 complete. The pipeline runs end to end on BBC News from 1 October 2026: discovery → article parsing → quote candidates → LLM selection → verification → claims → obsolescence → daily report, with a read-only dashboard over the reports, the runs and the database. See [Roadmap](#roadmap) for what comes next.

The task brief is kept verbatim in [`docs/original/TEST_TASK.md`](docs/original/TEST_TASK.md).

---

## Core idea: hallucination-proof by construction

LLMs are good at judging relevance and bad at copying text exactly. So the system never asks the model to copy anything.

| Step | Who | What |
|---|---|---|
| Find articles | **code** | RSS, news sitemaps and editor-curated topic pages, filtered by versioned regex rules ([`config/relevance_rules.yaml`](config/relevance_rules.yaml)). Every inclusion records the rules it matched. |
| Find quotes | **code** | Every span between double quotation marks, with its paragraph and character offsets, plus a guessed speaker from attribution verbs. |
| Find key statements | **code** | Whole sentences of reported speech without quotation marks ("Peskov said Moscow was ready for talks"), split with pysbd and kept only when an attribution verb names a speaker. Shown in the report as *Reported:*, never as a quote. |
| Judge quotes | **LLM** | Sees the candidates as `C1..Cn` and returns decisions **by ID only**. A JSON schema restricts the IDs to that article's list. |
| Write the quote | **code** | Copies the text from the candidate. The model's speaker is kept only if that exact string occurs in the article. |
| Verify | **code** | Ten deterministic checks ([`checks.py`](backend/src/quotes/verify/checks.py), 100% line and branch coverage enforced in CI): V1 exact substring of the stored paragraph **and** of the raw HTML snapshot, V2 single paragraph, V3 no ellipsis stitching, V4 speaker named near the quote, V5 complete metadata, V6 date sanity, V7 canonical URL on the source's own domain, V8 length and cleanliness, V9 no duplicates, V10 speaker known. |
| Summarise claims | **LLM** | One structured claim per verified quote (subject, topic key, type, value), again by local ID only. Claims are metadata for grouping and obsolescence, never shown as quote text. Code sets the as-of date (the article's publication date) and normalises the key. |
| Embed claims | **code** | A small local model ([fastembed](https://github.com/qdrant/fastembed), `bge-small-en-v1.5`, no API key, no cost) turns each claim into a vector stored with pgvector, behind a port so a hosted provider can replace it. |
| Group claims | **code** | Each new claim joins the cluster of its nearest claim, or starts one (a "related quotes" marker only; clusters chain too easily to decide anything). Duplicate *candidates* are kept quotes with the same speaker, from a different article, within cosine distance 0.15. Near-verbatim text (one outlet's transcript of another's) is a duplicate at once. |
| Judge duplicates | **LLM** | The remaining candidate pairs (at most three per quote) go to Haiku as `P1..Pn`, reason first and then a yes/no verdict. Every pair, verdict and call is stored in `duplicate_checks`. Duplicates are kept for audit and shown once, as *Also reported in*. |
| Re-verify | **code** | Every article with quotes in the 14-day window is downloaded again and each quote is checked against the page as it is now, with the same exact-text test as V1. A quote that is gone becomes `withdrawn` and leaves the report; it is never deleted, and the page without it is kept as evidence. A failed download withdraws nothing, and neither does a page that has lost most of its quotes at once, which is far more likely a consent wall or an error page than an edit. Live: 27 articles, 124 quotes, all still published, 35 seconds. |
| Find what may be outdated | **code** | Each shown quote whose claim can expire (a status, figure, forecast or position, never an event) is paired with up to five quotes published on a later London day within cosine distance 0.20. |
| Judge obsolescence | **LLM** | Haiku answers one question per pair `P1..Pn`, reason first: does the newer quote make the older one no longer current? Code refuses any "yes" whose newer quote is not shown or not from a later day. A superseded quote stays in the database, linked to the quote that overtook it, and leaves the report. |
| Summarise sections | **LLM, checked by code and by a second LLM call** | One or two sentences per section on what its quotes mean together. The writer sees only that section's quotes as `Q1..Qn` and names the ones it rests on. Code then refuses any text with more than two sentences, quotation marks, or a figure or name that is missing from those quotes. Text that passes goes to a checker call that lists every claim with the quotes that support it; code prints the summary only if every claim is marked supported and names a quote. A refused summary is retried with the reasons, three attempts at most, and otherwise the section says no summary is available. A place and its adjective count as one name (France, French). On the live report 6 of 7 sections got a summary; the seventh was refused three times for generalising from one Baltic state to all three. The checks prefer no summary to a doubtful one. |
| Report | **code** | Deterministic Markdown of non-obsolete quotes only. Summaries are labelled as generated and are the only LLM-written text. The header says what changed since the previous day's report (new quotes, which are also marked, and quotes that left the window, were superseded, merged or withdrawn) and how many quotes in the window are deliberately not shown. A self-check proves every quote appears byte-for-byte before the file is written; its sha256 is stored. |

This separation is an architectural rule, not just a convention: [import-linter](backend/pyproject.toml) fails CI if `quotes.verify` or `quotes.report.render` ever imports `quotes.llm`.

## Sources

| Source | Status |
|---|---|
| BBC News | ✅ In use. robots.txt allows it; discovery via RSS, news sitemap and topic pages; backfill via topic-page pagination. Text articles only: live pages and videos are not parsed yet. |
| Reuters | ⏸ Not collected. Reuters' robots.txt prohibits automated collection without written consent. The adapter will target a licensed feed. Details: [`docs/spikes/S0-source-access.md`](docs/spikes/S0-source-access.md). |
| The Guardian, ISW | Planned (S4) as additional authoritative sources. |

The collector identifies itself honestly, obeys robots.txt (it fails closed if robots.txt cannot be read), throttles per host, and retries only transient errors, honouring `Retry-After`.

## Measured cost

From the S1 live runs (Claude Haiku 5.5 for selection, `effort: low`):

| | |
|---|---|
| Per article | ≈ $0.001 (≈ 3.8k input, 1.2k output tokens) |
| 28 articles, 237 candidates | $0.026 |
| Full daily run (8 new articles) | 52 s, $0.005 |
| Key statements for 28 articles (158 candidates, 49 verified) | $0.021 |
| Claims for 113 verified quotes (24 articles) | $0.015 |
| Backfill 1 Oct – 6 Dec: 143 articles, 1,898 candidates, 721 verified quotes and their claims | $0.25 |
| Judging 114 duplicate candidate pairs | $0.007 |
| Judging 658 obsolescence pairs over the whole history (20 quotes superseded) | $0.048 |
| Section summaries for one report, written and checked (7 sections, 12 to 24 calls including retries) | $0.005–0.010 |
| Rebuilding the report of 20 Oct (274 quotes, 8 sections); a second rebuild of the same day | $0.015; $0 |

Every call is recorded in `llm_calls` (tokens, cost, latency, prompt version, request ID). A daily budget guard stops the pipeline *before* spending once the limit is reached, and identical requests are replayed from the database at no cost.

## Quick start

Requirements: Docker, [uv](https://docs.astral.sh/uv/), Python 3.12.

```bash
cp .env.example .env              # then set POSTGRES_PASSWORD and QUOTES_ANTHROPIC_API_KEY
docker compose up -d db           # Postgres 16 + pgvector, bound to 127.0.0.1 only
cd backend
uv sync
uv run alembic upgrade head
uv run quotes run-daily           # collect → candidates → select → verify → claims → re-verify → obsolescence → report
uv run quotes report --as-of 2026-10-20   # rebuild the report of a past day (add --no-summaries for no LLM cost)
uv run quotes serve               # dashboard on http://127.0.0.1:8000
```

Each step can also run on its own: `quotes collect`, `extract-candidates`, `select`, `promote`, `report`. Every step is idempotent, and every run is recorded in the `runs` table, failures included.

The first `quotes claims` run downloads the embedding model (about 65 MB) into `data/models/`; later runs work offline.

`quotes backfill --since 2026-10-01 [--until YYYY-MM-DD]` collects any past period (London days, inclusive) through the same steps as the daily run. Discovery walks BBC's editor-curated topic pages back in time and stops at the first page with nothing listed inside the period. Each article is kept only if its own JSON-LD publication date falls in the window. Re-running is safe: stored articles are skipped and judged candidates are never sent to the LLM again. Each backfill writes a coverage report (`data/reports/backfill/`) with articles and verified quotes per day, and names every day without articles together with how many items the topic pages listed for it.

`quotes refresh-metadata` re-derives publication names from the stored raw HTML snapshots when the parser improves (no network; idempotent; recorded as a `maintenance` run).

## Rebuilding a past day

`quotes report --as-of YYYY-MM-DD` rebuilds the 14-day report of any past day from stored data. It covers the brief's optional "user selects a past period" for the report side (the collection side is `quotes backfill`).

- A quote is hidden as superseded or as a duplicate only if the other quote had been published by that day; a quote withdrawn later is still shown. For 20 October this brings back six quotes that later quotes (25 October to 1 December) have since overtaken.
- The file carries no generation time, so the same day gives the same bytes; a test in CI and a live double run confirm it.
- It is a reconstruction, not a replay: the stored duplicate and obsolescence verdicts were made with all of today's quotes in view, and a run on that day might have compared other pairs.

## Dashboard

`quotes serve` starts a read-only dashboard on `http://127.0.0.1:8000`. It covers the three things the brief names: the latest Markdown files, the logs and the database.

| Page | What it shows |
|---|---|
| `/reports` | Daily reports and rebuilt reports of past days, each rendered as a page and downloadable as `.md` |
| `/runs` | Every run with its type, status, duration, steps, number of LLM calls and cost; total spend today and all time |
| `/runs/{id}` | One run: its parameters, the statistics of each step, the error if it failed, and every LLM call with prompt version, tokens, cost and latency |
| `/quotes` | Search over all verified quotes by text, speaker, state (shown, duplicate, superseded, withdrawn) and publication dates, 50 per page; `/quotes.csv` downloads the same selection |
| `/quotes/{id}` | The audit trail of one quote: every stored field, the result of each check V1–V10, its claim, its duplicates, and every obsolescence pair with the model's verdict and reason |

Design choices:

- **Read-only.** Every route is a `GET` and the database session is always rolled back, so no page can change data. There is no "run now" button: the pipeline is started from the command line or a scheduler.
- **No free SQL box.** "Access the database" is met with filters, a per-quote page and a CSV download instead. Filter values are bound parameters, and `%` and `_` in a search text are escaped.
- **No JavaScript and no external assets.** The Content-Security-Policy is `default-src 'none'` with inline styles only. All database text is HTML-escaped; rendered Markdown is sanitised with nh3.
- **CSV cells that start with `=`, `+`, `-` or `@` are prefixed with an apostrophe**, so a quote can never run as a spreadsheet formula. A download holds at most 10,000 rows.
- **Localhost only, no login.** Authentication and roles belong with deployment (S3), which the brief does not require.

## Database

Postgres, managed by Alembic migrations (reversible; CI runs up → down → up and `alembic check`).

- `quotes`: the brief's required fields (quote ID, text, source ID and name, publication date, article name and link, extraction date) are `NOT NULL`, so empty metadata is impossible at the database level. Each quote also stores speaker, role, offsets, topic tags, the article's content hash, the LLM call that selected it and the result of every check.
- `articles`: the parsed article plus a content-addressed raw HTML snapshot path and the relevance rules it matched.
- `quote_candidates`: everything code found, including what the LLM rejected and why.
- `claims`: one structured claim per verified quote, its embedding (pgvector), the embedding model that produced it and its cluster; a model change re-embeds and regroups every claim rather than mixing incomparable vectors.
- `quotes.duplicate_of_id` and `duplicate_method` (`text` or `llm`): link a quote to the kept quote that reports the same remark, so nothing is deleted.
- `duplicate_checks`: every candidate pair the LLM judged, with its verdict, reason and call.
- `quotes.superseded_by_id`: the newer quote that made this one obsolete. It is never cleared, so earlier reports stay consistent.
- `obsolescence_checks`: every older/newer pair the LLM judged, with its distance, verdict, reason and call.
- `reports.kind`: `daily` for a report written on its own day, `rebuild` for a past day reconstructed later. A rebuilt report is written under `rebuilt/` and is never taken for "yesterday's report".
- `reverifications`: every later download of an article made to check its quotes, with the outcome and the hash of the page as it was then.
- `section_summaries`: each report section's summary, the quotes it rests on, the writer and checker calls, and, for a refused one, what the model wrote and why it was refused.
- `llm_calls`, `runs`, `reports`: the audit trail.

## Engineering

- Python 3.12, SQLAlchemy 2, Alembic, httpx, trafilatura, extruct, Typer, FastAPI, the official Anthropic SDK.
- Quality gates in [CI](.github/workflows/ci.yml): ruff (including bandit security rules), mypy `--strict`, import contracts, pytest with coverage, migrations on a real Postgres, gitleaks over the full history, and pip-audit.
- Tests never touch the network or spend money: HTTP is mocked with respx and the LLM with a fake client. Fixtures are synthetic (no copyrighted article text in the repository).
- The dashboard binds to localhost, sanitises rendered HTML with nh3, rejects path traversal and sends a strict Content-Security-Policy.

## Roadmap

| Slice | Content |
|---|---|
| S0 ✅ | Source access spike |
| S1 ✅ | Walking skeleton |
| S2 ✅ | Depth: full V1–V10 checks, publication names, key statements, claims and embeddings, claim-level dedup |
| S4 🚧 | Backfill from 1 Oct 2026 and user-selected periods ✅, The Guardian and ISW as additional sources |
| S5 ✅ | Full report: claim-based obsolescence, checked LLM section summaries, "new since yesterday", re-verification, rebuild of any past day |
| S6 ✅ | Dashboard: reports (daily and rebuilt), runs with LLM calls and cost, quote search with CSV download, per-quote audit trail |
| S7 | Evaluation against a hand-labelled gold set |
| S3 | Deployment with invite-only authentication and roles (moved to the end: not required by the brief) |
| S8–S10 | Extras, hardening, documentation |

---

Author: Hama Khdir Hama
