"""Storage headroom check for the Neon free tier.

Compute hours are not read here. Neon reports them in its console; see the runbook.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

logger = logging.getLogger(__name__)

WARN_RATIO = 0.8
CRITICAL_RATIO = 1.0

Level = Literal["ok", "warning", "critical"]


@dataclass(frozen=True, slots=True)
class StorageReport:
    """Database size against the configured limit."""

    used_bytes: int
    limit_bytes: int
    ratio: float
    level: Level
    largest_relations: tuple[tuple[str, int], ...]
    archive_used_bytes: int = 0
    archive_limit_bytes: int = 128 * 1024 * 1024
    archive_ratio: float = 0.0
    archive_level: Level = "ok"


def classify(ratio: float) -> Level:
    """Map a used/limit ratio to a level."""
    if ratio >= CRITICAL_RATIO:
        return "critical"
    if ratio >= WARN_RATIO:
        return "warning"
    return "ok"


async def collect_storage(
    conn: AsyncConnection,
    limit_bytes: int,
    archive_limit_bytes: int = 128 * 1024 * 1024,
) -> StorageReport:
    """Read database size, archive-table size, and the five largest tables."""
    if limit_bytes <= 0 or archive_limit_bytes <= 0:
        raise ValueError("Storage limits must be positive byte counts")
    used = int(
        (await conn.execute(text("SELECT pg_database_size(current_database())"))).scalar_one()
    )
    archive_used = int(
        (
            await conn.execute(
                text(
                    "SELECT COALESCE(pg_total_relation_size("
                    "to_regclass('public.research_snapshot')), 0)"
                )
            )
        ).scalar_one()
    )
    rows = (
        await conn.execute(
            text(
                """
                SELECT c.relname, pg_total_relation_size(c.oid)
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'r'
                ORDER BY 2 DESC
                LIMIT 5
                """
            )
        )
    ).all()
    ratio = used / limit_bytes
    archive_ratio = archive_used / archive_limit_bytes
    database_level = classify(ratio)
    archive_level = classify(archive_ratio)
    level: Level = (
        "critical"
        if "critical" in (database_level, archive_level)
        else "warning"
        if "warning" in (database_level, archive_level)
        else "ok"
    )
    return StorageReport(
        used_bytes=used,
        limit_bytes=limit_bytes,
        ratio=ratio,
        level=level,
        largest_relations=tuple((str(name), int(size)) for name, size in rows),
        archive_used_bytes=archive_used,
        archive_limit_bytes=archive_limit_bytes,
        archive_ratio=archive_ratio,
        archive_level=archive_level,
    )


def log_report(report: StorageReport) -> None:
    """Emit the report. Warning and critical levels log at WARNING and ERROR."""
    extra = {
        "used_bytes": report.used_bytes,
        "limit_bytes": report.limit_bytes,
        "ratio": round(report.ratio, 4),
        "storage_level": report.level,
        "largest_relations": report.largest_relations,
        "archive_used_bytes": report.archive_used_bytes,
        "archive_limit_bytes": report.archive_limit_bytes,
        "archive_ratio": round(report.archive_ratio, 4),
        "archive_storage_level": report.archive_level,
    }
    if report.level == "critical":
        logger.error("database or research archive storage at or above limit", extra=extra)
    elif report.level == "warning":
        logger.warning(
            "database or research archive storage above 80 percent of limit", extra=extra
        )
    else:
        logger.info("storage ok", extra=extra)
