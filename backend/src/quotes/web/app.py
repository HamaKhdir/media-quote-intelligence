"""Read-only dashboard server: the JSON API, the React app and file downloads.

Routes
- GET /                       redirects to the React dashboard at /app/
- GET /app/...                the React dashboard, built into frontend/dist
- GET /api/...                the data as JSON (see quotes.web.api)
- GET /reports/{name}.md      one daily report as its raw file
- GET /rebuilt/{name}.md      one rebuilt report of a past day as its raw file
- GET /quotes.csv             a quote search as CSV (the same filters as /api/quotes)
- GET /health                 liveness check

Security
- Read-only by construction: every route is a GET, the database session is
  always rolled back, and there is no free-form SQL. Searches are bound
  parameters, with LIKE wildcards in the user's text escaped.
- Binds to 127.0.0.1 by default; authentication arrives with deployment (S3).
- Report names must match YYYY-MM-DD, so a path can never leave the reports
  directory (no path traversal); app files must resolve inside the build.
- Every response carries a Content-Security-Policy. The React app may load
  only this site's own scripts, styles and API: nothing inline, nothing from
  another origin. Everything else (JSON, CSV, Markdown) may load nothing.
- CSV cells that a spreadsheet would run as a formula are neutralised.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse

from quotes.config import REPO_ROOT
from quotes.pipeline.report import REBUILT_DIR
from quotes.web import queries
from quotes.web.api import router as api_router
from quotes.web.common import Db, Text, quote_filter, report_path
from quotes.web.queries import CSV_LIMIT

app = FastAPI(title="Media Quote Intelligence", docs_url=None, redoc_url=None)
app.include_router(api_router)

_CSP = "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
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


@app.get("/", include_in_schema=False)
def home() -> RedirectResponse:
    return RedirectResponse("/app/")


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


# -------------------------------------------------------------- downloads ---


def _download(name: str, folder: str) -> Response:
    return Response(
        report_path(name, folder).read_bytes(),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}.md"'},
    )


@app.get("/reports/{name}.md", response_class=PlainTextResponse)
def download(name: str) -> Response:
    return _download(name, "")


@app.get("/rebuilt/{name}.md", response_class=PlainTextResponse)
def download_rebuilt(name: str) -> Response:
    return _download(name, REBUILT_DIR)


# ------------------------------------------------------------- quote CSV ---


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
