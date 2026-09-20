"""Reference tables: source, series, ingestion_run.

Revision ID: 0001
Revises:
"""

from __future__ import annotations

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.execute(
        r"""
        CREATE TABLE source (
            source_id          text PRIMARY KEY
                CHECK (source_id ~ '^[a-z][a-z0-9_]{1,31}$'),
            name               text NOT NULL,
            api_endpoint       text NOT NULL,
            status             text NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'degraded')),
            last_sync_at       timestamptz,
            rate_limit_per_min integer NOT NULL CHECK (rate_limit_per_min > 0)
        )
        """
    )
    op.execute(
        r"""
        CREATE TABLE series (
            series_id    text PRIMARY KEY
                CHECK (series_id ~ '^[a-z][a-z0-9_]*\.[A-Za-z0-9_-]+$'),
            source_id    text NOT NULL REFERENCES source (source_id),
            source_code  text NOT NULL,
            name         text NOT NULL,
            unit         text NOT NULL,
            frequency    text NOT NULL CHECK (frequency IN ('D', 'W', 'M', 'Q', 'A')),
            seasonal_adj text NOT NULL CHECK (seasonal_adj IN ('SA', 'NSA', 'NA')),
            geography    text NOT NULL,
            category     text NOT NULL,
            is_active    boolean NOT NULL DEFAULT true,
            first_obs    date,
            last_obs     date,
            metadata     jsonb NOT NULL DEFAULT '{}'::jsonb,
            UNIQUE (source_id, source_code)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE ingestion_run (
            run_id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            source_id             text NOT NULL REFERENCES source (source_id),
            started_at            timestamptz NOT NULL DEFAULT now(),
            finished_at           timestamptz,
            status                text NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'succeeded', 'failed')),
            series_requested      integer NOT NULL DEFAULT 0,
            rows_fetched          integer NOT NULL DEFAULT 0,
            rows_inserted         integer NOT NULL DEFAULT 0,
            rows_skipped_missing  integer NOT NULL DEFAULT 0,
            error                 text,
            detail                jsonb NOT NULL DEFAULT '{}'::jsonb
        )
        """
    )
    op.execute(
        "CREATE INDEX ingestion_run_source_started ON ingestion_run (source_id, started_at DESC)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE ingestion_run")
    op.execute("DROP TABLE series")
    op.execute("DROP TABLE source")
