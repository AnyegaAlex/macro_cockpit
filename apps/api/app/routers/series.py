"""Series and observation endpoints."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.queries.observations import observations_as_of
from app.db.queries.series import get_series, list_series
from app.db.session import get_connection
from app.schemas.series import ObservationOut, ObservationsResponse, SeriesOut

router = APIRouter(prefix="/v1", tags=["series"])

SeriesIdPath = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]*\.[A-Za-z0-9_-]+$", max_length=64)]
Conn = Annotated[AsyncConnection, Depends(get_connection)]


@router.get("/series")
async def get_all_series(conn: Conn) -> list[SeriesOut]:
    """List active series."""
    return [SeriesOut.model_validate(s.model_dump()) for s in await list_series(conn)]


@router.get("/series/{series_id}/observations")
async def get_observations(
    request: Request,
    series_id: SeriesIdPath,
    conn: Conn,
    as_of: Annotated[
        date | None, Query(description="Knowledge date. Default: today (UTC).")
    ] = None,
    start: Annotated[date | None, Query(description="First observation date.")] = None,
    end: Annotated[date | None, Query(description="Last observation date.")] = None,
) -> ObservationsResponse:
    """Observations as known on as_of: the latest vintage on or before as_of for each date."""
    if start is not None and end is not None and start > end:
        raise HTTPException(status_code=422, detail="start must not be after end")
    effective_as_of = as_of if as_of is not None else datetime.now(UTC).date()

    series = await get_series(conn, series_id)
    if series is None:
        raise HTTPException(status_code=404, detail="Unknown series")

    max_rows: int = request.app.state.settings.max_observation_rows
    rows = await observations_as_of(
        conn,
        series_id=series_id,
        as_of=effective_as_of,
        start=start,
        end=end,
        row_limit=max_rows + 1,
    )
    if len(rows) > max_rows:
        raise HTTPException(
            status_code=422,
            detail=f"Result exceeds {max_rows} rows. Narrow the range with start and end.",
        )
    return ObservationsResponse(
        series=SeriesOut.model_validate(series.model_dump()),
        as_of=effective_as_of,
        start=start,
        end=end,
        count=len(rows),
        observations=[
            ObservationOut(obs_date=r.obs_date, vintage_date=r.vintage_date, value=r.value)
            for r in rows
        ],
    )
