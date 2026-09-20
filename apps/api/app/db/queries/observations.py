"""Vintage-correct observation reads.

Every query on the observation table filters on vintage_date <= as_of.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

# For each observation date, the latest vintage that was known on as_of.
VINTAGE_QUERY = text(
    """
    SELECT DISTINCT ON (obs_date) obs_date, vintage_date, value
    FROM observation
    WHERE series_id = :series_id
      AND vintage_date <= :as_of
      AND (CAST(:start AS date) IS NULL OR obs_date >= CAST(:start AS date))
      AND (CAST(:end AS date) IS NULL OR obs_date <= CAST(:end AS date))
    ORDER BY obs_date, vintage_date DESC
    LIMIT :row_limit
    """
)


@dataclass(frozen=True, slots=True)
class ObservationRow:
    """One observation as known on the requested as_of date."""

    obs_date: date
    vintage_date: date
    value: Decimal


async def observations_as_of(
    conn: AsyncConnection,
    *,
    series_id: str,
    as_of: date,
    start: date | None,
    end: date | None,
    row_limit: int,
) -> list[ObservationRow]:
    """Return at most row_limit rows. Callers pass limit + 1 to detect truncation."""
    result = await conn.execute(
        VINTAGE_QUERY,
        {
            "series_id": series_id,
            "as_of": as_of,
            "start": start,
            "end": end,
            "row_limit": row_limit,
        },
    )
    return [
        ObservationRow(obs_date=r.obs_date, vintage_date=r.vintage_date, value=r.value)
        for r in result
    ]
