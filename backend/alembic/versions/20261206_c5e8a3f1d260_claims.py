"""claims

Revision ID: c5e8a3f1d260
Revises: 9b2e5d7c1a48
Create Date: 2026-12-06

One structured claim per verified quote, with an embedding for grouping
claims about the same matter (pgvector). The vector has no fixed dimension:
its size depends on the embedding model, stored in `embedding_model`.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

from alembic import op

revision: str = "c5e8a3f1d260"
down_revision: str | Sequence[str] | None = "9b2e5d7c1a48"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CLAIM_TYPES = ("status", "figure", "forecast", "event", "position")


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "claims",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("quote_id", sa.BigInteger(), nullable=False),
        sa.Column("subject", sa.String(length=300), nullable=False),
        sa.Column("topic_key", sa.String(length=150), nullable=False),
        sa.Column("claim_type", sa.Enum(*CLAIM_TYPES, name="claim_type"), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("embedding", Vector(), nullable=True),
        sa.Column("embedding_model", sa.String(length=100), nullable=True),
        sa.Column("llm_call_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["llm_call_id"], ["llm_calls.id"]),
        sa.ForeignKeyConstraint(["quote_id"], ["quotes.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("quote_id", name="uq_claim_quote"),
    )
    op.create_index("ix_claims_topic_key", "claims", ["topic_key"])


def downgrade() -> None:
    op.drop_index("ix_claims_topic_key", table_name="claims")
    op.drop_table("claims")
    sa.Enum(name="claim_type").drop(op.get_bind(), checkfirst=False)
    op.execute("DROP EXTENSION IF EXISTS vector")
