from __future__ import annotations

import logging

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.ops.cost import StorageReport, classify, collect_storage, log_report


@pytest.mark.parametrize(
    ("ratio", "level"),
    [
        (0.0, "ok"),
        (0.79, "ok"),
        (0.8, "warning"),
        (0.99, "warning"),
        (1.0, "critical"),
        (1.5, "critical"),
    ],
)
def test_classify(ratio: float, level: str) -> None:
    assert classify(ratio) == level


async def test_collect_storage_reports_size_and_tables(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        report = await collect_storage(conn, 10_000_000_000)
    assert report.used_bytes > 0
    assert report.level == "ok"
    assert 0 < len(report.largest_relations) <= 5


def test_log_report_levels(caplog: pytest.LogCaptureFixture) -> None:
    def report(level: str) -> StorageReport:
        return StorageReport(90, 100, 0.9, level, ())  # type: ignore[arg-type]

    with caplog.at_level(logging.INFO, logger="app.ops.cost"):
        log_report(report("warning"))
        log_report(report("critical"))
    assert [r.levelno for r in caplog.records] == [logging.WARNING, logging.ERROR]


async def test_collect_storage_enforces_research_archive_budget(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        report = await collect_storage(conn, 10_000_000_000, archive_limit_bytes=1)
    assert report.archive_used_bytes > 0
    assert report.archive_limit_bytes == 1
    assert report.archive_level == "critical"
    assert report.level == "critical"
