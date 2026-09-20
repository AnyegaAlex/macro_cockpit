from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

import httpx
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from app.main import create_app
from app.settings import Settings
from tests.seed import seed_observations, seed_series

REVISED = [
    (date(2024, 1, 1), date(2024, 2, 2), "157000"),
    (date(2024, 1, 1), date(2024, 3, 8), "157100"),
    (date(2024, 2, 1), date(2024, 3, 8), "157300"),
]


async def _client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


@pytest_asyncio.fixture
async def client(database_url: str, engine: AsyncEngine) -> AsyncIterator[httpx.AsyncClient]:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        await seed_observations(conn, "fred.PAYEMS", run_id, REVISED)
    app = create_app(
        Settings(database_url=database_url, environment="test", max_observation_rows=10)
    )
    async for c in _client(app):
        yield c


@pytest_asyncio.fixture
async def broken_client() -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(Settings(database_url="postgresql://x:y@127.0.0.1:1/none", environment="test"))
    async for c in _client(app):
        yield c


async def test_liveness_does_not_need_the_database(broken_client: httpx.AsyncClient) -> None:
    response = await broken_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readiness_ok(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


async def test_readiness_reports_unavailable(broken_client: httpx.AsyncClient) -> None:
    response = await broken_client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


async def test_security_headers_and_request_id(client: httpx.AsyncClient) -> None:
    response = await client.get("/health", headers={"X-Request-ID": "trace-1"})
    assert response.headers["x-request-id"] == "trace-1"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["strict-transport-security"].startswith("max-age=")
    assert "default-src 'none'" in response.headers["content-security-policy"]


async def test_list_series(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/series")
    assert response.status_code == 200
    body = response.json()
    assert [s["series_id"] for s in body] == ["fred.PAYEMS"]


async def test_observations_default_to_latest_vintage(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/series/fred.PAYEMS/observations")
    assert response.status_code == 200
    body = response.json()
    assert body["as_of"] == datetime.now(UTC).date().isoformat()
    assert body["count"] == 2
    assert body["series"]["source_code"] == "PAYEMS"
    by_date = {o["obs_date"]: o for o in body["observations"]}
    assert by_date["2024-01-01"]["vintage_date"] == "2024-03-08"
    assert by_date["2024-01-01"]["value"] == "157100"


async def test_observations_honour_as_of(client: httpx.AsyncClient) -> None:
    response = await client.get(
        "/v1/series/fred.PAYEMS/observations", params={"as_of": "2024-02-15"}
    )
    body = response.json()
    assert body["as_of"] == "2024-02-15"
    assert [(o["obs_date"], o["value"]) for o in body["observations"]] == [("2024-01-01", "157000")]


async def test_unknown_series_is_404(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/series/fred.NOPE/observations")
    assert response.status_code == 404


async def test_malformed_series_id_is_422(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/series/DROP TABLE/observations")
    assert response.status_code == 422


async def test_start_after_end_is_422(client: httpx.AsyncClient) -> None:
    response = await client.get(
        "/v1/series/fred.PAYEMS/observations", params={"start": "2024-03-01", "end": "2024-01-01"}
    )
    assert response.status_code == 422


async def test_result_larger_than_limit_is_422(database_url: str, engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        await seed_observations(conn, "fred.PAYEMS", run_id, REVISED)
    app = create_app(
        Settings(database_url=database_url, environment="test", max_observation_rows=1)
    )
    async for c in _client(app):
        response = await c.get(
            "/v1/series/fred.PAYEMS/observations", params={"as_of": "2024-12-31"}
        )
        assert response.status_code == 422
        assert "Narrow the range" in response.json()["detail"]
