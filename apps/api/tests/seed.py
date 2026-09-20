"""Insert helpers for tests. Values are (obs_date, vintage_date, value)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

Row = tuple[date, date, str]


async def seed_series(
    conn: AsyncConnection, series_id: str = "fred.PAYEMS", source_code: str = "PAYEMS"
) -> int:
    """Create the source, the series, and one ingestion run. Returns the run id."""
    await conn.execute(
        text(
            """
            INSERT INTO source (source_id, name, api_endpoint, rate_limit_per_min)
            VALUES ('fred', 'FRED', 'https://api.stlouisfed.org/fred', 120)
            ON CONFLICT DO NOTHING
            """
        )
    )
    await conn.execute(
        text(
            """
            INSERT INTO series (series_id, source_id, source_code, name, unit, frequency,
                                seasonal_adj, geography, category)
            VALUES (:sid, 'fred', :code, 'Test series', 'thousands_of_persons',
                    'M', 'SA', 'US', 'labor')
            ON CONFLICT DO NOTHING
            """
        ),
        {"sid": series_id, "code": source_code},
    )
    result = await conn.execute(
        text("INSERT INTO ingestion_run (source_id) VALUES ('fred') RETURNING run_id")
    )
    return int(result.scalar_one())


async def seed_observations(
    conn: AsyncConnection, series_id: str, run_id: int, rows: Sequence[Row]
) -> None:
    """Insert observation rows."""
    await conn.execute(
        text(
            """
            INSERT INTO observation (series_id, obs_date, vintage_date, value, ingestion_run_id)
            VALUES (:sid, :obs, :vin, :val, :run)
            """
        ),
        [
            {"sid": series_id, "obs": obs, "vin": vin, "val": Decimal(val), "run": run_id}
            for obs, vin, val in rows
        ],
    )
