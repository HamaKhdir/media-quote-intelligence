"""Pieces shared by the JSON API and the file downloads.

Both read the same database session, the same report files and the same
search filters, so the security rules live in one place:
- the session never commits, and on Postgres every transaction is READ ONLY;
- report names must match YYYY-MM-DD, so a path never leaves the folder;
- search values are length-limited and dates must be YYYY-MM-DD.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

from fastapi import Depends, HTTPException, Query
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from quotes.config import REPO_ROOT, get_settings
from quotes.db import get_engine
from quotes.web.queries import PAGE_SIZE, STATES, QuoteFilter

NAME = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def read_only_engine() -> Engine:
    """The shared engine, with every transaction marked READ ONLY on Postgres.

    The database itself then refuses any INSERT, UPDATE, DELETE or DDL from
    the dashboard, whatever the code does. The setting belongs to the
    connection only while the dashboard holds it, and is reset when the
    connection goes back to the pool.
    """
    engine = get_engine()
    if engine.dialect.name == "postgresql":
        return engine.execution_options(postgresql_readonly=True)
    return engine


def get_session() -> Iterator[Session]:
    """A read-only session that never commits: the dashboard only reads."""
    session = sessionmaker(bind=read_only_engine())()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


Db = Annotated[Session, Depends(get_session)]
Text = Annotated[str, Query(max_length=200)]
PageNumber = Annotated[int, Query(ge=1)]


def pages(total: int) -> int:
    return max(1, math.ceil(total / PAGE_SIZE))


def url(path: str, **params: object) -> str:
    """A path with its query string; empty values are left out."""
    kept = {k: str(v) for k, v in params.items() if v not in (None, "")}
    return f"{path}?{urlencode(kept)}" if kept else path


# ---------------------------------------------------------------- reports ---


def reports_dir() -> Path:
    return get_settings().reports_dir


def results_dir() -> Path:
    """Where `quotes eval measure` writes its results."""
    return REPO_ROOT / "eval" / "results"


def newest_result() -> Path | None:
    """The newest dated results file (YYYY-MM-DD.json), if any."""
    found = sorted(p for p in results_dir().glob("*.json") if NAME.match(p.stem))
    return found[-1] if found else None


def report_names(folder: str = "") -> list[str]:
    root = reports_dir() / folder
    return sorted((p.stem for p in root.glob("*.md") if NAME.match(p.stem)), reverse=True)


def report_path(name: str, folder: str = "") -> Path:
    if not NAME.match(name):
        raise HTTPException(status_code=404)
    path = reports_dir() / folder / f"{name}.md"
    if not path.is_file():
        raise HTTPException(status_code=404)
    return path


def report_size(name: str, folder: str = "") -> int:
    return report_path(name, folder).stat().st_size


# ----------------------------------------------------------------- quotes ---


def _day(value: str, name: str) -> date | None:
    """An optional YYYY-MM-DD; an empty value means no limit."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{name} must be YYYY-MM-DD") from None


def quote_filter(q: str, speaker: str, state: str, since: str, until: str) -> QuoteFilter:
    if state and state not in STATES:
        raise HTTPException(status_code=400, detail="unknown state")
    return QuoteFilter(
        q.strip(), speaker.strip(), state, _day(since, "since"), _day(until, "until")
    )
