from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from mc_runtime.db import create_engine
from mc_runtime.testing import require_test_database_url, reset_and_migrate
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

MIGRATIONS_INI = Path(__file__).resolve().parents[3] / "infra" / "migrations" / "alembic.ini"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "fred"


def load_fixture(name: str) -> dict[str, Any]:
    """Read a FRED response fixture."""
    with (FIXTURES / name).open(encoding="utf-8") as handle:
        body: dict[str, Any] = json.load(handle)
    return body


@pytest.fixture(scope="session")
def database_url() -> str:
    """Test database URL with the schema reset to head. Destroys existing data."""
    url = require_test_database_url()
    reset_and_migrate(url, MIGRATIONS_INI)
    return url


@pytest_asyncio.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    """Engine on an empty database (tables truncated before each test)."""
    eng = create_engine(database_url, use_null_pool=True)
    async with eng.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE research_snapshot, observation, ingestion_run, series, source "
                "RESTART IDENTITY CASCADE"
            )
        )
    try:
        yield eng
    finally:
        await eng.dispose()


Handler = Callable[[httpx.Request], httpx.Response]


@pytest_asyncio.fixture
async def make_client() -> AsyncIterator[Callable[[Handler], httpx.AsyncClient]]:
    """Factory for httpx clients backed by a mock handler. Clients are closed on teardown."""
    clients: list[httpx.AsyncClient] = []

    def factory(handler: Handler) -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        clients.append(client)
        return client

    yield factory
    for client in clients:
        await client.aclose()
