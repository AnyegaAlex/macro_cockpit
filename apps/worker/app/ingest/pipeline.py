"""fetch -> parse -> validate -> insert, with durable series and batch progress."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any, Literal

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


def _restore_results(detail: object) -> dict[str, SeriesResult]:
    """Restore durable per-series progress from an unfinished or failed run."""
    if not isinstance(detail, dict):
        return {}
    entries = detail.get("series")
    if not isinstance(entries, list):
        return {}
    restored: dict[str, SeriesResult] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            result = SeriesResult(**entry)
        except (TypeError, ValueError):
            continue
        restored[result.series_id] = result
    return restored


async def _open_or_resume_run(
    engine: AsyncEngine,
    source_id: str,
    requested_series: Sequence[str],
    *,
    allow_legacy_full_run_resume: bool,
) -> tuple[int, dict[str, SeriesResult]]:
    """Resume only a run with the same persisted series scope, otherwise create one."""
    scope = sorted(requested_series)
    async with engine.begin() as conn:
        candidates = (
            await conn.execute(
                text(
                    """
                    SELECT run_id, series_requested, detail
                    FROM ingestion_run
                    WHERE source_id = :source_id AND status IN ('running', 'failed')
                    ORDER BY started_at DESC
                    """
                ),
                {"source_id": source_id},
            )
        ).all()
        for candidate in candidates:
            detail = candidate.detail if isinstance(candidate.detail, dict) else {}
            persisted_scope = detail.get("requested_series")
            if isinstance(persisted_scope, list):
                if sorted(str(item) for item in persisted_scope) != scope:
                    continue
            elif not (
                allow_legacy_full_run_resume and int(candidate.series_requested) == len(scope)
            ):
                # Older runs did not record their exact scope. Only the default full
                # provider run can safely retain the historical count-based behaviour.
                continue

            restored = _restore_results(detail)
            if not set(restored).issubset(scope):
                continue
            return int(candidate.run_id), restored

        new_run_detail = json.dumps({"requested_series": scope, "series": []})
        result = await conn.execute(
            text(
                """
                INSERT INTO ingestion_run (source_id, series_requested, detail)
                VALUES (:source_id, :series_requested, CAST(:detail AS jsonb))
                RETURNING run_id
                """
            ),
            {
                "source_id": source_id,
                "series_requested": len(scope),
                "detail": new_run_detail,
            },
        )
        return int(result.scalar_one()), {}


async def _load_provider_cursor(engine: AsyncEngine, series_id: str) -> dict[str, Any]:
    """Load an incremental cursor, seeding it from already stored FRED vintages when absent."""
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO series_sync_state (
                    series_id, source_id, provider_cursor, last_vintage_date
                )
                SELECT
                    s.series_id,
                    s.source_id,
                    CASE
                        WHEN max(o.vintage_date) IS NULL THEN '{}'::jsonb
                        ELSE jsonb_build_object(
                            'last_vintage_date', max(o.vintage_date)::text
                        )
                    END,
                    max(o.vintage_date)
                FROM series s
                LEFT JOIN observation o ON o.series_id = s.series_id
                WHERE s.series_id = :series_id
                GROUP BY s.series_id, s.source_id
                ON CONFLICT (series_id) DO NOTHING
                """
            ),
            {"series_id": series_id},
        )
        value = (
            await conn.execute(
                text("SELECT provider_cursor FROM series_sync_state WHERE series_id = :series_id"),
                {"series_id": series_id},
            )
        ).scalar_one()
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        decoded = json.loads(value)
        return decoded if isinstance(decoded, dict) else {}
    return {}


async def _start_batch(
    engine: AsyncEngine,
    *,
    run_id: int,
    series_id: str,
    batch_key: str,
    cursor_after: dict[str, Any],
) -> bool:
    """Create or retry a batch record. A previously committed batch is never reopened."""
    async with engine.begin() as conn:
        result = await conn.execute(
            text(
                """
                INSERT INTO ingestion_batch (
                    run_id, series_id, batch_key, cursor_after, status
                )
                VALUES (
                    :run_id, :series_id, :batch_key,
                    CAST(:cursor_after AS jsonb), 'running'
                )
                ON CONFLICT (run_id, series_id, batch_key) DO UPDATE
                SET status = 'running',
                    cursor_after = EXCLUDED.cursor_after,
                    attempt_count = ingestion_batch.attempt_count + 1,
                    rows_fetched = 0,
                    rows_inserted = 0,
                    error = NULL,
                    started_at = now(),
                    finished_at = NULL
                WHERE ingestion_batch.status <> 'succeeded'
                RETURNING batch_id
                """
            ),
            {
                "run_id": run_id,
                "series_id": series_id,
                "batch_key": batch_key,
                "cursor_after": json.dumps(cursor_after),
            },
        )
        return result.scalar_one_or_none() is not None


async def _completed_series_batch_metrics(
    engine: AsyncEngine, *, run_id: int, series_id: str
) -> tuple[int, int, int, int]:
    """Return all previously committed batch counters for a resumed series."""
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    """
                    SELECT COALESCE(SUM(rows_fetched), 0),
                           COALESCE(SUM(rows_inserted), 0),
                           COALESCE(SUM(rows_skipped_missing), 0),
                           COALESCE(SUM(rows_skipped_future), 0)
                    FROM ingestion_batch
                    WHERE run_id = :run_id
                      AND series_id = :series_id
                      AND status = 'succeeded'
                    """
                ),
                {"run_id": run_id, "series_id": series_id},
            )
        ).one()
    return int(row[0]), int(row[1]), int(row[2]), int(row[3])


async def _fail_batch(
    engine: AsyncEngine, *, run_id: int, series_id: str, batch_key: str, error: str
) -> None:
    """Record a failed attempt without overwriting a batch that already committed."""
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                UPDATE ingestion_batch
                SET status = 'failed', error = :error, finished_at = now()
                WHERE run_id = :run_id
                  AND series_id = :series_id
                  AND batch_key = :batch_key
                  AND status <> 'succeeded'
                """
            ),
            {
                "run_id": run_id,
                "series_id": series_id,
                "batch_key": batch_key,
                "error": error[:_MAX_ERROR_CHARS],
            },
        )


async def _persist_progress(
    engine: AsyncEngine,
    run_id: int,
    requested_series: Sequence[str],
    results: Sequence[SeriesResult],
) -> None:
    """Persist the immutable run scope and completed series for safe recovery."""
    detail = json.dumps(
        {
            "requested_series": sorted(requested_series),
            "series": [asdict(result) for result in results],
        }
    )
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE ingestion_run SET detail = CAST(:detail AS jsonb) WHERE run_id = :run_id"),
            {"detail": detail, "run_id": run_id},
        )


async def _close_run(
    engine: AsyncEngine,
    summary: RunSummary,
    source_id: str,
    requested_series: Sequence[str],
) -> None:
    failures = [r for r in summary.results if r.status == "failed"]
    error = "; ".join(f"{r.series_id}: {r.error}" for r in failures)[:_MAX_ERROR_CHARS] or None
    detail = json.dumps(
        {
            "requested_series": sorted(requested_series),
            "series": [asdict(r) for r in summary.results],
        }
    )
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

    cursor = (
        await _load_provider_cursor(engine, series.series_id)
        if source.supports_incremental_sync
        else None
    )
    (
        rows_fetched,
        rows_inserted,
        rows_skipped_missing,
        rows_skipped_future,
    ) = await _completed_series_batch_metrics(engine, run_id=run_id, series_id=series.series_id)

    async for batch in source.iter_batches(series.source_code, cursor):
        should_fetch = await _start_batch(
            engine,
            run_id=run_id,
            series_id=series.series_id,
            batch_key=batch.batch_key,
            cursor_after=batch.cursor_after,
        )
        if not should_fetch:
            logger.info(
                "ingestion batch already completed; skipping",
                extra={
                    "series_id": series.series_id,
                    "batch_key": batch.batch_key,
                    "run_id": run_id,
                },
            )
            continue

        try:
            payload = await batch.fetch()
            parsed = source.parse(series.source_code, payload)
            source.validate(series.source_code, parsed, today)
            observations = source.to_observations(series.series_id, parsed)
            cursor_date_raw = batch.cursor_after.get("last_vintage_date")
            cursor_date = (
                date.fromisoformat(str(cursor_date_raw)) if cursor_date_raw is not None else None
            )

            # The observation write, completed batch marker, and cursor advance share
            # one transaction. A crash cannot advance the cursor past uncommitted rows.
            async with engine.begin() as conn:
                inserted = await insert_observations(
                    conn,
                    series_id=series.series_id,
                    run_id=run_id,
                    rows=observations,
                    suppress_unchanged=series.vintage_method == "first_observed",
                )
                await conn.execute(
                    text(
                        """
                        UPDATE ingestion_batch
                        SET status = 'succeeded',
                            rows_fetched = :rows_fetched,
                            rows_inserted = :rows_inserted,
                            rows_skipped_missing = :rows_skipped_missing,
                            rows_skipped_future = :rows_skipped_future,
                            error = NULL,
                            finished_at = now()
                        WHERE run_id = :run_id
                          AND series_id = :series_id
                          AND batch_key = :batch_key
                        """
                    ),
                    {
                        "rows_fetched": parsed.rows_fetched,
                        "rows_inserted": inserted,
                        "rows_skipped_missing": parsed.rows_skipped_missing,
                        "rows_skipped_future": parsed.rows_skipped_future,
                        "run_id": run_id,
                        "series_id": series.series_id,
                        "batch_key": batch.batch_key,
                    },
                )
                if source.supports_incremental_sync:
                    await conn.execute(
                        text(
                            """
                            INSERT INTO series_sync_state (
                                series_id, source_id, provider_cursor, last_vintage_date
                            )
                            VALUES (
                                :series_id, :source_id,
                                CAST(:provider_cursor AS jsonb), :last_vintage_date
                            )
                            ON CONFLICT (series_id) DO UPDATE
                            SET provider_cursor = CASE
                                    WHEN EXCLUDED.last_vintage_date IS NULL
                                      OR series_sync_state.last_vintage_date IS NULL
                                      OR EXCLUDED.last_vintage_date
                                         >= series_sync_state.last_vintage_date
                                    THEN EXCLUDED.provider_cursor
                                    ELSE series_sync_state.provider_cursor
                                END,
                                last_vintage_date = CASE
                                    WHEN EXCLUDED.last_vintage_date IS NULL
                                    THEN series_sync_state.last_vintage_date
                                    ELSE GREATEST(
                                        COALESCE(
                                            series_sync_state.last_vintage_date,
                                            EXCLUDED.last_vintage_date
                                        ),
                                        EXCLUDED.last_vintage_date
                                    )
                                END,
                                updated_at = now()
                            """
                        ),
                        {
                            "series_id": series.series_id,
                            "source_id": source.source_id,
                            "provider_cursor": json.dumps(batch.cursor_after),
                            "last_vintage_date": cursor_date,
                        },
                    )
        except Exception as exc:
            await _fail_batch(
                engine,
                run_id=run_id,
                series_id=series.series_id,
                batch_key=batch.batch_key,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise

        rows_fetched += parsed.rows_fetched
        rows_skipped_missing += parsed.rows_skipped_missing
        rows_skipped_future += parsed.rows_skipped_future
        rows_inserted += inserted

    if source.supports_incremental_sync:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    """
                    UPDATE series_sync_state
                    SET last_successful_sync_at = now(), updated_at = now()
                    WHERE series_id = :series_id
                    """
                ),
                {"series_id": series.series_id},
            )

    return SeriesResult(
        series_id=series.series_id,
        status="succeeded",
        rows_fetched=rows_fetched,
        rows_skipped_missing=rows_skipped_missing,
        rows_skipped_future=rows_skipped_future,
        rows_inserted=rows_inserted,
    )


async def run_source_sync(
    engine: AsyncEngine,
    source: Source,
    registry: Registry,
    *,
    requested: Sequence[str] | None,
    today: date,
    max_concurrency: int = 1,
) -> RunSummary:
    """Sync selected series with durable batch progress and bounded parallel requests.

    Successfully completed series are skipped when resuming a provider run. Within
    an incomplete series, completed batches and provider cursors survive interruption.
    """
    if max_concurrency < 1:
        raise ValueError("max_concurrency must be at least 1")
    series_list = select_series(registry, source.source_id, requested)
    async with engine.begin() as conn:
        await sync_registry(conn, registry)
    requested_series = [item.series_id for item in series_list]
    run_id, results_by_id = await _open_or_resume_run(
        engine,
        source.source_id,
        requested_series,
        allow_legacy_full_run_resume=requested is None,
    )
    semaphore = asyncio.Semaphore(max_concurrency)
    progress_lock = asyncio.Lock()

    async def process(series: SeriesDef) -> None:
        if results_by_id.get(series.series_id, None) is not None:
            previous = results_by_id[series.series_id]
            if previous.status == "succeeded":
                logger.info(
                    "series already completed; skipping on resume",
                    extra={"series_id": series.series_id, "run_id": run_id},
                )
                return
        async with semaphore:
            try:
                result = await _sync_one(engine, source, series, run_id, today)
            except Exception as exc:
                sentry_sdk.capture_exception(exc)
                logger.exception(
                    "series sync failed",
                    extra={"series_id": series.series_id, "run_id": run_id},
                )
                result = SeriesResult(
                    series_id=series.series_id,
                    status="failed",
                    error=f"{type(exc).__name__}: {exc}"[:_MAX_ERROR_CHARS],
                )
            else:
                logger.info("series synced", extra={**asdict(result), "run_id": run_id})

        async with progress_lock:
            results_by_id[series.series_id] = result
            ordered = [
                results_by_id[item.series_id]
                for item in series_list
                if item.series_id in results_by_id
            ]
            await _persist_progress(engine, run_id, requested_series, ordered)

    await asyncio.gather(*(process(series) for series in series_list))
    ordered_results = [
        results_by_id[item.series_id] for item in series_list if item.series_id in results_by_id
    ]
    summary = RunSummary(
        run_id=run_id,
        status="failed" if any(r.status == "failed" for r in ordered_results) else "succeeded",
        results=ordered_results,
    )
    await _close_run(engine, summary, source.source_id, requested_series)
    logger.info(
        "run finished",
        extra={"run_id": run_id, "status": summary.status, "series": len(summary.results)},
    )
    return summary
