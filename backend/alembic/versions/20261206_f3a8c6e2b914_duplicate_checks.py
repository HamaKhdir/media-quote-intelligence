"""duplicate checks

Revision ID: f3a8c6e2b914
Revises: e1b7d4a9c352
Create Date: 2026-12-06

Pairs that code found close but not near-verbatim are judged by the LLM;
every pair and its verdict is kept. `quotes.duplicate_method` records how a
duplicate was decided (text or llm).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f3a8c6e2b914"
down_revision: str | Sequence[str] | None = "e1b7d4a9c352"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "duplicate_checks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("quote_id", sa.BigInteger(), nullable=False),
        sa.Column("candidate_id", sa.BigInteger(), nullable=False),
        sa.Column("distance", sa.Float(), nullable=False),
        sa.Column("verdict", sa.Boolean(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("llm_call_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["candidate_id"], ["quotes.id"]),
        sa.ForeignKeyConstraint(["llm_call_id"], ["llm_calls.id"]),
        sa.ForeignKeyConstraint(["quote_id"], ["quotes.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("quote_id", "candidate_id", name="uq_duplicate_pair"),
    )
    op.create_index("ix_duplicate_checks_quote_id", "duplicate_checks", ["quote_id"])
    op.add_column("quotes", sa.Column("duplicate_method", sa.String(length=10), nullable=True))


def downgrade() -> None:
    op.drop_column("quotes", "duplicate_method")
    op.drop_index("ix_duplicate_checks_quote_id", table_name="duplicate_checks")
    op.drop_table("duplicate_checks")
