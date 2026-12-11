"""Guarantees that only a real Postgres can show. Skipped on SQLite.

CI runs these in the job that has a Postgres service:
    uv run pytest -q -m integration
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from quotes.db import get_engine
from quotes.web.common import get_session

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        get_engine().dialect.name != "postgresql", reason="needs Postgres (docker compose up db)"
    ),
]


def test_the_dashboard_session_cannot_write() -> None:
    sessions = get_session()
    session = next(sessions)
    try:
        assert session.execute(text("SHOW transaction_read_only")).scalar() == "on"
        assert session.execute(text("SELECT count(*) FROM quotes")).scalar() is not None
        # WHERE false: even if this ever ran, it would change nothing.
        with pytest.raises(DBAPIError, match="read-only transaction"):
            session.execute(text("UPDATE quotes SET speaker = speaker WHERE false"))
    finally:
        sessions.close()


def test_the_same_connection_is_writable_again_after_the_dashboard() -> None:
    get_engine().dispose()  # an empty pool, so the next two checkouts share one connection
    sessions = get_session()
    session = next(sessions)
    pid = session.execute(text("SELECT pg_backend_pid()")).scalar()
    sessions.close()  # the read-only connection goes back to the pool
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT pg_backend_pid()")).scalar() == pid
        assert conn.execute(text("SHOW transaction_read_only")).scalar() == "off"
