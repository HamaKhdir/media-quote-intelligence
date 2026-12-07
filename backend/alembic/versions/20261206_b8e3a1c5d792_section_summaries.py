"""section summaries

Revision ID: b8e3a1c5d792
Revises: a7d2f9b4c681
Create Date: 2026-12-06

`section_summaries` holds the LLM-written summary of each section of each
report, including summaries that code refused to print and why.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b8e3a1c5d792"
down_revision: str | Sequence[str] | None = "a7d2f9b4c681"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "section_summaries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("report_id", sa.Integer(), nullable=False),
        sa.Column("section", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("raw_text", sa.Text(), nullable=True),
        sa.Column("problems", JSONB, nullable=False),
        sa.Column("quote_ids", JSONB, nullable=False),
        sa.Column("llm_call_id", sa.Integer(), nullable=True),
        sa.Column("check_call_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["check_call_id"], ["llm_calls.id"]),
        sa.ForeignKeyConstraint(["llm_call_id"], ["llm_calls.id"]),
        sa.ForeignKeyConstraint(["report_id"], ["reports.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("report_id", "section", name="uq_section_summary"),
    )
    op.create_index("ix_section_summaries_report_id", "section_summaries", ["report_id"])


def downgrade() -> None:
    op.drop_index("ix_section_summaries_report_id", table_name="section_summaries")
    op.drop_table("section_summaries")
