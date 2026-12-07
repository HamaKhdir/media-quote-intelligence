"""obsolescence checks

Revision ID: a7d2f9b4c681
Revises: f3a8c6e2b914
Create Date: 2026-12-06

`obsolescence_checks` holds every (older, newer) pair judged for
supersession; `quotes.superseded_by_id` records the applied result.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a7d2f9b4c681"
down_revision: str | Sequence[str] | None = "f3a8c6e2b914"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "obsolescence_checks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("quote_id", sa.BigInteger(), nullable=False),
        sa.Column("newer_id", sa.BigInteger(), nullable=False),
        sa.Column("distance", sa.Float(), nullable=False),
        sa.Column("verdict", sa.Boolean(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("llm_call_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["llm_call_id"], ["llm_calls.id"]),
        sa.ForeignKeyConstraint(["newer_id"], ["quotes.id"]),
        sa.ForeignKeyConstraint(["quote_id"], ["quotes.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("quote_id", "newer_id", name="uq_obsolescence_pair"),
    )
    op.create_index("ix_obsolescence_checks_quote_id", "obsolescence_checks", ["quote_id"])
    op.add_column("quotes", sa.Column("superseded_by_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_quotes_superseded_by_id_quotes", "quotes", "quotes", ["superseded_by_id"], ["id"]
    )


def downgrade() -> None:
    op.drop_constraint("fk_quotes_superseded_by_id_quotes", "quotes", type_="foreignkey")
    op.drop_column("quotes", "superseded_by_id")
    op.drop_index("ix_obsolescence_checks_quote_id", table_name="obsolescence_checks")
    op.drop_table("obsolescence_checks")
