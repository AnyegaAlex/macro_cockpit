"""Series manifest loading and synchronisation into the database."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


class SourceDef(BaseModel):
    """A data provider entry in the manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    name: str
    api_endpoint: str
    rate_limit_per_min: int = Field(gt=0)


class SeriesDef(BaseModel):
    """A series entry in the manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    series_id: str = Field(pattern=r"^[a-z][a-z0-9_]*\.[A-Za-z0-9_-]+$")
    source_id: str
    source_code: str
    name: str
    unit: str
    frequency: Literal["D", "W", "M", "Q", "A"]
    seasonal_adj: Literal["SA", "NSA", "NA"]
    geography: str
    category: str
    is_active: bool = True
    vintage_method: Literal["provider", "first_observed"] = "provider"


class Registry(BaseModel):
    """The full manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int
    sources: tuple[SourceDef, ...]
    series: tuple[SeriesDef, ...]

    @model_validator(mode="after")
    def _check_references(self) -> Registry:
        source_ids = {source.source_id for source in self.sources}
        if len(source_ids) != len(self.sources):
            raise ValueError("duplicate source_id in registry")
        series_ids = [series.series_id for series in self.series]
        if len(set(series_ids)) != len(series_ids):
            raise ValueError("duplicate series_id in registry")
        pairs = [(series.source_id, series.source_code) for series in self.series]
        if len(set(pairs)) != len(pairs):
            raise ValueError("duplicate (source_id, source_code) in registry")
        for series in self.series:
            if series.source_id not in source_ids:
                raise ValueError(f"{series.series_id} references unknown source {series.source_id}")
        return self

    def series_for_source(self, source_id: str) -> tuple[SeriesDef, ...]:
        """Active series of one source."""
        return tuple(s for s in self.series if s.source_id == source_id and s.is_active)


def load_registry(path: Path) -> Registry:
    """Read and validate the manifest file."""
    with path.open(encoding="utf-8") as handle:
        return Registry.model_validate(json.load(handle))


_UPSERT_SOURCE = text(
    """
    INSERT INTO source (source_id, name, api_endpoint, rate_limit_per_min)
    VALUES (:source_id, :name, :api_endpoint, :rate_limit_per_min)
    ON CONFLICT (source_id) DO UPDATE SET
        name = EXCLUDED.name,
        api_endpoint = EXCLUDED.api_endpoint,
        rate_limit_per_min = EXCLUDED.rate_limit_per_min
    """
)

_UPSERT_SERIES = text(
    """
    INSERT INTO series (series_id, source_id, source_code, name, unit, frequency,
                        seasonal_adj, geography, category, is_active, vintage_method)
    VALUES (:series_id, :source_id, :source_code, :name, :unit, :frequency,
            :seasonal_adj, :geography, :category, :is_active, :vintage_method)
    ON CONFLICT (series_id) DO UPDATE SET
        source_id = EXCLUDED.source_id,
        source_code = EXCLUDED.source_code,
        name = EXCLUDED.name,
        unit = EXCLUDED.unit,
        frequency = EXCLUDED.frequency,
        seasonal_adj = EXCLUDED.seasonal_adj,
        geography = EXCLUDED.geography,
        category = EXCLUDED.category,
        is_active = EXCLUDED.is_active,
        vintage_method = EXCLUDED.vintage_method
    """
)


async def sync_registry(conn: AsyncConnection, registry: Registry) -> None:
    """Upsert sources and series from the manifest. Runs inside the caller's transaction."""
    for source in registry.sources:
        await conn.execute(_UPSERT_SOURCE, source.model_dump())
    for series in registry.series:
        await conn.execute(_UPSERT_SERIES, series.model_dump())
