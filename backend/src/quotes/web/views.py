"""HTML building blocks for the dashboard: one layout, escaped by default.

Every value that comes from the database or the request goes through `e`
(html.escape) before it reaches a page. Helpers that take ready-made HTML
say so in their parameter names.
"""

from __future__ import annotations

import html
import json
from datetime import datetime
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")
SECTIONS = (("Reports", "/reports"), ("Runs", "/runs"), ("Quotes", "/quotes"))

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
 body {{ font: 16px/1.55 system-ui, sans-serif; max-width: 72rem; margin: 2rem auto;
        padding: 0 1rem; color: #1f2328; }}
 h1 {{ font-size: 1.5rem; }} h2 {{ margin-top: 2rem; border-bottom: 1px solid #d0d7de; }}
 li {{ margin: .6rem 0; }} code {{ color: #57606a; font-size: .85em; }}
 nav {{ font-size: .95rem; margin-bottom: .5rem; }}
 nav.sub {{ font-size: .9rem; color: #57606a; margin-bottom: 1rem; }}
 a {{ color: #0969da; }}
 table {{ border-collapse: collapse; width: 100%; font-size: .9rem; }}
 th, td {{ text-align: left; padding: .35rem .6rem; border-bottom: 1px solid #d0d7de;
          vertical-align: top; }}
 th {{ background: #f6f8fa; }}
 td.num, th.num {{ text-align: right; white-space: nowrap; }}
 .ok {{ color: #1a7f37; }} .bad {{ color: #cf222e; }} .muted {{ color: #57606a; }}
 pre {{ background: #f6f8fa; padding: .8rem; overflow-x: auto; font-size: .85rem; }}
 form.filters {{ display: flex; flex-wrap: wrap; gap: .6rem; align-items: end;
                margin: 1rem 0; }}
 form.filters label {{ display: flex; flex-direction: column; font-size: .8rem;
                      color: #57606a; }}
 input, select, button {{ font: inherit; padding: .25rem .4rem; }}
 blockquote {{ margin: .6rem 0; padding: .2rem .9rem; border-left: 3px solid #d0d7de;
              color: #57606a; }}
 dl {{ display: grid; grid-template-columns: 12rem 1fr; gap: .3rem 1rem; }}
 dt {{ color: #57606a; }} dd {{ margin: 0; }}
</style></head>
<body><nav>{nav}</nav>{sub}{body}</body></html>"""


def e(value: object) -> str:
    """Escape any value for HTML text or a quoted attribute."""
    return html.escape("" if value is None else str(value), quote=True)


def layout(title: str, body_html: str, *, section: str, sub_html: str = "") -> str:
    links = [
        f"<strong>{name}</strong>" if name == section else f'<a href="{href}">{name}</a>'
        for name, href in SECTIONS
    ]
    sub = f'<nav class="sub">{sub_html}</nav>' if sub_html else ""
    return _PAGE.format(title=e(title), nav=" · ".join(links), sub=sub, body=body_html)


def when(moment: datetime | None) -> str:
    return moment.astimezone(LONDON).strftime("%Y-%m-%d %H:%M") if moment else ""


def money(usd: float | None) -> str:
    return f"${usd or 0:.4f}"


def table(headers: list[str], rows_html: list[list[str]], *, numeric: frozenset[int]) -> str:
    """A table from cells that are already safe HTML; `numeric` columns align right."""
    if not rows_html:
        return '<p class="muted">Nothing to show.</p>'

    def cell(tag: str, index: int, content: str) -> str:
        cls = ' class="num"' if index in numeric else ""
        return f"<{tag}{cls}>{content}</{tag}>"

    head = "".join(cell("th", i, e(h)) for i, h in enumerate(headers))
    body = "".join(
        "<tr>" + "".join(cell("td", i, c) for i, c in enumerate(row)) + "</tr>" for row in rows_html
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def pretty_json(value: Any) -> str:
    return f"<pre>{e(json.dumps(value, indent=2, ensure_ascii=False, default=str))}</pre>"


def link(href: str, label: object) -> str:
    return f'<a href="{e(href)}">{e(label)}</a>'


def url(path: str, **params: object) -> str:
    """A path with its query string; empty values are left out."""
    kept = {k: str(v) for k, v in params.items() if v not in (None, "")}
    return f"{path}?{urlencode(kept)}" if kept else path


def pager(path: str, page: int, pages: int, **params: object) -> str:
    if pages <= 1:
        return ""
    parts = [f"Page {page} of {pages}"]
    if page > 1:
        parts.append(link(url(path, **params, page=page - 1), "previous"))
    if page < pages:
        parts.append(link(url(path, **params, page=page + 1), "next"))
    return f'<p class="muted">{" · ".join(parts)}</p>'


def definitions(pairs_html: list[tuple[str, str]]) -> str:
    """A definition list: labels are escaped here, values are ready-made HTML."""
    return "<dl>" + "".join(f"<dt>{e(k)}</dt><dd>{v}</dd>" for k, v in pairs_html) + "</dl>"
