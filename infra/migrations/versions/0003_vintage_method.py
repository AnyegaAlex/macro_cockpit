"""Explicit vintage semantics per series.

Revision ID: 0003
Revises: 0002
"""

from __future__ import annotations

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE series
        ADD COLUMN vintage_method text NOT NULL DEFAULT 'provider'
        CHECK (vintage_method IN ('provider', 'first_observed'))
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE series DROP COLUMN vintage_method")
