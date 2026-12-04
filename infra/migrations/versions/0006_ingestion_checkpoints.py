"""Durable per-series cursors and per-batch ingestion checkpoints.

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE series_sync_state (
            series_id                 text PRIMARY KEY REFERENCES series (series_id),
            source_id                 text NOT NULL REFERENCES source (source_id),
            provider_cursor           jsonb NOT NULL DEFAULT '{}'::jsonb,
            last_vintage_date         date,
            last_successful_sync_at   timestamptz,
            updated_at                timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE ingestion_batch (
            batch_id       bigserial PRIMARY KEY,
            run_id         bigint NOT NULL REFERENCES ingestion_run (run_id),
            series_id      text NOT NULL REFERENCES series (series_id),
            batch_key      text NOT NULL,
            cursor_after   jsonb NOT NULL DEFAULT '{}'::jsonb,
            status         text NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'succeeded', 'failed')),
            attempt_count  integer NOT NULL DEFAULT 1 CHECK (attempt_count > 0),
            rows_fetched           integer NOT NULL DEFAULT 0 CHECK (rows_fetched >= 0),
            rows_inserted          integer NOT NULL DEFAULT 0 CHECK (rows_inserted >= 0),
            rows_skipped_missing   integer NOT NULL DEFAULT 0
                CHECK (rows_skipped_missing >= 0),
            rows_skipped_future    integer NOT NULL DEFAULT 0
                CHECK (rows_skipped_future >= 0),
            error                  text,
            started_at     timestamptz NOT NULL DEFAULT now(),
            finished_at    timestamptz,
            UNIQUE (run_id, series_id, batch_key)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_ingestion_batch_series_started
        ON ingestion_batch (series_id, started_at DESC)
        """
    )

    # All previously successful FRED series were stored atomically. Seed the
    # cursor from their latest existing vintage without changing observations.
    op.execute(
        """
        INSERT INTO series_sync_state (
            series_id, source_id, provider_cursor, last_vintage_date,
            last_successful_sync_at
        )
        SELECT
            s.series_id,
            s.source_id,
            CASE
                WHEN max(o.vintage_date) IS NULL THEN '{}'::jsonb
                ELSE jsonb_build_object('last_vintage_date', max(o.vintage_date)::text)
            END,
            max(o.vintage_date),
            CASE WHEN max(o.vintage_date) IS NULL THEN NULL ELSE now() END
        FROM series s
        LEFT JOIN observation o ON o.series_id = s.series_id
        WHERE s.source_id = 'fred'
        GROUP BY s.series_id, s.source_id
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE ingestion_batch")
    op.execute("DROP TABLE series_sync_state")
