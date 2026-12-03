from __future__ import annotations

from pathlib import Path

import pytest
from macro_engine.legacy_dashboard import COMPOSITES
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.ingest.registry import Registry, load_registry, sync_registry
from app.publish.static_site import _legacy_id

MANIFEST = Path(__file__).resolve().parents[3] / "packages" / "series-registry" / "series.json"


def test_shipped_manifest_is_valid() -> None:
    registry = load_registry(MANIFEST)
    codes = {s.source_code for s in registry.series_for_source("fred")}
    assert {"DGS2", "DGS10", "T10YIE", "PAYEMS", "CPILFESL"}.issubset(codes)
    assert len(codes) >= 80
    source_ids = {source.source_id for source in registry.sources}
    assert source_ids == {"fred", "yahoo", "bis", "imf", "cftc", "oecd"}
    assert all(s.vintage_method == "provider" for s in registry.series_for_source("fred"))
    assert all(s.vintage_method == "first_observed" for s in registry.series_for_source("yahoo"))


def test_usd_composite_references_the_registered_yahoo_dollar_index() -> None:
    registry = load_registry(MANIFEST)
    dxy = next(item for item in registry.series if item.series_id == "yahoo.YF_DX-Y_NYB")
    legacy_id = _legacy_id(dxy.source_id, "yahoo", dxy.series_id)
    usd = next(item for item in COMPOSITES if item.name == "USD")

    assert legacy_id == "YF_DX-Y_NYB"
    assert any(component.series_id == legacy_id for component in usd.components)


def _base() -> dict[str, object]:
    return {
        "version": 1,
        "sources": [
            {"source_id": "fred", "name": "F", "api_endpoint": "https://x", "rate_limit_per_min": 1}
        ],
        "series": [],
    }


def _series(series_id: str, code: str, source_id: str = "fred") -> dict[str, object]:
    return {
        "series_id": series_id,
        "source_id": source_id,
        "source_code": code,
        "name": "n",
        "unit": "u",
        "frequency": "D",
        "seasonal_adj": "NSA",
        "geography": "US",
        "category": "c",
    }


def test_rejects_duplicate_series_id() -> None:
    body = {**_base(), "series": [_series("fred.A", "A"), _series("fred.A", "B")]}
    with pytest.raises(ValidationError, match="duplicate series_id"):
        Registry.model_validate(body)


def test_rejects_duplicate_source_code() -> None:
    body = {**_base(), "series": [_series("fred.A", "A"), _series("fred.B", "A")]}
    with pytest.raises(ValidationError, match="duplicate"):
        Registry.model_validate(body)


def test_rejects_unknown_source() -> None:
    body = {**_base(), "series": [_series("bis.A", "A", source_id="bis")]}
    with pytest.raises(ValidationError, match="unknown source"):
        Registry.model_validate(body)


def test_rejects_malformed_series_id() -> None:
    body = {**_base(), "series": [_series("DGS10", "DGS10")]}
    with pytest.raises(ValidationError):
        Registry.model_validate(body)


async def test_sync_registry_is_idempotent_and_updates_metadata(engine: AsyncEngine) -> None:
    registry = load_registry(MANIFEST)
    for _ in range(2):
        async with engine.begin() as conn:
            await sync_registry(conn, registry)
    async with engine.connect() as conn:
        count = (await conn.execute(text("SELECT count(*) FROM series"))).scalar_one()
        source_count = (await conn.execute(text("SELECT count(*) FROM source"))).scalar_one()
    assert (count, source_count) == (150, 6)
