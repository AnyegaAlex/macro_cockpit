"""Count future observations excluded by provider adapters.

Revision ID: 0004
Revises: 0003
"""

from __future__ import annotations

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ingestion_run ADD COLUMN rows_skipped_future integer NOT NULL DEFAULT 0 "
        "CHECK (rows_skipped_future >= 0)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE ingestion_run DROP COLUMN rows_skipped_future")
