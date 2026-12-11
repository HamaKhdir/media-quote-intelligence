# Media Quote Intelligence

Collects verbatim media quotes about Russia's war on Ukraine, verifies them deterministically, and publishes a daily 14-day Markdown briefing. Every quote can be traced back to the exact bytes it came from.

> **Status:** S1, S2, S5, S6, S7, S8, S9 and S10 complete. The pipeline runs end to end on BBC News from 1 October 2026: discovery → article parsing → quote candidates → LLM selection → verification → claims → obsolescence → daily report, with a read-only [React dashboard](#dashboard) over the reports, the runs and the database, and an [evaluation](#evaluation) against a hand-labelled gold set. See [Roadmap](#roadmap) for what comes next.

![The dashboard overview: quotes in reports, LLM spend against the daily budget, 30 days of activity, the latest report and the last run](docs/screenshots/overview.png)

The task brief is kept verbatim in [`docs/original/TEST_TASK.md`](docs/original/TEST_TASK.md).

Also: the security model in [`SECURITY.md`](SECURITY.md), and the main design decisions with their trade-offs in [`docs/adr/`](docs/adr/README.md).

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

```mermaid
flowchart TB
    subgraph collect["1 · Collect"]
        direction LR
        D["Discover articles<br/>RSS, sitemap, topic pages"] --> F["Fetch and snapshot<br/>robots.txt, sha256"] --> C["Find candidates<br/>quotes and statements"]
    end
    subgraph decide["2 · Select and verify"]
        direction LR
        S["Select by ID<br/>C1..Cn"] --> V["Verify V1–V10<br/>exact text in snapshot"]
    end
    subgraph analyse["3 · Claims and history"]
        direction LR
        CL["Write claim<br/>subject, type, value"] --> E["Embed locally<br/>fastembed"]
        E --> DU["Judge duplicate pairs"]
        E --> OB["Judge obsolescence pairs"]
        RV["Re-verify articles<br/>withdraw removed quotes"]
    end
    subgraph publish["4 · Publish"]
        direction LR
        R["Daily report<br/>deterministic Markdown,<br/>self-check, sha256"]
        DB[("Postgres + pgvector<br/>quotes, claims, checks,<br/>LLM calls, runs")] --> API["JSON API"] --> UI["React dashboard"]
    end
    collect --> decide --> analyse --> publish

    classDef code fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
    classDef llm fill:#ffedd5,stroke:#ea580c,color:#7c2d12
    classDef store fill:#f1f5f9,stroke:#475569,color:#0f172a
    class D,F,C,V,E,RV,R,API,UI code
    class S,CL,DU,OB llm
    class DB store
```

Blue steps are code; orange steps call the model, which only ever answers about items it is given by ID. Every model call and every decision is stored, so each quote can be traced from the report back to the snapshot it came from.

This separation is an architectural rule, not just a convention: [import-linter](backend/pyproject.toml) fails CI if `quotes.verify` or `quotes.report.render` ever imports `quotes.llm`.

## Sources

| Source | Status |
|---|---|
| BBC News | ✅ In use. robots.txt allows it; discovery via RSS, news sitemap and topic pages; backfill via topic-page pagination. Text articles only: live pages and videos are not parsed yet. |
| Reuters | ⏸ Not collected. Reuters' robots.txt prohibits automated collection without written consent. The adapter will target a licensed feed. Details: [`docs/spikes/S0-source-access.md`](docs/spikes/S0-source-access.md). |
| The Guardian | Not collected, by choice: this submission keeps to BBC. Adding it is feasible and simpler than BBC, see below. |
| ISW | Not collected, by choice. |

The collector identifies itself honestly, obeys robots.txt (it fails closed if robots.txt cannot be read), throttles per host, and retries only transient errors, honouring `Retry-After`.

### Adding a source: The Guardian as the example

Every source is an adapter that implements one small protocol, `SourceAdapter` in [`backend/src/quotes/sources/base.py`](backend/src/quotes/sources/base.py): list today's articles (`discover_daily`), list older ones for a backfill (`discover_since`), say which URLs are articles, and name the publication. Everything after an article is parsed into paragraphs (quote candidates, model selection, verification, claims, obsolescence, the report) does not know which source it came from. Two pieces are BBC-shaped today and would change: the command line creates the BBC adapter directly, where a small registry would choose adapters by source slug; and collection fetches HTML pages and parses them, where an API source would hand over its paragraphs directly.

The Guardian would be easier to add than BBC was. It publishes an official content API (the Open Platform, with a free developer key) that returns structured JSON with each article's headline, URL, publication date and body text, and filters by date range, section and tag. Discovery and a backfill from 1 October 2026 would be paged API queries instead of RSS, sitemaps and topic pages, and no HTML would need parsing. The adapter would store the API response as the article's snapshot, so verification would still check every quote against stored source bytes. The API's terms of use would need checking for the intended use before collecting.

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
| Second labeller for the 243-item gold set (Claude Sonnet, 25 calls) | $0.31 |

Every call is recorded in `llm_calls` (tokens, cost, latency, prompt version, request ID). A daily budget guard stops the pipeline *before* spending once the limit is reached, and identical requests are replayed from the database at no cost.

## Quick start

Requirements: Docker, [uv](https://docs.astral.sh/uv/), Python 3.12, and Node.js 22 for the dashboard. Everything up to the dashboard works without an API key and costs nothing.

```bash
git clone https://github.com/HamaKhdir/media-quote-intelligence.git
cd media-quote-intelligence
cp .env.example .env              # choose a database password: set it in POSTGRES_PASSWORD *and* in QUOTES_DATABASE_URL
docker compose up -d db           # Postgres 16 + pgvector, bound to 127.0.0.1 only
cd backend
uv sync
uv run alembic upgrade head
uv run pytest -q                  # about 400 tests, offline, no API key needed
cd ../frontend && npm ci && npm run build && cd ../backend   # the dashboard
uv run quotes serve               # open http://127.0.0.1:8000/ (empty until the first run)
```

To collect real data, set `QUOTES_ANTHROPIC_API_KEY` in `.env` and run the pipeline. A daily run costs a few cents at most (see [Measured cost](#measured-cost)), and `QUOTES_DAILY_LLM_BUDGET_USD` (default $1.00) stops the pipeline before it spends more:

```bash
uv run quotes run-daily           # collect → candidates → select → verify → claims → re-verify → obsolescence → report
uv run quotes report --as-of 2026-10-20   # rebuild the report of a past day (add --no-summaries for no LLM cost)
```

Without a key, every step that needs the model stops with `QUOTES_ANTHROPIC_API_KEY is not set`; nothing is sent anywhere.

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

`quotes serve` starts a read-only dashboard on `http://127.0.0.1:8000` (the home address opens `/app/`). It covers the three things the brief names: the latest Markdown files, the logs and the database.

The main interface is a React app at **`http://127.0.0.1:8000/app/`** with an overview (totals, LLM spend against the daily budget, 30 days of activity), a report reader, quote search with the audit trail of each quote, the run log, and the evaluation results. It is built once, then served by the same Python server:

```bash
cd frontend
npm ci
npm run build                     # writes frontend/dist, served at /app/
npm run dev                       # optional: live-reloading dev server on :5173, API proxied to :8000
```

Stack: React 19, TypeScript (strict), Vite, Tailwind CSS, TanStack Query and React Router. The TypeScript types are generated from the API's OpenAPI document (`npm run gen:api`), and CI fails if the Python response models and the frontend types ever drift apart. Charts are plain SVG; no chart library and no external fonts or CDNs.

| Page | What it shows |
|---|---|
| Overview | Quotes in reports, today's and all-time LLM spend against the daily budget, 30 days of quotes and spend, the latest report, the last run, and the state of every stored quote |
| Reports | Daily reports and rebuilt reports of past days, rendered for reading and downloadable as the raw `.md` file |
| Quotes | Search by text, speaker, state (shown, duplicate, superseded, withdrawn) and publication dates, 50 per page; the search lives in the address, so it can be shared; **Download CSV** exports the same selection |
| Quote | The audit trail of one quote: every stored field, the result of each check V1–V10, its claim, the quotes that repeat it, and every duplicate and obsolescence comparison with the model's verdict and reason |
| Runs | Every run with its type, status, duration, steps, LLM calls and cost; one run shows its parameters, the statistics of each step, the error if it failed, and every LLM call with prompt version, tokens, cost and latency |
| Evaluation | Precision and recall of each decision with their bounds, the sample counts, and agreement between the two labellers |

![The audit trail of one quote: the ten checks it passed, its metadata, its claim and the two quotes that repeat it](docs/screenshots/quote.png)

![Evaluation results: precision and recall with bounds, sample counts and Cohen's kappa for each of the four decisions](docs/screenshots/evaluation.png)

The app reads everything from a JSON API under `/api/` (overview, reports, runs, quotes, quote audit trail, evaluation results), described by the OpenAPI document at `/openapi.json`. The response shapes are Pydantic models in [`web/schemas.py`](backend/src/quotes/web/schemas.py). Besides the API, the server offers only the raw report files (`/reports/{day}.md`, `/rebuilt/{day}.md`) and the CSV export (`/quotes.csv`); these share one module with the API for the database session, report paths and search filters, so the rules below hold for all of them.

Design choices:

- **Read-only.** Every route is a `GET`, the database session is always rolled back, and on Postgres every dashboard transaction is `READ ONLY`, so the database itself refuses a write. There is no "run now" button: the pipeline is started from the command line or a scheduler.
- **No free SQL box.** "Access the database" is met with filters, a per-quote page and a CSV download instead. Filter values are bound parameters, and `%` and `_` in a search text are escaped.
- **No external assets, nothing inline.** The React app's Content-Security-Policy allows only this site's own scripts, styles and API (`script-src 'self'`, no `unsafe-inline`). React escapes every database text; reports are rendered with `react-markdown` with raw HTML dropped, and a lint rule forbids `dangerouslySetInnerHTML`. Links to articles open in a new tab with `rel="noopener noreferrer"`. Every other response (JSON, CSV, Markdown files) sends `default-src 'none'`, so it can load nothing.
- **CSV cells that start with `=`, `+`, `-` or `@` are prefixed with an apostrophe**, so a quote can never run as a spreadsheet formula. A download holds at most 10,000 rows.
- **Localhost only, no login.** Authentication and roles belong with deployment (S3), which the brief does not require.

## Evaluation

The brief asks that all material articles and quotes be detected. That claim is measured, not asserted: the pipeline's recorded decisions are compared with a hand-labelled gold set of 243 items.

| Task | Question | Items |
|---|---|---:|
| Articles | Is this listed article relevant to the war? | 40 |
| Passages | Is this passage a material quote? | 103 |
| Obsolescence | Does the newer quote make the older one obsolete? | 60 |
| Duplicates | Do the two quotes report the same remark? | 40 |

### How the gold set was made

1. **Rules first.** [`eval/LABELING_GUIDE.md`](eval/LABELING_GUIDE.md) defines every answer, with examples and a tie-break per task, and was written before any item was labelled.
2. **Seeded sample.** `quotes eval sample` draws the items with a fixed seed, in groups (for example: articles the rules kept, near misses, articles that matched nothing). The real size of each group is recorded in [`eval/gold/SAMPLE.json`](eval/gold/SAMPLE.json), so rates can be weighted back to the real data. The gold files hold URLs and character offsets, never article text.
3. **Two blind labellers.** The author labelled every item by hand (`quotes eval label`) without seeing the pipeline's decision. Claude Sonnet then answered the same questions from the guide (`quotes eval second`); the pipeline runs on Haiku, so the second labeller is not the system under test. Neither saw the other's answers. The human labels were committed before the second labeller ran.
4. **Agreement before adjudication** (`quotes eval agreement`), as Cohen's kappa: articles 0.79, passages 0.46, duplicates 0.40, obsolescence 0.06.
5. **Disputes settled by hand.** Where the two agreed (166 items) that answer is final. The 77 disputes were settled by the author, reading the second labeller's reason (`quotes eval resolve`): the first answer was kept in 10 and changed in 67.
6. **Locked.** `quotes eval lock` records the sha256 of each gold file in [`eval/gold/LOCK.json`](eval/gold/LOCK.json); measurement refuses a file that changed afterwards.

### Results

`quotes eval measure` reads back the system's decision for every item (relevance rules, model selection, obsolescence and duplicate verdicts, the exact-text rule) and writes [`eval/results/2026-12-11.md`](eval/results/2026-12-11.md). No model is called. Rates are weighted by group size; brackets are conservative bounds, wider than 95% intervals.

| Task | Precision | Recall | What it means |
|---|---|---|---|
| Articles | 80% (58–92%) | 100% (19–100%) | 4 of the 20 articles kept were not relevant. No refused article was relevant, but only 16 of 374 refusals were checked, so a high recall is not shown. |
| Passages | 65% (48–79%) | 59% (42–74%) | The model missed 15 of 37 material passages and selected 12 that are not. **The largest gap against the brief.** |
| Obsolescence | 50% (30–70%) | 47% (9–88%) | Half of the quotes hidden as superseded were still current, the more harmful error. The gold set itself is weak here (kappa 0.06). |
| Duplicates | 89% (66–95%) | 72% (45–89%) | Few distinct quotes hidden; some repeats still shown twice. |

Precision: of the items the system said yes to, the share that are yes in the gold set. Recall: of the gold yeses, the share the system found.

### Known limitations

- **The labeller built the system.** The written guide, the blind second labeller and the lock reduce that bias; they do not remove it.
- **The first pass read some rules loosely.** In the duplicates task several first answers treated "same topic" as "same remark"; 9 of the 12 disputes there were settled against the first answer. In the passages task 29 of 30 disputes were settled the second labeller's way. That is either careful re-reading or anchoring on the shown reason; the data cannot tell them apart.
- **Unequal views of an article.** For article relevance the person could open the article; the second labeller saw only the headline, URL and date.
- **Narrow article sample.** All 40 articles come from one day's BBC listings, and only 4 near misses existed that day.
- **Hard cases on purpose.** The obsolescence "judged current" group is the 40 closest of 630 pairs, not a random draw, so its weighted recall is pessimistic.
- **Extraction recall not measured.** Passages are measured among the candidates the code extracted from 12 random articles; no passage was added as missed, so what the extractor never offers is not counted. Intervals ignore that passages cluster by article.
- **Small sets.** The results show where the system is weak; they are not statistical proof.
- **No tuning on the gold set.** The prompts were written before it. Improving them needs a separate development sample; otherwise these numbers stop meaning anything.

### Reproduce

```bash
cd backend
uv run quotes eval agreement   # kappa between the two labellers
uv run quotes eval measure     # needs the database; checks the lock, writes eval/results/
```

`eval agreement` needs only the gold files. Everything else (`eval label`, `eval second`, `eval resolve`, `eval measure`) needs the local database, because gold items point into stored articles and the system's decisions are read from it. The second labeller cost $0.31 (25 calls); measurement costs nothing.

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
- Frontend: React 19, TypeScript, Vite, Tailwind CSS, TanStack Query, React Router; tested with Vitest and Testing Library against a mocked API.
- Quality gates in [CI](.github/workflows/ci.yml): ruff (including bandit security rules), mypy `--strict`, import contracts, pytest with coverage, migrations and integration tests on a real Postgres, gitleaks over the full history, and pip-audit; for the frontend, generated API types up to date, `tsc` strict, ESLint (type-checked rules), Vitest, a production build and npm audit.
- Tests never touch the network or spend money: HTTP is mocked with respx and the LLM with a fake client. Fixtures are synthetic (no copyrighted article text in the repository).
- The dashboard binds to localhost, renders no raw HTML, rejects path traversal and sends a strict Content-Security-Policy. What is trusted, what is not, and what is not covered yet: [`SECURITY.md`](SECURITY.md).

## Roadmap

| Slice | Content |
|---|---|
| S0 ✅ | Source access spike |
| S1 ✅ | Walking skeleton |
| S2 ✅ | Depth: full V1–V10 checks, publication names, key statements, claims and embeddings, claim-level dedup |
| S4 ✅ | Backfill from 1 Oct 2026 and user-selected periods. Further sources not built by choice; how to add one is described under [Sources](#adding-a-source-the-guardian-as-the-example) |
| S5 ✅ | Full report: claim-based obsolescence, checked LLM section summaries, "new since yesterday", re-verification, rebuild of any past day |
| S6 ✅ | Dashboard: reports (daily and rebuilt), runs with LLM calls and cost, quote search with CSV download, per-quote audit trail |
| S7 ✅ | Evaluation: labelling guide, 243-item gold set with two blind labellers and Cohen's kappa, locked by hash; precision and recall weighted by sample group |
| S8 ✅ | React and TypeScript dashboard on a typed JSON API, replacing the server-rendered pages |
| S3 | Deployment with invite-only authentication and roles (moved to the end: not required by the brief) |
| S9 ✅ | Documentation: security model, architecture decision records, pipeline diagram, a quick start tested from a fresh clone |
| S10 ✅ | Hardening: a size cap on downloads, read-only database transactions for the dashboard proven by an integration test on Postgres |

---

Author: Hama Khdir Hama
