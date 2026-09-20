"""The vintage query: the value known on a date is the latest vintage on or before it."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.queries.observations import observations_as_of
from tests.seed import seed_observations, seed_series

JAN = date(2024, 1, 1)
FEB = date(2024, 2, 1)

REVISED_JAN = [
    (JAN, date(2024, 2, 2), "157000"),
    (JAN, date(2024, 3, 8), "157100"),
    (JAN, date(2024, 4, 5), "157050"),
]


async def _read(engine: AsyncEngine, as_of: date, **kwargs: object) -> list[tuple[date, Decimal]]:
    async with engine.connect() as conn:
        rows = await observations_as_of(
            conn,
            series_id="fred.PAYEMS",
            as_of=as_of,
            start=kwargs.get("start"),  # type: ignore[arg-type]
            end=kwargs.get("end"),  # type: ignore[arg-type]
            row_limit=int(kwargs.get("row_limit", 1000)),  # type: ignore[call-overload]
        )
    return [(r.obs_date, r.value) for r in rows]


async def test_returns_the_vintage_known_on_as_of(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        await seed_observations(conn, "fred.PAYEMS", run_id, REVISED_JAN)

    assert await _read(engine, date(2024, 2, 2)) == [(JAN, Decimal("157000"))]
    assert await _read(engine, date(2024, 3, 7)) == [(JAN, Decimal("157000"))]
    assert await _read(engine, date(2024, 3, 8)) == [(JAN, Decimal("157100"))]
    assert await _read(engine, date(2024, 4, 4)) == [(JAN, Decimal("157100"))]
    assert await _read(engine, date(2024, 4, 5)) == [(JAN, Decimal("157050"))]
    assert await _read(engine, date(2030, 1, 1)) == [(JAN, Decimal("157050"))]


async def test_returns_nothing_before_the_first_vintage(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        await seed_observations(conn, "fred.PAYEMS", run_id, REVISED_JAN)

    assert await _read(engine, date(2024, 2, 1)) == []


async def test_observations_not_yet_published_are_excluded(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        await seed_observations(
            conn, "fred.PAYEMS", run_id, [*REVISED_JAN, (FEB, date(2024, 3, 8), "157300")]
        )

    assert await _read(engine, date(2024, 3, 1)) == [(JAN, Decimal("157000"))]
    assert await _read(engine, date(2024, 3, 10)) == [
        (JAN, Decimal("157100")),
        (FEB, Decimal("157300")),
    ]


async def test_start_end_and_row_limit(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        await seed_observations(
            conn,
            "fred.PAYEMS",
            run_id,
            [
                (date(2024, 1, 1), date(2024, 2, 2), "1"),
                (date(2024, 2, 1), date(2024, 3, 8), "2"),
                (date(2024, 3, 1), date(2024, 4, 5), "3"),
            ],
        )
    as_of = date(2024, 12, 31)
    assert [d for d, _ in await _read(engine, as_of, start=date(2024, 2, 1))] == [
        date(2024, 2, 1),
        date(2024, 3, 1),
    ]
    assert [d for d, _ in await _read(engine, as_of, end=date(2024, 2, 1))] == [
        date(2024, 1, 1),
        date(2024, 2, 1),
    ]
    assert len(await _read(engine, as_of, row_limit=2)) == 2


async def test_other_series_are_not_returned(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        run_id = await seed_series(conn)
        await seed_series(conn, "fred.CPILFESL", "CPILFESL")
        await seed_observations(conn, "fred.PAYEMS", run_id, REVISED_JAN)
        await seed_observations(conn, "fred.CPILFESL", run_id, [(JAN, date(2024, 2, 13), "320")])

    assert await _read(engine, date(2024, 12, 31)) == [(JAN, Decimal("157050"))]


def test_every_observation_read_filters_on_vintage() -> None:
    queries_dir = Path(__file__).resolve().parents[1] / "app" / "db" / "queries"
    for path in queries_dir.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        if "FROM observation" in source:
            assert "vintage_date <= :as_of" in source, (
                f"{path.name} reads observation without as_of"
            )
