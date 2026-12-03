"""Append-only writes to the observation table."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.errors import VintageConflictError
from app.sources.base import Observation

CHUNK_SIZE = 20_000

_UNNEST = """
    unnest(CAST(:obs_dates AS date[]), CAST(:vintage_dates AS date[]), CAST(:vals AS numeric[]))
        AS t (obs_date, vintage_date, value)
"""

_COUNT_CONFLICTS = text(
    f"""
    SELECT count(*)
    FROM {_UNNEST}
    JOIN observation o
      ON o.series_id = CAST(:series_id AS text)
     AND o.obs_date = t.obs_date
     AND o.vintage_date = t.vintage_date
    WHERE o.value IS DISTINCT FROM t.value
    """
)

_INSERT = text(
    f"""
    INSERT INTO observation (series_id, obs_date, vintage_date, value, ingestion_run_id)
    SELECT CAST(:series_id AS text), t.obs_date, t.vintage_date, t.value, CAST(:run_id AS bigint)
    FROM {_UNNEST}
    ON CONFLICT (series_id, obs_date, vintage_date) DO NOTHING
    """
)

_INSERT_IF_CHANGED = text(
    f"""
    INSERT INTO observation (series_id, obs_date, vintage_date, value, ingestion_run_id)
    SELECT CAST(:series_id AS text), t.obs_date, t.vintage_date, t.value, CAST(:run_id AS bigint)
    FROM {_UNNEST}
    WHERE t.value IS DISTINCT FROM (
        SELECT o.value
        FROM observation o
        WHERE o.series_id = CAST(:series_id AS text)
          AND o.obs_date = t.obs_date
        ORDER BY o.vintage_date DESC
        LIMIT 1
    )
    ON CONFLICT (series_id, obs_date, vintage_date) DO NOTHING
    """
)

_REFRESH_SERIES_BOUNDS = text(
    """
    UPDATE series
    SET first_obs = bounds.first_obs, last_obs = bounds.last_obs
    FROM (
        SELECT min(obs_date) AS first_obs, max(obs_date) AS last_obs
        FROM observation
        WHERE series_id = :series_id
    ) AS bounds
    WHERE series.series_id = :series_id
    """
)


def _chunks(rows: Sequence[Observation]) -> list[Sequence[Observation]]:
    return [rows[i : i + CHUNK_SIZE] for i in range(0, len(rows), CHUNK_SIZE)]


def _arrays(rows: Sequence[Observation]) -> dict[str, list[date] | list[Decimal]]:
    return {
        "obs_dates": [r.obs_date for r in rows],
        "vintage_dates": [r.vintage_date for r in rows],
        "vals": [r.value for r in rows],
    }


async def insert_observations(
    conn: AsyncConnection,
    *,
    series_id: str,
    run_id: int,
    rows: Sequence[Observation],
    suppress_unchanged: bool = False,
) -> int:
    """Insert rows for one series and return how many were new.

    Existing keys are left untouched (ON CONFLICT DO NOTHING). For provider-native vintages,
    a changed value for an existing key raises VintageConflictError. For first-observed sources,
    unchanged values are suppressed and same-day conflicts retain the first daily value because
    the schema records vintage dates, not intraday observation timestamps.
    Runs inside the caller's transaction.
    """
    inserted = 0
    for chunk in _chunks(rows):
        arrays = _arrays(chunk)
        conflicts = (
            await conn.execute(_COUNT_CONFLICTS, {"series_id": series_id, **arrays})
        ).scalar_one()
        if conflicts and not suppress_unchanged:
            raise VintageConflictError(
                f"{series_id}: {conflicts} stored vintages differ from the source values"
            )
        statement = _INSERT_IF_CHANGED if suppress_unchanged else _INSERT
        result = await conn.execute(statement, {"series_id": series_id, "run_id": run_id, **arrays})
        inserted += int(result.rowcount)
    await conn.execute(_REFRESH_SERIES_BOUNDS, {"series_id": series_id})
    return inserted
