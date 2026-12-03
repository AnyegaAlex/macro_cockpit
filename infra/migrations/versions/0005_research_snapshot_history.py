"""Persist generated research snapshots and their HTML report archive.

Revision ID: 0005
Revises: 0004
"""

from __future__ import annotations

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE research_snapshot (
            snapshot_id bigserial PRIMARY KEY,
            as_of_date date NOT NULL,
            generated_at timestamptz NOT NULL DEFAULT now(),
            report_path text NOT NULL UNIQUE,
            report_html text NOT NULL,
            macro_state jsonb NOT NULL,
            metadata jsonb NOT NULL
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_research_snapshot_generated_at ON research_snapshot (generated_at DESC)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE research_snapshot")
