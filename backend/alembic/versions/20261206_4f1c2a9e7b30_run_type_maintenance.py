"""run type maintenance

Revision ID: 4f1c2a9e7b30
Revises: d7a194a55dad
Create Date: 2026-12-06

Adds the 'maintenance' run type (e.g. re-deriving metadata from snapshots).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "4f1c2a9e7b30"
down_revision: str | Sequence[str] | None = "d7a194a55dad"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_VALUES = "'daily', 'backfill', 'new_source'"


def upgrade() -> None:
    op.execute("ALTER TYPE run_type ADD VALUE IF NOT EXISTS 'maintenance'")


def downgrade() -> None:
    # Postgres cannot drop an enum value, so the type is rebuilt. The cast
    # fails if maintenance runs exist: the downgrade refuses to delete audit rows.
    op.execute("ALTER TYPE run_type RENAME TO run_type_old")
    op.execute(f"CREATE TYPE run_type AS ENUM ({OLD_VALUES})")
    op.execute("ALTER TABLE runs ALTER COLUMN type TYPE run_type USING type::text::run_type")
    op.execute("DROP TYPE run_type_old")
