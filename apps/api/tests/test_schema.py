"""Schema guarantees: immutability, partition routing, primary key."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.seed import seed_observations, seed_series


async def test_update_is_rejected(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        await seed_observations(
            conn, "fred.PAYEMS", run_id, [(date(2024, 1, 1), date(2024, 2, 2), "1")]
        )
    with pytest.raises(IntegrityError, match="immutable"):
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE observation SET value = 2"))


async def test_delete_is_rejected(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        await seed_observations(
            conn, "fred.PAYEMS", run_id, [(date(2024, 1, 1), date(2024, 2, 2), "1")]
        )
    with pytest.raises(IntegrityError, match="immutable"):
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM observation"))


async def test_duplicate_key_is_rejected(engine: AsyncEngine) -> None:
    row = (date(2024, 1, 1), date(2024, 2, 2), "1")
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        await seed_observations(conn, "fred.PAYEMS", run_id, [row])
    with pytest.raises(IntegrityError):
        async with engine.begin() as conn:
            await seed_observations(conn, "fred.PAYEMS", run_id, [row])


async def test_rows_route_to_year_partitions(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        await seed_observations(
            conn,
            "fred.PAYEMS",
            run_id,
            [
                (date(1999, 12, 1), date(2000, 1, 5), "1"),
                (date(2000, 1, 1), date(2000, 2, 4), "2"),
                (date(2025, 6, 1), date(2025, 7, 3), "3"),
            ],
        )
        result = await conn.execute(
            text(
                "SELECT obs_date, tableoid::regclass::text AS part "
                "FROM observation ORDER BY obs_date"
            )
        )
        parts = [row.part for row in result]
    assert parts == ["observation_hist", "observation_2000", "observation_2025"]


async def test_insert_outside_partition_range_fails(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
    with pytest.raises(DBAPIError, match="no partition"):
        async with engine.begin() as conn:
            await seed_observations(
                conn, "fred.PAYEMS", run_id, [(date(2100, 1, 1), date(2100, 2, 1), "1")]
            )


async def test_partition_function_adds_a_year(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        first = (await conn.execute(text("SELECT create_observation_partition(2040)"))).scalar_one()
        second = (
            await conn.execute(text("SELECT create_observation_partition(2040)"))
        ).scalar_one()
        assert first == second == "observation_2040"
        await seed_observations(
            conn, "fred.PAYEMS", run_id, [(date(2040, 3, 1), date(2040, 4, 1), "1")]
        )


async def test_brin_index_exists_on_a_partition(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        result = await conn.execute(
            text(
                """
                SELECT count(*) FROM pg_indexes
                WHERE tablename = 'observation_2024' AND indexdef ILIKE '%USING brin (obs_date)%'
                """
            )
        )
        assert result.scalar_one() == 1
