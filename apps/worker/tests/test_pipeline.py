from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.ingest.pipeline import run_source_sync, select_series
from app.ingest.registry import Registry, sync_registry
from app.sources.fred import FredSource
from tests.conftest import load_fixture

Factory = Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient]
TODAY = date(2026, 9, 20)


def _series(code: str, unit: str, frequency: str) -> dict[str, object]:
    return {
        "series_id": f"fred.{code}",
        "source_id": "fred",
        "source_code": code,
        "name": f"{code} test series",
        "unit": unit,
        "frequency": frequency,
        "seasonal_adj": "NSA",
        "geography": "US",
        "category": "test",
        "is_active": True,
    }


REGISTRY = Registry.model_validate(
    {
        "version": 1,
        "sources": [
            {
                "source_id": "fred",
                "name": "FRED",
                "api_endpoint": "https://api.stlouisfed.org/fred",
                "rate_limit_per_min": 120,
            }
        ],
        "series": [
            _series("PAYEMS", "thousands_of_persons", "M"),
            _series("DGS10", "percent", "D"),
        ],
    }
)

FIXTURE_BY_CODE = {"PAYEMS": "payems_vintages.json", "DGS10": "dgs10_with_missing.json"}


def _handler(request: httpx.Request) -> httpx.Response:
    code = request.url.params["series_id"]
    if code not in FIXTURE_BY_CODE:
        return httpx.Response(
            400, json={"error_message": "Bad Request. The series does not exist."}
        )

    fixture = load_fixture(FIXTURE_BY_CODE[code])
    return _handler_for_fixture(request, fixture)


def _handler_for_fixture(request: httpx.Request, fixture: dict[str, Any]) -> httpx.Response:
    if request.url.path.endswith("/series/vintagedates"):
        observations = fixture["observations"]
        vintage_dates = sorted({row["realtime_start"] for row in observations})
        return httpx.Response(
            200,
            json={
                "count": len(vintage_dates),
                "offset": int(request.url.params.get("offset", "0")),
                "limit": int(request.url.params.get("limit", "10000")),
                "vintage_dates": vintage_dates,
            },
        )

    code = request.url.params["series_id"]
    requested_dates = request.url.params["vintage_dates"].split(",")
    rows_by_date: dict[str, dict[str, str]] = {}
    for observation in fixture["observations"]:
        vintage_date = observation["realtime_start"]
        if vintage_date not in requested_dates:
            continue
        row = rows_by_date.setdefault(observation["date"], {"date": observation["date"]})
        row[f"{code}_{vintage_date.replace('-', '')}"] = observation["value"]

    rows = [rows_by_date[key] for key in sorted(rows_by_date)]
    offset = int(request.url.params.get("offset", "0"))
    limit = int(request.url.params.get("limit", "100000"))
    return httpx.Response(
        200,
        json={
            "count": len(rows),
            "offset": offset,
            "limit": limit,
            "observations": rows[offset : offset + limit],
        },
    )


def _source(make_client: Factory, handler: Callable[[httpx.Request], httpx.Response]) -> FredSource:
    return FredSource(
        api_key="k",
        client=make_client(handler),
        retry_wait_seconds=0.0,
        min_request_interval_seconds=0.0,
    )


async def _scalar(engine: AsyncEngine, sql: str) -> object:
    async with engine.connect() as conn:
        return (await conn.execute(text(sql))).scalar_one()


async def test_first_run_inserts_every_vintage(engine: AsyncEngine, make_client: Factory) -> None:
    summary = await run_source_sync(
        engine, _source(make_client, _handler), REGISTRY, requested=None, today=TODAY
    )

    assert summary.status == "succeeded"
    by_id = {r.series_id: r for r in summary.results}
    assert by_id["fred.PAYEMS"].rows_inserted == 6
    assert by_id["fred.DGS10"].rows_inserted == 2
    assert by_id["fred.DGS10"].rows_skipped_missing == 1
    assert await _scalar(engine, "SELECT count(*) FROM observation") == 8
    assert await _scalar(engine, "SELECT count(*) FROM ingestion_batch") == 2
    assert (
        await _scalar(engine, "SELECT count(*) FROM ingestion_batch WHERE status = 'succeeded'")
        == 2
    )
    async with engine.connect() as conn:
        batch_counters = (
            await conn.execute(
                text(
                    "SELECT series_id, rows_fetched, rows_inserted, rows_skipped_missing "
                    "FROM ingestion_batch ORDER BY series_id"
                )
            )
        ).all()
    assert [tuple(row) for row in batch_counters] == [
        ("fred.DGS10", 3, 2, 1),
        ("fred.PAYEMS", 6, 6, 0),
    ]


@pytest.mark.parametrize("run_status", ["running", "failed"])
async def test_incomplete_run_resumes_only_incomplete_series(
    engine: AsyncEngine, make_client: Factory, run_status: str
) -> None:
    detail = {
        "series": [
            {
                "series_id": "fred.PAYEMS",
                "status": "succeeded",
                "rows_fetched": 6,
                "rows_skipped_missing": 0,
                "rows_skipped_future": 0,
                "rows_inserted": 6,
                "error": None,
            }
        ]
    }
    async with engine.begin() as conn:
        await sync_registry(conn, REGISTRY)
        run_id = (
            await conn.execute(
                text(
                    "INSERT INTO ingestion_run "
                    "(source_id, series_requested, detail, status, finished_at) "
                    "VALUES ('fred', 2, CAST(:detail AS jsonb), :status, "
                    "CASE WHEN :status = 'failed' THEN now() ELSE NULL END) RETURNING run_id"
                ),
                {"detail": json.dumps(detail), "status": run_status},
            )
        ).scalar_one()

    requested_codes: list[str] = []

    def tracking_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            requested_codes.append(request.url.params["series_id"])
        return _handler(request)

    summary = await run_source_sync(
        engine,
        _source(make_client, tracking_handler),
        REGISTRY,
        requested=None,
        today=TODAY,
        max_concurrency=2,
    )

    assert summary.run_id == run_id
    assert summary.status == "succeeded"
    assert requested_codes == ["DGS10"]
    assert [result.series_id for result in summary.results] == ["fred.PAYEMS", "fred.DGS10"]
    assert await _scalar(engine, "SELECT count(*) FROM ingestion_run") == 1


async def test_second_run_is_idempotent(engine: AsyncEngine, make_client: Factory) -> None:
    source = _source(make_client, _handler)
    await run_source_sync(engine, source, REGISTRY, requested=None, today=TODAY)
    second = await run_source_sync(engine, source, REGISTRY, requested=None, today=TODAY)

    assert second.status == "succeeded"
    assert sum(r.rows_inserted for r in second.results) == 0
    assert await _scalar(engine, "SELECT count(*) FROM observation") == 8
    assert await _scalar(engine, "SELECT count(*) FROM ingestion_run") == 2


async def test_run_and_series_metadata_are_recorded(
    engine: AsyncEngine, make_client: Factory
) -> None:
    summary = await run_source_sync(
        engine, _source(make_client, _handler), REGISTRY, requested=["PAYEMS"], today=TODAY
    )
    async with engine.connect() as conn:
        run = (
            await conn.execute(
                text(
                    "SELECT status, series_requested, rows_fetched, rows_inserted, finished_at "
                    "FROM ingestion_run WHERE run_id = :id"
                ),
                {"id": summary.run_id},
            )
        ).one()
        bounds = (
            await conn.execute(
                text("SELECT first_obs, last_obs FROM series WHERE series_id = 'fred.PAYEMS'")
            )
        ).one()
        last_sync = (
            await conn.execute(text("SELECT last_sync_at FROM source WHERE source_id = 'fred'"))
        ).scalar_one()
        run_ids = (
            (await conn.execute(text("SELECT DISTINCT ingestion_run_id FROM observation")))
            .scalars()
            .all()
        )
    assert (run.status, run.series_requested, run.rows_fetched, run.rows_inserted) == (
        "succeeded",
        1,
        6,
        6,
    )
    assert run.finished_at is not None
    assert (bounds.first_obs, bounds.last_obs) == (date(2024, 1, 1), date(2024, 3, 1))
    assert last_sync is not None
    assert run_ids == [summary.run_id]


async def test_one_failing_series_does_not_stop_the_others(
    engine: AsyncEngine, make_client: Factory
) -> None:
    registry = Registry.model_validate(
        {
            **REGISTRY.model_dump(mode="json"),
            "series": [_series("NOPE", "percent", "D"), *[s.model_dump() for s in REGISTRY.series]],
        }
    )
    summary = await run_source_sync(
        engine, _source(make_client, _handler), registry, requested=None, today=TODAY
    )

    assert summary.status == "failed"
    statuses = {r.series_id: r.status for r in summary.results}
    assert statuses == {
        "fred.NOPE": "failed",
        "fred.PAYEMS": "succeeded",
        "fred.DGS10": "succeeded",
    }
    async with engine.connect() as conn:
        run = (await conn.execute(text("SELECT status, error FROM ingestion_run"))).one()
        last_sync = (
            await conn.execute(text("SELECT last_sync_at FROM source WHERE source_id = 'fred'"))
        ).scalar_one()
    assert run.status == "failed"
    assert "fred.NOPE" in run.error
    assert last_sync is None


async def test_changed_value_under_an_existing_vintage_fails_loudly(
    engine: AsyncEngine, make_client: Factory
) -> None:
    await run_source_sync(
        engine, _source(make_client, _handler), REGISTRY, requested=["PAYEMS"], today=TODAY
    )

    def changed(request: httpx.Request) -> httpx.Response:
        body = load_fixture("payems_vintages.json")
        body["observations"][0]["value"] = "999999"
        return _handler_for_fixture(request, body)

    summary = await run_source_sync(
        engine, _source(make_client, changed), REGISTRY, requested=["PAYEMS"], today=TODAY
    )

    assert summary.status == "failed"
    assert "VintageConflictError" in (summary.results[0].error or "")
    stored = await _scalar(
        engine,
        "SELECT value FROM observation WHERE series_id = 'fred.PAYEMS' "
        "AND obs_date = '2024-01-01' AND vintage_date = '2024-02-02'",
    )
    assert stored == Decimal("157000")


async def test_new_revision_is_added_as_a_new_vintage(
    engine: AsyncEngine, make_client: Factory
) -> None:
    await run_source_sync(
        engine, _source(make_client, _handler), REGISTRY, requested=["PAYEMS"], today=TODAY
    )

    def revised(request: httpx.Request) -> httpx.Response:
        body = load_fixture("payems_vintages.json")
        body["observations"].append(
            {
                "realtime_start": "2024-05-03",
                "realtime_end": "9999-12-31",
                "date": "2024-01-01",
                "value": "157060",
            }
        )
        return _handler_for_fixture(request, body)

    summary = await run_source_sync(
        engine, _source(make_client, revised), REGISTRY, requested=["PAYEMS"], today=TODAY
    )

    assert summary.results[0].rows_inserted == 1
    assert await _scalar(engine, "SELECT count(*) FROM observation") == 7


def test_select_series_accepts_ids_and_codes() -> None:
    assert [s.series_id for s in select_series(REGISTRY, "fred", ["DGS10", "fred.PAYEMS"])] == [
        "fred.DGS10",
        "fred.PAYEMS",
    ]
    assert len(select_series(REGISTRY, "fred", None)) == 2


def test_select_series_rejects_unknown_names() -> None:
    with pytest.raises(ValueError, match="Unknown"):
        select_series(REGISTRY, "fred", ["NOPE"])
