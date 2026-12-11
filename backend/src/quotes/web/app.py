"""Read-only dashboard: reports, runs (the logs) and the quotes database.

Routes
- GET /                       latest daily report, rendered
- GET /reports                every daily and rebuilt report
- GET /reports/{name}[.md]    one daily report, rendered or as the raw file
- GET /rebuilt/{name}[.md]    one rebuilt report of a past day
- GET /runs, /runs/{id}       every pipeline run, its statistics and LLM calls
- GET /quotes, /quotes.csv    search the quotes; the same result as CSV
- GET /quotes/{id}            one quote with its full audit trail
- GET /health                 liveness check
- GET /api/...                the same data as JSON (see quotes.web.api)
- GET /app/...                the React dashboard, built into frontend/dist

Security
- Read-only by construction: every route is a GET, the database session is
  always rolled back, and there is no free-form SQL. Searches are bound
  parameters, with LIKE wildcards in the user's text escaped.
- Binds to 127.0.0.1 by default; authentication arrives with deployment (S3).
- Report names must match YYYY-MM-DD, so a path can never leave the reports
  directory (no path traversal).
- Markdown is converted to HTML and then sanitised with nh3 (allow-list of
  tags); every other value is HTML-escaped; every response carries a strict
  Content-Security-Policy (no scripts at all). The React app under /app gets
  a policy that allows only this site's own scripts and styles: nothing
  inline, nothing from another origin.
- CSV cells that a spreadsheet would run as a formula are neutralised.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime, time
from pathlib import Path

import markdown
import nh3
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse

from quotes.config import REPO_ROOT
from quotes.db.models import Quote, Run
from quotes.pipeline.report import REBUILT_DIR
from quotes.web import queries
from quotes.web.api import router as api_router
from quotes.web.common import (
    Db,
    PageNumber,
    Text,
    pages,
    quote_filter,
    report_names,
    report_path,
    report_size,
)
from quotes.web.queries import CSV_LIMIT, PAGE_SIZE, STATES, QuoteDetail
from quotes.web.views import (
    LONDON,
    definitions,
    e,
    layout,
    link,
    money,
    pager,
    pretty_json,
    table,
    url,
    when,
)

app = FastAPI(title="Media Quote Intelligence", docs_url=None, redoc_url=None)
app.include_router(api_router)

_ALLOWED_TAGS = {"h1", "h2", "h3", "p", "ul", "ol", "li", "a", "strong", "em", "code", "blockquote"}
# Forms only submit searches back to this site; nothing else is allowed.
_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'self'"
_APP_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; manifest-src 'self'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


@app.middleware("http")
async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
    response: Response = await call_next(request)
    app_page = request.url.path == "/app" or request.url.path.startswith("/app/")
    response.headers["Content-Security-Policy"] = _APP_CSP if app_page else _CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# ------------------------------------------------------------ React app ---


def frontend_dir() -> Path:
    return REPO_ROOT / "frontend" / "dist"


@app.get("/app", include_in_schema=False)
def app_root() -> RedirectResponse:
    return RedirectResponse("/app/")


@app.get("/app/{path:path}", include_in_schema=False)
def app_files(path: str) -> Response:
    """A built file of the React app, or its index.html for any page address.

    The resolved path must stay inside the build folder, so `..` cannot reach
    other files. Hashed assets are cached for a year; index.html never is.
    """
    root = frontend_dir().resolve()
    index = root / "index.html"
    if not index.is_file():
        return PlainTextResponse(
            "The dashboard is not built yet: cd frontend && npm ci && npm run build",
            status_code=404,
        )
    target = (root / path).resolve()
    if path and target.is_relative_to(root) and target.is_file():
        cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
        return FileResponse(target, headers={"Cache-Control": cache})
    if path.startswith("assets/") or "." in path.rsplit("/", 1)[-1]:
        raise HTTPException(status_code=404)  # a missing file, not a page address
    return FileResponse(index, headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------- reports ---


def render_html(md_text: str) -> str:
    raw = markdown.markdown(md_text, output_format="html")
    return nh3.clean(raw, tags=_ALLOWED_TAGS, attributes={"a": {"href"}}, url_schemes={"https"})


def _report_page(name: str, folder: str, route: str) -> str:
    md_text = report_path(name, folder).read_text(encoding="utf-8")
    recent = " · ".join(
        f"<strong>{e(n)}</strong>" if (n == name and not folder) else link(f"/reports/{n}", n)
        for n in report_names()[:14]
    )
    sub = f"Daily: {recent or 'none yet'} · {link(f'/{route}/{name}.md', 'download .md')}"
    return layout(f"Report {name}", render_html(md_text), section="", sub_html=sub)


def _download(name: str, folder: str) -> Response:
    return Response(
        report_path(name, folder).read_bytes(),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}.md"'},
    )


@app.get("/", response_class=HTMLResponse)
def latest() -> str:
    names = report_names()
    if not names:
        body = "<p>No report yet. Run <code>quotes run-daily</code>.</p>"
        return layout("Media Quote Intelligence", body, section="")
    return _report_page(names[0], "", "reports")


@app.get("/reports", response_class=HTMLResponse)
def reports() -> str:
    def rows(folder: str, route: str) -> list[list[str]]:
        found = []
        for name in report_names(folder):
            size = report_size(name, folder)
            found.append(
                [
                    link(f"/{route}/{name}", name),
                    f"{size / 1024:.1f} kB",
                    link(f"/{route}/{name}.md", "download .md"),
                ]
            )
        return found

    headers = ["Day", "Size", "File"]
    body = (
        "<h1>Reports</h1><h2>Daily reports</h2>"
        "<p class='muted'>Written on their own day: the rolling 14 days up to that day.</p>"
        + table(headers, rows("", "reports"), numeric=frozenset({1}))
        + "<h2>Rebuilt reports of past days</h2>"
        "<p class='muted'>Made later with <code>quotes report --as-of DAY</code> "
        "from stored data.</p>"
        + table(headers, rows(REBUILT_DIR, "rebuilt"), numeric=frozenset({1}))
    )
    return layout("Reports", body, section="Reports")


@app.get("/reports/{name}.md", response_class=PlainTextResponse)
def download(name: str) -> Response:
    return _download(name, "")


@app.get("/reports/{name}", response_class=HTMLResponse)
def show(name: str) -> str:
    return _report_page(name, "", "reports")


@app.get("/rebuilt/{name}.md", response_class=PlainTextResponse)
def download_rebuilt(name: str) -> Response:
    return _download(name, REBUILT_DIR)


@app.get("/rebuilt/{name}", response_class=HTMLResponse)
def show_rebuilt(name: str) -> str:
    return _report_page(name, REBUILT_DIR, "rebuilt")


# ------------------------------------------------------------------- runs ---


def _duration(run: Run) -> str:
    if run.finished_at is None:
        return ""
    seconds = int((run.finished_at - run.started_at).total_seconds())
    return f"{seconds // 60} min {seconds % 60} s" if seconds >= 60 else f"{seconds} s"


def _status(run: Run) -> str:
    cls = {"succeeded": "ok", "failed": "bad"}.get(run.status.value, "muted")
    return f'<span class="{cls}">{e(run.status.value)}</span>'


@app.get("/runs", response_class=HTMLResponse)
def runs(db: Db, page: PageNumber = 1) -> str:
    total = queries.count_runs(db)
    midnight = datetime.combine(datetime.now(LONDON).date(), time.min, tzinfo=LONDON)
    rows = [
        [
            link(f"/runs/{run.id}", run.id),
            e(run.type.value),
            _status(run),
            e(when(run.started_at)),
            e(_duration(run)),
            e(", ".join(run.stats) or run.params.get("step", "")),
            str(calls),
            money(cost),
        ]
        for run, calls, cost in queries.list_runs(
            db, limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE
        )
    ]
    headers = ["Run", "Type", "Status", "Started (London)", "Took", "Steps", "LLM calls", "Cost"]
    body = (
        "<h1>Runs</h1>"
        f"<p>{total} runs · LLM spend today {money(queries.spend(db, since=midnight))} · "
        f"all time {money(queries.spend(db))}</p>"
        + table(headers, rows, numeric=frozenset({6, 7}))
        + pager("/runs", page, pages(total))
    )
    return layout("Runs", body, section="Runs")


@app.get("/runs/{run_id}", response_class=HTMLResponse)
def run_detail(run_id: int, db: Db) -> str:
    run = db.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404)
    calls = queries.run_calls(db, run_id)
    call_rows = [
        [
            str(c.id),
            e(c.purpose),
            e(c.model),
            f"<code>{e(c.prompt_version)}</code>",
            str(c.input_tokens),
            str(c.output_tokens),
            money(c.cost_usd),
            f"{c.latency_ms} ms",
        ]
        for c in calls
    ]
    facts = [
        ("Type", e(run.type.value)),
        ("Status", _status(run)),
        ("Started (London)", e(when(run.started_at))),
        ("Finished", e(when(run.finished_at))),
        ("Took", e(_duration(run))),
        ("LLM calls", f"{len(calls)}, {money(sum(c.cost_usd for c in calls))}"),
    ]
    body = f"<h1>Run {run.id}</h1>" + definitions(facts)
    if run.error:
        body += f'<h2>Error</h2><pre class="bad">{e(run.error)}</pre>'
    body += "<h2>Parameters</h2>" + pretty_json(run.params)
    body += "<h2>Statistics by step</h2>" + pretty_json(run.stats)
    body += "<h2>LLM calls</h2>" + table(
        ["Call", "Purpose", "Model", "Prompt version", "In", "Out", "Cost", "Latency"],
        call_rows,
        numeric=frozenset({4, 5, 6, 7}),
    )
    return layout(f"Run {run.id}", body, section="Runs", sub_html=link("/runs", "all runs"))


# ----------------------------------------------------------------- quotes ---


def _short(text: str, limit: int = 160) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _quote_link(quote: Quote) -> str:
    return link(f"/quotes/{quote.id}", f"Q{quote.id}")


@app.get("/quotes", response_class=HTMLResponse)
def quotes(
    db: Db,
    q: Text = "",
    speaker: Text = "",
    state: Text = "",
    since: Text = "",
    until: Text = "",
    page: PageNumber = 1,
) -> str:
    flt = quote_filter(q, speaker, state, since, until)
    total = queries.count_quotes(db, flt)
    found = queries.find_quotes(db, flt, limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE)
    params = {"q": q, "speaker": speaker, "state": state, "since": since, "until": until}
    rows = [
        [
            _quote_link(quote),
            e(quote.publication_date.astimezone(LONDON).strftime("%Y-%m-%d")),
            e(quote.speaker or "Unattributed"),
            e(_short(quote.text)),
            e(queries.quote_state(quote)),
            link(quote.article_url, _short(quote.article_title, 60)),
        ]
        for quote in found
    ]
    options = "".join(
        f'<option value="{s}"{" selected" if s == state else ""}>{s}</option>' for s in STATES
    )
    counts = queries.state_counts(db)
    form = (
        '<form class="filters" method="get" action="/quotes">'
        f'<label>Text contains<input name="q" value="{e(q)}" maxlength="200"></label>'
        f'<label>Speaker contains<input name="speaker" value="{e(speaker)}" '
        'maxlength="200"></label>'
        f'<label>State<select name="state"><option value="">any</option>{options}'
        "</select></label>"
        f'<label>Published from<input type="date" name="since" value="{e(since)}"></label>'
        f'<label>to<input type="date" name="until" value="{e(until)}"></label>'
        "<button>Search</button></form>"
    )
    summary = " · ".join(f"{counts[s]} {s}" for s in STATES)
    body = (
        "<h1>Quotes</h1>"
        f'<p class="muted">In the database: {summary}. Nothing is ever deleted.</p>'
        + form
        + f"<p>{total} found · {link(url('/quotes.csv', **params), 'download as CSV')}</p>"
        + table(
            ["ID", "Published", "Speaker", "Text", "State", "Article"], rows, numeric=frozenset()
        )
        + pager("/quotes", page, pages(total), **params)
    )
    return layout("Quotes", body, section="Quotes")


CSV_COLUMNS = (
    "quote_id",
    "state",
    "text",
    "quote_type",
    "speaker",
    "speaker_role",
    "source_id",
    "source_name",
    "publication",
    "publication_date",
    "article_title",
    "article_url",
    "extraction_date",
    "topic_tags",
    "duplicate_of_id",
    "superseded_by_id",
)


def csv_cell(value: object) -> str:
    """A cell as text; one a spreadsheet would run as a formula gets a leading quote."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


@app.get("/quotes.csv")
def quotes_csv(
    db: Db,
    q: Text = "",
    speaker: Text = "",
    state: Text = "",
    since: Text = "",
    until: Text = "",
) -> Response:
    flt = quote_filter(q, speaker, state, since, until)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for quote in queries.find_quotes(db, flt, limit=CSV_LIMIT):
        writer.writerow(
            csv_cell(v)
            for v in (
                quote.id,
                queries.quote_state(quote),
                quote.text,
                quote.quote_type.value,
                quote.speaker,
                quote.speaker_role,
                quote.source_id,
                quote.source_name,
                quote.publication,
                quote.publication_date.isoformat(),
                quote.article_title,
                quote.article_url,
                quote.extraction_date.isoformat(),
                ";".join(quote.topic_tags),
                quote.duplicate_of_id,
                quote.superseded_by_id,
            )
        )
    return Response(
        out.getvalue().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="quotes.csv"'},
    )


def _verdict(value: bool | None) -> str:
    return {True: "yes", False: "no", None: "not judged yet"}[value]


def _reason_for_state(detail: QuoteDetail) -> str:
    quote, state = detail.quote, queries.quote_state(detail.quote)
    if state == "shown":
        return "Shown in reports while it is inside the 14-day window."
    if state == "duplicate" and detail.kept:
        how = {"text": "near-identical text (code)", "llm": "judged by the LLM"}.get(
            quote.duplicate_method or "", "unknown"
        )
        return f"Repeats {_quote_link(detail.kept)}, decided by {e(how)}. Shown under it."
    if state == "superseded" and detail.newer:
        return f"Made obsolete by the newer quote {_quote_link(detail.newer)}."
    if state == "withdrawn":
        info = (quote.verification or {}).get("reverify") or {}
        return f"No longer in its article: {e(info.get('detail', ''))} ({e(info.get('at', ''))})."
    return e(state)


@app.get("/quotes/{quote_id}", response_class=HTMLResponse)
def quote_page(quote_id: int, db: Db) -> str:
    detail = queries.quote_detail(db, quote_id)
    if detail is None:
        raise HTTPException(status_code=404)
    quote = detail.quote
    shown_as = (
        f"<em>Reported:</em> {e(quote.text)}"
        if quote.quote_type.value == "key_statement"
        else f"“{e(quote.text)}”"
    )
    body = f"<h1>Quote Q{quote.id}</h1><blockquote>{shown_as}</blockquote>"
    body += f"<p><strong>{e(queries.quote_state(quote))}</strong>: {_reason_for_state(detail)}</p>"

    body += "<h2>Metadata</h2>" + definitions(
        [
            ("Quote ID", str(quote.id)),
            ("Source ID / name", f"{quote.source_id} / {e(quote.source_name)}"),
            ("Publication", e(quote.publication or "")),
            ("Publication date", e(when(quote.publication_date))),
            ("Article", link(quote.article_url, quote.article_title)),
            ("Extraction date", e(when(quote.extraction_date))),
            ("Type", e(quote.quote_type.value)),
            ("Speaker", e(quote.speaker or "Unattributed")),
            ("Speaker role", e(quote.speaker_role or "")),
            ("Topic tags", e(", ".join(quote.topic_tags))),
            (
                "Position in article",
                f"paragraph {quote.paragraph_index}, characters "
                f"{quote.char_start} to {quote.char_end}",
            ),
            ("Article snapshot sha256", f"<code>{e(quote.article_sha256)}</code>"),
            ("Collected by", link(f"/runs/{quote.run_id}", f"run {quote.run_id}")),
            ("Selected by LLM call", e(quote.llm_call_id or "")),
            ("Last verified", e(when(quote.last_verified_at))),
        ]
    )

    checks = [
        [
            e(name),
            '<span class="ok">passed</span>' if c.get("ok") else '<span class="bad">failed</span>',
            e(c.get("detail", "")),
        ]
        for name, c in sorted((quote.verification or {}).items())
        if isinstance(c, dict)
    ]
    body += "<h2>Verification (deterministic checks)</h2>" + table(
        ["Check", "Result", "Detail"], checks, numeric=frozenset()
    )
    if detail.last_reverification:
        r = detail.last_reverification
        body += (
            f'<p class="muted">Article last re-downloaded {e(when(r.checked_at))}: '
            f"{e(r.outcome)}, {r.quotes_missing} of {r.quotes_checked} quotes missing.</p>"
        )

    if detail.claim:
        c = detail.claim
        body += "<h2>Claim (LLM summary, never shown as quote text)</h2>" + definitions(
            [
                ("Subject", e(c.subject)),
                ("Topic key", f"<code>{e(c.topic_key)}</code>"),
                ("Type", e(c.claim_type.value)),
                ("Value", e(c.value)),
            ]
        )

    def others(found: list[Quote]) -> str:
        return ", ".join(_quote_link(o) for o in found) or "none"

    body += "<h2>Duplicates</h2>"
    body += f"<p>Quotes that repeat this one: {others(detail.repeats)}</p>"
    body += table(
        ["Compared with", "Distance", "Same statement?", "Reason"],
        [
            [
                link(f"/quotes/{c.candidate_id}", f"Q{c.candidate_id}"),
                f"{c.distance:.3f}",
                e(_verdict(c.verdict)),
                e(c.reason or ""),
            ]
            for c in detail.duplicate_checks
        ],
        numeric=frozenset({1}),
    )
    body += "<h2>Obsolescence</h2>"
    body += f"<p>Quotes this one made obsolete: {others(detail.overtaken)}</p>"
    body += table(
        ["Newer quote", "Distance", "Superseded?", "Reason"],
        [
            [
                link(f"/quotes/{c.newer_id}", f"Q{c.newer_id}"),
                f"{c.distance:.3f}",
                e(_verdict(c.verdict)),
                e(c.reason or ""),
            ]
            for c in detail.obsolescence_checks
        ],
        numeric=frozenset({1}),
    )
    return layout(
        f"Quote Q{quote.id}", body, section="Quotes", sub_html=link("/quotes", "all quotes")
    )
