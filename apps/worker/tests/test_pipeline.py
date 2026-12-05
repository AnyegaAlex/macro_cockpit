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

from app.core.errors import VintageConflictError
from app.ingest.pipeline import run_source_sync, select_series
from app.ingest.registry import Registry, sync_registry
from app.ingest.upsert import insert_observations
from app.sources.base import Observation
from app.sources.fred import FredSource
from tests.conftest import load_fixture

Factory = Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient]
TODAY = date(2026, 9, 20)
VINTAGE_DATES = ["2024-02-02", "2024-03-08", "2024-04-05"]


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
            _series("UNRATE", "percent", "M"),
        ],
    }
)

DFF_REGISTRY = Registry.model_validate(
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
        "series": [_series("DFF", "percent", "D")],
    }
)


FIXTURE_BY_CODE = {"PAYEMS": "payems_vintages.json", "UNRATE": "payems_vintages.json"}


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
        realtime_start = request.url.params.get("realtime_start")
        if realtime_start is not None:
            vintage_dates = [value for value in vintage_dates if value >= realtime_start]
        offset = int(request.url.params.get("offset", "0"))
        limit = int(request.url.params.get("limit", "10000"))
        return httpx.Response(
            200,
            json={
                "count": len(vintage_dates),
                "offset": offset,
                "limit": limit,
                "vintage_dates": vintage_dates[offset : offset + limit],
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


def _source(
    make_client: Factory,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    vintage_batch_size: int = 20,
    page_limit: int = 100_000,
    max_attempts: int = 4,
) -> FredSource:
    return FredSource(
        api_key="k",
        client=make_client(handler),
        retry_wait_seconds=0.0,
        min_request_interval_seconds=0.0,
        vintage_batch_size=vintage_batch_size,
        page_limit=page_limit,
        max_attempts=max_attempts,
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
    assert by_id["fred.UNRATE"].rows_inserted == 6
    assert by_id["fred.UNRATE"].rows_skipped_missing == 0
    assert await _scalar(engine, "SELECT count(*) FROM observation") == 12
    assert await _scalar(engine, "SELECT count(*) FROM ingestion_batch") == 2
    assert (
        await _scalar(engine, "SELECT count(*) FROM ingestion_batch WHERE status = 'succeeded'")
        == 2
    )


@pytest.mark.parametrize("run_status", ["running", "failed"])
async def test_incomplete_run_resumes_only_incomplete_series(
    engine: AsyncEngine, make_client: Factory, run_status: str
) -> None:
    detail = {
        "requested_series": ["fred.PAYEMS", "fred.UNRATE"],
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
        ],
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
    assert requested_codes == ["UNRATE"]
    assert [result.series_id for result in summary.results] == ["fred.PAYEMS", "fred.UNRATE"]
    assert await _scalar(engine, "SELECT count(*) FROM ingestion_run") == 1


async def test_explicit_subset_does_not_resume_legacy_provider_run(
    engine: AsyncEngine, make_client: Factory
) -> None:
    """A count-matching legacy run has unknown scope and must not capture a subset run."""
    async with engine.begin() as conn:
        await sync_registry(conn, REGISTRY)
        legacy_run_id = (
            await conn.execute(
                text(
                    "INSERT INTO ingestion_run "
                    "(source_id, series_requested, detail, status, finished_at) "
                    "VALUES ('fred', 2, CAST(:detail AS jsonb), 'failed', now()) "
                    "RETURNING run_id"
                ),
                {
                    "detail": json.dumps(
                        {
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
                    )
                },
            )
        ).scalar_one()

    summary = await run_source_sync(
        engine, _source(make_client, _handler), REGISTRY, requested=["PAYEMS"], today=TODAY
    )

    assert summary.status == "succeeded"
    assert summary.run_id != legacy_run_id
    assert [result.series_id for result in summary.results] == ["fred.PAYEMS"]
    async with engine.connect() as conn:
        legacy_detail = (
            await conn.execute(
                text("SELECT detail FROM ingestion_run WHERE run_id = :run_id"),
                {"run_id": legacy_run_id},
            )
        ).scalar_one()
        new_run = (
            await conn.execute(
                text("SELECT series_requested, detail FROM ingestion_run WHERE run_id = :run_id"),
                {"run_id": summary.run_id},
            )
        ).one()

    assert "requested_series" not in legacy_detail
    assert new_run.series_requested == 1
    assert new_run.detail["requested_series"] == ["fred.PAYEMS"]
    assert [item["series_id"] for item in new_run.detail["series"]] == ["fred.PAYEMS"]


async def test_explicit_subset_does_not_resume_a_different_recorded_scope(
    engine: AsyncEngine, make_client: Factory
) -> None:
    """A previously recorded wider scope is isolated from a later subset request."""
    async with engine.begin() as conn:
        await sync_registry(conn, REGISTRY)
        wider_run_id = (
            await conn.execute(
                text(
                    "INSERT INTO ingestion_run "
                    "(source_id, series_requested, detail, status, finished_at) "
                    "VALUES ('fred', 2, CAST(:detail AS jsonb), 'failed', now()) "
                    "RETURNING run_id"
                ),
                {
                    "detail": json.dumps(
                        {
                            "requested_series": ["fred.PAYEMS", "fred.UNRATE"],
                            "series": [],
                        }
                    )
                },
            )
        ).scalar_one()

    summary = await run_source_sync(
        engine, _source(make_client, _handler), REGISTRY, requested=["PAYEMS"], today=TODAY
    )

    assert summary.status == "succeeded"
    assert summary.run_id != wider_run_id
    assert [result.series_id for result in summary.results] == ["fred.PAYEMS"]
    assert await _scalar(engine, "SELECT count(*) FROM ingestion_run") == 2


async def test_explicit_scope_resumes_only_an_exact_scope_match(
    engine: AsyncEngine, make_client: Factory
) -> None:
    """An interrupted two-series run is resumed only by the same two-series request."""
    detail = {
        "requested_series": ["fred.PAYEMS", "fred.UNRATE"],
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
        ],
    }
    async with engine.begin() as conn:
        await sync_registry(conn, REGISTRY)
        run_id = (
            await conn.execute(
                text(
                    "INSERT INTO ingestion_run "
                    "(source_id, series_requested, detail, status) "
                    "VALUES ('fred', 2, CAST(:detail AS jsonb), 'failed') RETURNING run_id"
                ),
                {"detail": json.dumps(detail)},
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
        requested=["PAYEMS", "UNRATE"],
        today=TODAY,
        max_concurrency=2,
    )

    assert summary.run_id == run_id
    assert summary.status == "succeeded"
    assert requested_codes == ["UNRATE"]
    async with engine.connect() as conn:
        run_count = await conn.scalar(text("SELECT count(*) FROM ingestion_run"))
        saved_scope = await conn.scalar(
            text("SELECT detail->'requested_series' FROM ingestion_run WHERE run_id = :run_id"),
            {"run_id": run_id},
        )
    assert run_count == 1
    assert saved_scope == ["fred.PAYEMS", "fred.UNRATE"]


async def test_second_run_is_idempotent(engine: AsyncEngine, make_client: Factory) -> None:
    source = _source(make_client, _handler)
    await run_source_sync(engine, source, REGISTRY, requested=None, today=TODAY)
    second = await run_source_sync(engine, source, REGISTRY, requested=None, today=TODAY)

    assert second.status == "succeeded"
    assert sum(r.rows_inserted for r in second.results) == 0
    assert await _scalar(engine, "SELECT count(*) FROM observation") == 12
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
        "fred.UNRATE": "succeeded",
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
    summary = await run_source_sync(
        engine, _source(make_client, _handler), REGISTRY, requested=["PAYEMS"], today=TODAY
    )

    with pytest.raises(VintageConflictError):
        async with engine.begin() as conn:
            await insert_observations(
                conn,
                series_id="fred.PAYEMS",
                run_id=summary.run_id,
                rows=[
                    Observation(
                        series_id="fred.PAYEMS",
                        obs_date=date(2024, 1, 1),
                        vintage_date=date(2024, 2, 2),
                        value=Decimal("999999"),
                    )
                ],
            )

    stored = await _scalar(
        engine,
        "SELECT value FROM observation WHERE series_id = 'fred.PAYEMS' "
        "AND obs_date = '2024-01-01' AND vintage_date = '2024-02-02'",
    )
    assert stored == Decimal("157000")


async def test_valid_empty_vintage_commits_and_advances_cursor_on_resume(
    engine: AsyncEngine, make_client: Factory
) -> None:
    observation_vintages: list[str] = []
    fail_second_vintage = {"enabled": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            dates = VINTAGE_DATES[:2]
            realtime_start = request.url.params.get("realtime_start")
            if realtime_start is not None:
                dates = [value for value in dates if value >= realtime_start]
            offset = int(request.url.params.get("offset", "0"))
            return httpx.Response(
                200,
                json={
                    "count": len(dates),
                    "offset": offset,
                    "limit": 10_000,
                    "vintage_dates": dates[offset:],
                },
            )

        vintage = request.url.params["vintage_dates"]
        observation_vintages.append(vintage)
        if vintage == VINTAGE_DATES[0]:
            return httpx.Response(
                200,
                json={
                    "count": 0,
                    "offset": 0,
                    "limit": 1000,
                    "observations": [],
                },
            )
        if fail_second_vintage["enabled"]:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "count": 1,
                "offset": 0,
                "limit": 1000,
                "observations": [{"date": "2024-01-01", "PAYEMS_20240308": "157000"}],
            },
        )

    source = _source(make_client, handler, vintage_batch_size=1)
    first = await run_source_sync(engine, source, REGISTRY, requested=["PAYEMS"], today=TODAY)

    assert first.status == "failed"
    assert first.results[0].status == "failed"
    assert observation_vintages.count(VINTAGE_DATES[0]) == 1
    assert observation_vintages.count(VINTAGE_DATES[1]) == 4

    async with engine.connect() as conn:
        first_batches = (
            await conn.execute(
                text(
                    "SELECT batch_key, status, rows_fetched, rows_inserted "
                    "FROM ingestion_batch WHERE run_id = :run_id "
                    "AND series_id = 'fred.PAYEMS' ORDER BY batch_id"
                ),
                {"run_id": first.run_id},
            )
        ).all()
        first_state = (
            await conn.execute(
                text(
                    "SELECT last_vintage_date, provider_cursor FROM series_sync_state "
                    "WHERE series_id = 'fred.PAYEMS'"
                )
            )
        ).one()

    assert [
        (row.batch_key, row.status, row.rows_fetched, row.rows_inserted) for row in first_batches
    ] == [
        (f"fred-vintages:{VINTAGE_DATES[0]}:{VINTAGE_DATES[0]}", "succeeded", 0, 0),
        (f"fred-vintages:{VINTAGE_DATES[1]}:{VINTAGE_DATES[1]}", "failed", 0, 0),
    ]
    assert first_state.last_vintage_date == date.fromisoformat(VINTAGE_DATES[0])
    assert first_state.provider_cursor == {"last_vintage_date": VINTAGE_DATES[0]}

    fail_second_vintage["enabled"] = False
    resumed = await run_source_sync(engine, source, REGISTRY, requested=["PAYEMS"], today=TODAY)
    assert resumed.run_id == first.run_id
    assert resumed.status == "succeeded"
    assert resumed.results[0].rows_fetched == 1
    assert resumed.results[0].rows_inserted == 1
    assert observation_vintages.count(VINTAGE_DATES[0]) == 1
    assert observation_vintages.count(VINTAGE_DATES[1]) == 5

    async with engine.connect() as conn:
        state = (
            await conn.execute(
                text(
                    "SELECT last_vintage_date, provider_cursor FROM series_sync_state "
                    "WHERE series_id = 'fred.PAYEMS'"
                )
            )
        ).one()
    assert state.last_vintage_date == date.fromisoformat(VINTAGE_DATES[1])
    assert state.provider_cursor == {"last_vintage_date": VINTAGE_DATES[1]}

    second_run = await run_source_sync(engine, source, REGISTRY, requested=["PAYEMS"], today=TODAY)
    assert second_run.status == "succeeded"
    assert observation_vintages.count(VINTAGE_DATES[0]) == 1
    assert observation_vintages.count(VINTAGE_DATES[1]) == 5


@pytest.mark.parametrize("failed_partition_start", ["1980-01-01", "2005-01-01"])
async def test_dff_initial_vintage_partition_failure_is_atomic_and_retryable(
    engine: AsyncEngine, make_client: Factory, failed_partition_start: str
) -> None:
    fail_partition = {"enabled": True}
    observation_requests: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            realtime_start = request.url.params.get("realtime_start")
            dates = ["2005-06-28"]
            if realtime_start is not None:
                dates = [value for value in dates if value >= realtime_start]
            return httpx.Response(
                200,
                json={"count": len(dates), "offset": 0, "limit": 10_000, "vintage_dates": dates},
            )

        start = request.url.params["observation_start"]
        end = request.url.params["observation_end"]
        observation_requests.append((start, end))
        if start == failed_partition_start and fail_partition["enabled"]:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "count": 1,
                "offset": int(request.url.params["offset"]),
                "limit": int(request.url.params["limit"]),
                "observations": [{"date": start, "DFF_20050628": "1.25"}],
            },
        )

    source = _source(make_client, handler, vintage_batch_size=1, max_attempts=1)
    first = await run_source_sync(engine, source, DFF_REGISTRY, requested=["DFF"], today=TODAY)

    assert first.status == "failed"
    assert first.results[0].status == "failed"
    assert (
        await _scalar(engine, "SELECT count(*) FROM observation WHERE series_id = 'fred.DFF'") == 0
    )
    async with engine.connect() as conn:
        batch = (
            await conn.execute(
                text(
                    "SELECT batch_key, status, rows_fetched, rows_inserted "
                    "FROM ingestion_batch WHERE run_id = :run_id AND series_id = 'fred.DFF'"
                ),
                {"run_id": first.run_id},
            )
        ).one()
        state = (
            await conn.execute(
                text(
                    "SELECT last_vintage_date, provider_cursor FROM series_sync_state "
                    "WHERE series_id = 'fred.DFF'"
                )
            )
        ).one()
    assert (batch.batch_key, batch.status, batch.rows_fetched, batch.rows_inserted) == (
        "fred-vintages:2005-06-28:2005-06-28",
        "failed",
        0,
        0,
    )
    assert state.last_vintage_date is None
    assert state.provider_cursor == {}

    fail_partition["enabled"] = False
    resumed = await run_source_sync(engine, source, DFF_REGISTRY, requested=["DFF"], today=TODAY)
    assert resumed.run_id == first.run_id
    assert resumed.status == "succeeded"
    assert resumed.results[0].rows_fetched == 52
    assert resumed.results[0].rows_inserted == 52
    assert (
        await _scalar(engine, "SELECT count(*) FROM observation WHERE series_id = 'fred.DFF'") == 52
    )
    assert observation_requests.count(("1954-07-01", "1954-12-31")) == 2
    failed_partition_end = "2005-06-28" if failed_partition_start == "2005-01-01" else "1980-12-31"
    assert observation_requests.count((failed_partition_start, failed_partition_end)) == 2

    async with engine.connect() as conn:
        final_batch = (
            await conn.execute(
                text(
                    "SELECT batch_key, status, rows_fetched, rows_inserted "
                    "FROM ingestion_batch WHERE run_id = :run_id AND series_id = 'fred.DFF'"
                ),
                {"run_id": first.run_id},
            )
        ).one()
        final_state = (
            await conn.execute(
                text(
                    "SELECT last_vintage_date, provider_cursor FROM series_sync_state "
                    "WHERE series_id = 'fred.DFF'"
                )
            )
        ).one()
    assert (
        final_batch.batch_key,
        final_batch.status,
        final_batch.rows_fetched,
        final_batch.rows_inserted,
    ) == ("fred-vintages:2005-06-28:2005-06-28", "succeeded", 52, 52)
    assert final_state.last_vintage_date == date(2005, 6, 28)
    assert final_state.provider_cursor == {"last_vintage_date": "2005-06-28"}


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_production_placeholder_empty_batch_checkpoints_and_resumes(
    engine: AsyncEngine, make_client: Factory, series_code: str
) -> None:
    """A real FRED placeholder response is committed once, then resume starts after it."""
    registry = Registry.model_validate(
        {
            **REGISTRY.model_dump(mode="json"),
            "series": [_series(series_code, "percent", "D")],
        }
    )
    vintage_dates = ["2006-02-03", "2006-02-06"]
    requested: list[str] = []
    fail_second = {"enabled": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            realtime_start = request.url.params.get("realtime_start")
            dates = [
                value
                for value in vintage_dates
                if realtime_start is None or value >= realtime_start
            ]
            offset = int(request.url.params.get("offset", "0"))
            return httpx.Response(
                200,
                json={
                    "count": len(dates),
                    "offset": offset,
                    "limit": 10_000,
                    "vintage_dates": dates[offset:],
                },
            )

        vintage = request.url.params["vintage_dates"]
        requested.append(vintage)
        if vintage == vintage_dates[0]:
            return httpx.Response(
                200,
                json={
                    "count": 1,
                    "offset": 0,
                    "limit": 1000,
                    "observations": [{"date": "1982-12-31", f"{series_code}_20060203": "."}],
                },
            )
        if fail_second["enabled"]:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "count": 1,
                "offset": 0,
                "limit": 1000,
                "observations": [{"date": "2024-01-01", f"{series_code}_20060206": "4.5"}],
            },
        )

    source = _source(make_client, handler, vintage_batch_size=1)
    first = await run_source_sync(engine, source, registry, requested=[series_code], today=TODAY)

    assert first.status == "failed"
    assert first.results[0].status == "failed"
    assert requested.count(vintage_dates[0]) == 1
    assert requested.count(vintage_dates[1]) == 4

    async with engine.connect() as conn:
        batches = (
            await conn.execute(
                text(
                    "SELECT batch_key, status, rows_fetched, rows_inserted "
                    "FROM ingestion_batch WHERE run_id = :run_id "
                    "AND series_id = :series_id ORDER BY batch_id"
                ),
                {"run_id": first.run_id, "series_id": f"fred.{series_code}"},
            )
        ).all()
        state = (
            await conn.execute(
                text(
                    "SELECT last_vintage_date, provider_cursor FROM series_sync_state "
                    "WHERE series_id = :series_id"
                ),
                {"series_id": f"fred.{series_code}"},
            )
        ).one()

    assert [
        (row.batch_key, row.status, row.rows_fetched, row.rows_inserted) for row in batches
    ] == [
        (f"fred-vintages:{vintage_dates[0]}:{vintage_dates[0]}", "succeeded", 0, 0),
        (f"fred-vintages:{vintage_dates[1]}:{vintage_dates[1]}", "failed", 0, 0),
    ]
    assert state.last_vintage_date == date.fromisoformat(vintage_dates[0])
    assert state.provider_cursor == {"last_vintage_date": vintage_dates[0]}
    assert (
        await _scalar(
            engine,
            f"SELECT count(*) FROM observation WHERE series_id = 'fred.{series_code}'",
        )
        == 0
    )

    fail_second["enabled"] = False
    resumed = await run_source_sync(engine, source, registry, requested=[series_code], today=TODAY)

    assert resumed.run_id == first.run_id
    assert resumed.status == "succeeded"
    assert requested.count(vintage_dates[0]) == 1
    assert requested.count(vintage_dates[1]) == 5
    assert resumed.results[0].rows_inserted == 1

    async with engine.connect() as conn:
        final_state = (
            await conn.execute(
                text(
                    "SELECT last_vintage_date, provider_cursor FROM series_sync_state "
                    "WHERE series_id = :series_id"
                ),
                {"series_id": f"fred.{series_code}"},
            )
        ).one()
    assert final_state.last_vintage_date == date.fromisoformat(vintage_dates[1])
    assert final_state.provider_cursor == {"last_vintage_date": vintage_dates[1]}
    assert (
        await _scalar(
            engine,
            f"SELECT count(*) FROM observation WHERE series_id = 'fred.{series_code}'",
        )
        == 1
    )

    subsequent = await run_source_sync(
        engine, source, registry, requested=[series_code], today=TODAY
    )
    assert subsequent.status == "succeeded"
    assert requested.count(vintage_dates[0]) == 1
    assert requested.count(vintage_dates[1]) == 5


@pytest.mark.parametrize("series_code", ["DGS5", "DGS10"])
async def test_multi_vintage_batch_failure_does_not_commit_partial_pages_or_advance_cursor(
    engine: AsyncEngine, make_client: Factory, series_code: str
) -> None:
    registry = Registry.model_validate(
        {
            **REGISTRY.model_dump(mode="json"),
            "series": [_series(series_code, "percent", "D")],
        }
    )
    vintage_dates = ["2006-02-03", "2006-02-06"]
    observation_requests: list[tuple[str, int]] = []
    fail_second_page = {"enabled": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/vintagedates"):
            realtime_start = request.url.params.get("realtime_start")
            dates = [
                value
                for value in vintage_dates
                if realtime_start is None or value >= realtime_start
            ]
            offset = int(request.url.params.get("offset", "0"))
            return httpx.Response(
                200,
                json={
                    "count": len(dates),
                    "offset": offset,
                    "limit": 10_000,
                    "vintage_dates": dates[offset:],
                },
            )

        requested = request.url.params["vintage_dates"]
        offset = int(request.url.params["offset"])
        observation_requests.append((requested, offset))
        if offset == 0:
            return httpx.Response(
                200,
                json={
                    "count": 2,
                    "offset": 0,
                    "limit": 1,
                    "observations": [{"date": "1982-12-31", f"{series_code}_20060203": "."}],
                },
            )
        if fail_second_page["enabled"]:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "count": 2,
                "offset": 1,
                "limit": 1,
                "observations": [{"date": "2024-01-01", f"{series_code}_20060206": "4.5"}],
            },
        )

    source = _source(
        make_client,
        handler,
        vintage_batch_size=2,
        page_limit=1,
        max_attempts=1,
    )
    first = await run_source_sync(engine, source, registry, requested=[series_code], today=TODAY)

    assert first.status == "failed"
    assert observation_requests == [(",".join(vintage_dates), 0), (",".join(vintage_dates), 1)]
    assert (
        await _scalar(
            engine, f"SELECT count(*) FROM observation WHERE series_id = 'fred.{series_code}'"
        )
        == 0
    )
    async with engine.connect() as conn:
        state = (
            await conn.execute(
                text(
                    "SELECT last_vintage_date FROM series_sync_state WHERE series_id = :series_id"
                ),
                {"series_id": f"fred.{series_code}"},
            )
        ).one()
    assert state.last_vintage_date is None

    fail_second_page["enabled"] = False
    resumed = await run_source_sync(engine, source, registry, requested=[series_code], today=TODAY)

    assert resumed.run_id == first.run_id
    assert resumed.status == "succeeded"
    assert observation_requests == [
        (",".join(vintage_dates), 0),
        (",".join(vintage_dates), 1),
        (",".join(vintage_dates), 0),
        (",".join(vintage_dates), 1),
    ]
    assert resumed.results[0].rows_inserted == 1
    assert (
        await _scalar(
            engine, f"SELECT count(*) FROM observation WHERE series_id = 'fred.{series_code}'"
        )
        == 1
    )
    async with engine.connect() as conn:
        state = (
            await conn.execute(
                text(
                    "SELECT last_vintage_date FROM series_sync_state WHERE series_id = :series_id"
                ),
                {"series_id": f"fred.{series_code}"},
            )
        ).one()
        batches = (
            await conn.execute(
                text(
                    "SELECT batch_key, status FROM ingestion_batch "
                    "WHERE run_id = :run_id AND series_id = :series_id"
                ),
                {"run_id": resumed.run_id, "series_id": f"fred.{series_code}"},
            )
        ).all()
    assert state.last_vintage_date == date.fromisoformat(vintage_dates[-1])
    assert [(row.batch_key, row.status) for row in batches] == [
        (f"fred-vintages:{vintage_dates[0]}:{vintage_dates[-1]}", "succeeded")
    ]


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
    assert [s.series_id for s in select_series(REGISTRY, "fred", ["UNRATE", "fred.PAYEMS"])] == [
        "fred.UNRATE",
        "fred.PAYEMS",
    ]
    assert len(select_series(REGISTRY, "fred", None)) == 2


def test_select_series_rejects_unknown_names() -> None:
    with pytest.raises(ValueError, match="Unknown"):
        select_series(REGISTRY, "fred", ["NOPE"])


async def test_second_sync_queries_no_historical_observation_batches(
    engine: AsyncEngine, make_client: Factory
) -> None:
    observation_requests: list[httpx.Request] = []

    def tracking_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/observations"):
            observation_requests.append(request)
        return _handler(request)

    source = _source(make_client, tracking_handler)
    await run_source_sync(engine, source, REGISTRY, requested=["PAYEMS"], today=TODAY)
    first_run_requests = len(observation_requests)
    second = await run_source_sync(engine, source, REGISTRY, requested=["PAYEMS"], today=TODAY)

    assert second.status == "succeeded"
    assert first_run_requests == 1
    assert len(observation_requests) == first_run_requests
    assert second.results[0].rows_fetched == 0
    assert second.results[0].rows_inserted == 0


async def test_failed_batch_resume_does_not_refetch_committed_vintages(
    engine: AsyncEngine, make_client: Factory
) -> None:
    observation_vintages: list[str] = []
    fail_second_vintage = {"enabled": True}

    def flaky_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/series/observations"):
            vintage = request.url.params["vintage_dates"]
            observation_vintages.append(vintage)
            if vintage == VINTAGE_DATES[1] and fail_second_vintage["enabled"]:
                return httpx.Response(503)
        return _handler(request)

    source = _source(make_client, flaky_handler, vintage_batch_size=1)
    first = await run_source_sync(engine, source, REGISTRY, requested=["PAYEMS"], today=TODAY)

    assert first.status == "failed"
    assert first.results[0].status == "failed"
    assert (
        await _scalar(
            engine,
            "SELECT count(*) FROM observation WHERE series_id = 'fred.PAYEMS'",
        )
        == 1
    )

    fail_second_vintage["enabled"] = False
    resumed = await run_source_sync(engine, source, REGISTRY, requested=["PAYEMS"], today=TODAY)

    assert resumed.run_id == first.run_id
    assert resumed.status == "succeeded"
    assert resumed.results[0].rows_fetched == 6
    assert resumed.results[0].rows_inserted == 6
    assert observation_vintages.count(VINTAGE_DATES[0]) == 1
    assert observation_vintages.count(VINTAGE_DATES[1]) == 5
    assert observation_vintages.count(VINTAGE_DATES[2]) == 1
    assert (
        await _scalar(
            engine,
            "SELECT count(*) FROM observation WHERE series_id = 'fred.PAYEMS'",
        )
        == 6
    )
    async with engine.connect() as conn:
        batches = (
            await conn.execute(
                text(
                    "SELECT status, attempt_count, rows_fetched, rows_inserted "
                    "FROM ingestion_batch WHERE series_id = 'fred.PAYEMS' ORDER BY batch_id"
                )
            )
        ).all()
        state = (
            await conn.execute(
                text(
                    "SELECT last_vintage_date, provider_cursor FROM series_sync_state "
                    "WHERE series_id = 'fred.PAYEMS'"
                )
            )
        ).one()
    assert [
        (row.status, row.attempt_count, row.rows_fetched, row.rows_inserted) for row in batches
    ] == [
        ("succeeded", 1, 1, 1),
        ("succeeded", 2, 2, 2),
        ("succeeded", 1, 3, 3),
    ]
    assert state.last_vintage_date == date.fromisoformat(VINTAGE_DATES[-1])
    assert state.provider_cursor == {"last_vintage_date": VINTAGE_DATES[-1]}
    assert (
        await _scalar(
            engine,
            f"SELECT rows_fetched FROM ingestion_run WHERE run_id = {first.run_id}",
        )
        == 6
    )
    assert (
        await _scalar(
            engine,
            f"SELECT rows_inserted FROM ingestion_run WHERE run_id = {first.run_id}",
        )
        == 6
    )
