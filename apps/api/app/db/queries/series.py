"""Series metadata reads."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


class SeriesRow(BaseModel):
    """Series metadata as stored."""

    series_id: str
    source_id: str
    source_code: str
    name: str
    unit: str
    frequency: str
    seasonal_adj: str
    geography: str
    category: str
    vintage_method: str
    first_obs: date | None
    last_obs: date | None


_COLUMNS = """
    series_id, source_id, source_code, name, unit, frequency,
    seasonal_adj, geography, category, vintage_method, first_obs, last_obs
"""


async def list_series(conn: AsyncConnection) -> list[SeriesRow]:
    """All active series ordered by id."""
    result = await conn.execute(
        text(f"SELECT {_COLUMNS} FROM series WHERE is_active ORDER BY series_id")
    )
    return [SeriesRow.model_validate(dict(row._mapping)) for row in result]


async def get_series(conn: AsyncConnection, series_id: str) -> SeriesRow | None:
    """One series or None."""
    result = await conn.execute(
        text(f"SELECT {_COLUMNS} FROM series WHERE series_id = :series_id"),
        {"series_id": series_id},
    )
    row = result.first()
    return None if row is None else SeriesRow.model_validate(dict(row._mapping))
