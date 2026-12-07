"""reverifications

Revision ID: c4f6b2d8e135
Revises: b8e3a1c5d792
Create Date: 2026-12-07

`reverifications` records every later download of an article made to check
that its quotes are still published, with the outcome and the page's hash.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c4f6b2d8e135"
down_revision: str | Sequence[str] | None = "b8e3a1c5d792"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "reverifications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("article_id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.String(length=20), nullable=False),
        sa.Column("quotes_checked", sa.Integer(), nullable=False),
        sa.Column("quotes_missing", sa.Integer(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=True),
        sa.Column("snapshot_path", sa.String(length=500), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"]),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_reverifications_article_id", "reverifications", ["article_id"])


def downgrade() -> None:
    op.drop_index("ix_reverifications_article_id", table_name="reverifications")
    op.drop_table("reverifications")
