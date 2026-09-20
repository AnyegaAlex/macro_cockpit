from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from mc_runtime.db import create_engine
from mc_runtime.testing import require_test_database_url, reset_and_migrate
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

MIGRATIONS_INI = Path(__file__).resolve().parents[3] / "infra" / "migrations" / "alembic.ini"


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
            text("TRUNCATE observation, ingestion_run, series, source RESTART IDENTITY CASCADE")
        )
    try:
        yield eng
    finally:
        await eng.dispose()
