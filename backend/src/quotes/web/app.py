"""Minimal read-only dashboard (S1 walking skeleton).

Routes
- GET /                   latest report, rendered
- GET /reports/{name}     one report, rendered (name = YYYY-MM-DD)
- GET /reports/{name}.md  the raw Markdown file, byte-for-byte
- GET /health             liveness check

Security
- Binds to 127.0.0.1 by default; authentication arrives with deployment (S3).
- Report names must match YYYY-MM-DD, so a path can never leave the reports
  directory (no path traversal).
- Markdown is converted to HTML and then sanitised with nh3 (allow-list of
  tags), and every response carries a strict Content-Security-Policy.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

import markdown
import nh3
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse

from quotes.config import get_settings

app = FastAPI(title="Media Quote Intelligence", docs_url=None, redoc_url=None)

_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ALLOWED_TAGS = {"h1", "h2", "h3", "p", "ul", "ol", "li", "a", "strong", "em", "code", "blockquote"}
_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
 body {{ font: 16px/1.55 system-ui, sans-serif; max-width: 60rem; margin: 2rem auto;
        padding: 0 1rem; color: #1f2328; }}
 h1 {{ font-size: 1.5rem; }} h2 {{ margin-top: 2rem; border-bottom: 1px solid #d0d7de; }}
 li {{ margin: .6rem 0; }} code {{ color: #57606a; font-size: .8em; }}
 nav {{ font-size: .9rem; color: #57606a; margin-bottom: 1rem; }}
 a {{ color: #0969da; }}
</style></head>
<body><nav>{nav}</nav>{body}</body></html>"""


def reports_dir() -> Path:
    return get_settings().reports_dir


def report_names() -> list[str]:
    return sorted((p.stem for p in reports_dir().glob("*.md") if _NAME.match(p.stem)), reverse=True)


def report_path(name: str) -> Path:
    if not _NAME.match(name):
        raise HTTPException(status_code=404)
    path = reports_dir() / f"{name}.md"
    if not path.is_file():
        raise HTTPException(status_code=404)
    return path


def render_html(md_text: str) -> str:
    raw = markdown.markdown(md_text, output_format="html")
    return nh3.clean(raw, tags=_ALLOWED_TAGS, attributes={"a": {"href"}}, url_schemes={"https"})


def page(title: str, body: str, current: str | None) -> str:
    links = []
    for name in report_names()[:14]:
        label = html.escape(name)
        links.append(
            f"<strong>{label}</strong>"
            if name == current
            else f'<a href="/reports/{label}">{label}</a>'
        )
    nav = "Reports: " + (" · ".join(links) or "none yet")
    if current:
        nav += f' · <a href="/reports/{html.escape(current)}.md">download .md</a>'
    return _PAGE.format(title=html.escape(title), nav=nav, body=body)


@app.middleware("http")
async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
    response: Response = await call_next(request)
    response.headers["Content-Security-Policy"] = _CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def latest() -> str:
    names = report_names()
    if not names:
        return page(
            "Media Quote Intelligence",
            "<p>No report yet. Run <code>quotes run-daily</code>.</p>",
            None,
        )
    return show(names[0])


@app.get("/reports/{name}.md", response_class=PlainTextResponse)
def download(name: str) -> Response:
    data = report_path(name).read_bytes()
    return Response(
        data,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}.md"'},
    )


@app.get("/reports/{name}", response_class=HTMLResponse)
def show(name: str) -> str:
    md_text = report_path(name).read_text(encoding="utf-8")
    return page(f"Report {name}", render_html(md_text), name)
