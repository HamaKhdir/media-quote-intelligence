"""claim clusters and duplicates

Revision ID: e1b7d4a9c352
Revises: c5e8a3f1d260
Create Date: 2026-12-06

`claims.cluster_id` groups claims about the same matter (for obsolescence).
`quotes.duplicate_of_id` links a quote to the kept quote that makes the same
claim by the same speaker in another article.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e1b7d4a9c352"
down_revision: str | Sequence[str] | None = "c5e8a3f1d260"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("claims", sa.Column("cluster_id", sa.Integer(), nullable=True))
    op.create_index("ix_claims_cluster_id", "claims", ["cluster_id"])
    op.add_column("quotes", sa.Column("duplicate_of_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_quotes_duplicate_of_id_quotes", "quotes", "quotes", ["duplicate_of_id"], ["id"]
    )


def downgrade() -> None:
    op.drop_constraint("fk_quotes_duplicate_of_id_quotes", "quotes", type_="foreignkey")
    op.drop_column("quotes", "duplicate_of_id")
    op.drop_index("ix_claims_cluster_id", table_name="claims")
    op.drop_column("claims", "cluster_id")
