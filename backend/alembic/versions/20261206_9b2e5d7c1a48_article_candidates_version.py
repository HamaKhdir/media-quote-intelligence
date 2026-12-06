"""article candidates version

Revision ID: 9b2e5d7c1a48
Revises: 4f1c2a9e7b30
Create Date: 2026-12-06

Records which extractor versions have scanned each article, so a new
extractor (S2: key statements) rescans older articles. Existing rows stay
NULL, which means "scanned by an older extractor".
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "9b2e5d7c1a48"
down_revision: str | Sequence[str] | None = "4f1c2a9e7b30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("articles", sa.Column("candidates_version", sa.String(length=40), nullable=True))


def downgrade() -> None:
    op.drop_column("articles", "candidates_version")
