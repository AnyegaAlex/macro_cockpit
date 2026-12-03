"""fetch -> parse -> validate -> insert, one series at a time, with a recorded run."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Literal

import sentry_sdk
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.ingest.registry import Registry, SeriesDef, sync_registry
from app.ingest.upsert import insert_observations
from app.sources.base import Source

logger = logging.getLogger(__name__)

_MAX_ERROR_CHARS = 2000


@dataclass(slots=True)
class SeriesResult:
    """Outcome for one series."""

    series_id: str
    status: Literal["succeeded", "failed"]
    rows_fetched: int = 0
    rows_skipped_missing: int = 0
    rows_skipped_future: int = 0
    rows_inserted: int = 0
    error: str | None = None


@dataclass(slots=True)
class RunSummary:
    """Outcome for a whole run."""

    run_id: int
    status: Literal["succeeded", "failed"]
    results: list[SeriesResult] = field(default_factory=list)


def select_series(
    registry: Registry, source_id: str, requested: Sequence[str] | None
) -> list[SeriesDef]:
    """Pick active series of one source. requested accepts series ids or source codes."""
    active = registry.series_for_source(source_id)
    if not requested:
        return list(active)
    selected: list[SeriesDef] = []
    for name in requested:
        match = next((s for s in active if name in (s.series_id, s.source_code)), None)
        if match is None:
            raise ValueError(f"Unknown or inactive series {name!r} for source {source_id!r}")
        if match not in selected:
            selected.append(match)
    return selected


async def _open_run(engine: AsyncEngine, source_id: str, series_requested: int) -> int:
    async with engine.begin() as conn:
        result = await conn.execute(
            text(
                """
                INSERT INTO ingestion_run (source_id, series_requested)
                VALUES (:source_id, :series_requested)
                RETURNING run_id
                """
            ),
            {"source_id": source_id, "series_requested": series_requested},
        )
        return int(result.scalar_one())


async def _close_run(engine: AsyncEngine, summary: RunSummary, source_id: str) -> None:
    failures = [r for r in summary.results if r.status == "failed"]
    error = "; ".join(f"{r.series_id}: {r.error}" for r in failures)[:_MAX_ERROR_CHARS] or None
    detail = json.dumps({"series": [asdict(r) for r in summary.results]})
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                UPDATE ingestion_run
                SET finished_at = now(),
                    status = :status,
                    rows_fetched = :rows_fetched,
                    rows_inserted = :rows_inserted,
                    rows_skipped_missing = :rows_skipped,
                    rows_skipped_future = :rows_skipped_future,
                    error = :error,
                    detail = CAST(:detail AS jsonb)
                WHERE run_id = :run_id
                """
            ),
            {
                "status": summary.status,
                "rows_fetched": sum(r.rows_fetched for r in summary.results),
                "rows_inserted": sum(r.rows_inserted for r in summary.results),
                "rows_skipped": sum(r.rows_skipped_missing for r in summary.results),
                "rows_skipped_future": sum(r.rows_skipped_future for r in summary.results),
                "error": error,
                "detail": detail,
                "run_id": summary.run_id,
            },
        )
        if summary.status == "succeeded":
            await conn.execute(
                text("UPDATE source SET last_sync_at = now() WHERE source_id = :source_id"),
                {"source_id": source_id},
            )


async def _sync_one(
    engine: AsyncEngine, source: Source, series: SeriesDef, run_id: int, today: date
) -> SeriesResult:
    if source.vintage_method != series.vintage_method:
        raise ValueError(
            f"{series.series_id}: adapter vintage method {source.vintage_method!r} "
            f"does not match registry method {series.vintage_method!r}"
        )
    payload = await source.fetch(series.source_code)
    parsed = source.parse(series.source_code, payload)
    source.validate(series.source_code, parsed, today)
    observations = source.to_observations(series.series_id, parsed)
    async with engine.begin() as conn:
        inserted = await insert_observations(
            conn,
            series_id=series.series_id,
            run_id=run_id,
            rows=observations,
            suppress_unchanged=series.vintage_method == "first_observed",
        )
    return SeriesResult(
        series_id=series.series_id,
        status="succeeded",
        rows_fetched=parsed.rows_fetched,
        rows_skipped_missing=parsed.rows_skipped_missing,
        rows_skipped_future=parsed.rows_skipped_future,
        rows_inserted=inserted,
    )


async def run_source_sync(
    engine: AsyncEngine,
    source: Source,
    registry: Registry,
    *,
    requested: Sequence[str] | None,
    today: date,
) -> RunSummary:
    """Sync every selected series and record the run.

    A failure in one series is logged, reported to Sentry, recorded on the run, and does not
    stop the remaining series. The returned status is "failed" if any series failed.
    """
    series_list = select_series(registry, source.source_id, requested)
    async with engine.begin() as conn:
        await sync_registry(conn, registry)
    run_id = await _open_run(engine, source.source_id, len(series_list))
    summary = RunSummary(run_id=run_id, status="succeeded")

    for series in series_list:
        try:
            result = await _sync_one(engine, source, series, run_id, today)
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            logger.exception(
                "series sync failed", extra={"series_id": series.series_id, "run_id": run_id}
            )
            result = SeriesResult(
                series_id=series.series_id,
                status="failed",
                error=f"{type(exc).__name__}: {exc}"[:_MAX_ERROR_CHARS],
            )
            summary.status = "failed"
        else:
            logger.info("series synced", extra={**asdict(result), "run_id": run_id})
        summary.results.append(result)

    await _close_run(engine, summary, source.source_id)
    logger.info(
        "run finished",
        extra={"run_id": run_id, "status": summary.status, "series": len(summary.results)},
    )
    return summary
