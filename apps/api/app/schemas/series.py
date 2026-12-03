"""Response models. Numeric values are serialised as strings to keep full precision."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class SeriesOut(BaseModel):
    """Series metadata."""

    model_config = ConfigDict(extra="forbid")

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


class ObservationOut(BaseModel):
    """One value with its observation date and the vintage that supplied it."""

    model_config = ConfigDict(extra="forbid")

    obs_date: date
    vintage_date: date
    value: Decimal


class ObservationsResponse(BaseModel):
    """Observations of one series as known on as_of."""

    model_config = ConfigDict(extra="forbid")

    series: SeriesOut
    as_of: date
    start: date | None
    end: date | None
    count: int
    observations: list[ObservationOut]
