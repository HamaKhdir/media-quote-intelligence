"""Run tracking that survives failures.

The run row is written and finalised in sessions of its own. If a step fails,
that step's transaction is rolled back, but the run is still recorded as
failed, with the error and the stats of the steps that did succeed.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from quotes.db import session_scope
from quotes.db.models import Run, RunStatus, RunType
from quotes.logging import get_logger

log = get_logger(__name__)


@dataclass
class RunHandle:
    id: int
    stats: dict[str, Any] = field(default_factory=dict)


@contextmanager
def tracked_run(run_type: RunType, params: dict[str, Any]) -> Iterator[RunHandle]:
    with session_scope() as session:
        run = Run(type=run_type, status=RunStatus.running, params=params, stats={})
        session.add(run)
        session.flush()
        handle = RunHandle(run.id)
    status, error = RunStatus.succeeded, None
    try:
        yield handle
    except Exception as exc:
        status, error = RunStatus.failed, f"{type(exc).__name__}: {exc}"
        log.error("run_failed", run_id=handle.id, error=error)
        raise
    finally:
        with session_scope() as session:
            run = session.get_one(Run, handle.id)
            run.status, run.error, run.stats = status, error, handle.stats
            run.finished_at = datetime.now(UTC)
