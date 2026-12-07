"""report kind

Revision ID: d9a1e7c3f426
Revises: c4f6b2d8e135
Create Date: 2026-12-07

`reports.kind` separates a report written on its own day (`daily`) from a
past day rebuilt later (`rebuild`), so a rebuilt report is never taken for
"yesterday's report". Existing rows are daily reports.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d9a1e7c3f426"
down_revision: str | Sequence[str] | None = "c4f6b2d8e135"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "reports",
        sa.Column("kind", sa.String(length=10), server_default="daily", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("reports", "kind")
