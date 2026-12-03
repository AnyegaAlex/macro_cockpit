"""Worker entry point.

Usage:
    python -m app.main sync-fred [--series DGS10 --series fred.PAYEMS]
    python -m app.main sync-all [--source fred --source yahoo]
    python -m app.main cost-check
Exit code is non-zero if any series failed or storage is at the limit.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime

import httpx
from mc_runtime.db import create_engine
from mc_runtime.logging import configure_logging
from mc_runtime.sentry import init_sentry

from app.core.config import WorkerSettings
from app.ingest.pipeline import run_source_sync
from app.ingest.registry import load_registry
from app.ops.cost import collect_storage, log_report
from app.publish.static_site import build_static_site
from app.sources.fred import FredSource
from app.sources.legacy_providers import build_legacy_sources

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """Command line parser."""
    parser = argparse.ArgumentParser(prog="worker")
    sub = parser.add_subparsers(dest="command", required=True)
    fred = sub.add_parser("sync-fred", help="Fetch FRED series with all vintages")
    fred.add_argument(
        "--series",
        action="append",
        default=None,
        help="Series id or FRED code. Repeat to select several. Default: all active FRED series.",
    )
    sync_all = sub.add_parser("sync-all", help="Sync all configured providers")
    sync_all.add_argument(
        "--source",
        action="append",
        default=None,
        help="Limit the run to one or more source ids (repeat to select several).",
    )
    build_site = sub.add_parser("build-site", help="Build static research outputs from PostgreSQL")
    build_site.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=None,
        help="Knowledge date for a point-in-time snapshot (YYYY-MM-DD).",
    )
    sub.add_parser("cost-check", help="Log database size against the storage limit")
    return parser


async def _sync_fred(settings: WorkerSettings, requested: Sequence[str] | None) -> int:
    if not settings.fred_api_key:
        raise RuntimeError("FRED_API_KEY is not set")
    registry = load_registry(settings.series_registry_path)
    engine = create_engine(settings.database_url, use_null_pool=True)
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=10.0),
            limits=httpx.Limits(max_connections=3, max_keepalive_connections=3),
        ) as client:
            source = FredSource(
                api_key=settings.fred_api_key, client=client, base_url=settings.fred_base_url
            )
            summary = await run_source_sync(
                engine,
                source,
                registry,
                requested=requested,
                today=datetime.now(UTC).date(),
                max_concurrency=3,
            )
    finally:
        await engine.dispose()
    return 0 if summary.status == "succeeded" else 1


async def _sync_all(settings: WorkerSettings, requested_sources: Sequence[str] | None) -> int:
    registry = load_registry(settings.series_registry_path)
    selected = set(requested_sources or [])
    known_sources = {source.source_id for source in registry.sources}
    unknown = selected.difference(known_sources)
    if unknown:
        raise ValueError(f"Unknown source ids: {sorted(unknown)}")

    engine = create_engine(settings.database_url, use_null_pool=True)
    summaries = []
    return_code = 0
    try:
        if not selected or "fred" in selected:
            if settings.fred_api_key:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=10.0),
                    limits=httpx.Limits(max_connections=3, max_keepalive_connections=3),
                ) as client:
                    fred = FredSource(
                        api_key=settings.fred_api_key,
                        client=client,
                        base_url=settings.fred_base_url,
                    )
                    summaries.append(
                        await run_source_sync(
                            engine,
                            fred,
                            registry,
                            requested=None,
                            today=datetime.now(UTC).date(),
                            max_concurrency=3,
                        )
                    )
            else:
                logger.error("FRED_API_KEY missing; FRED ingestion cannot run")
                return_code = 1

        legacy_sources = build_legacy_sources(
            cache_dir=settings.macro_cache_dir,
            enable_yahoo=settings.enable_yahoo,
            enable_bis=settings.enable_bis,
            imf_api_key=settings.imf_sdmx_subscription_key,
            enable_imf=settings.enable_imf,
            enable_cftc=settings.enable_cftc,
            enable_oecd=settings.enable_oecd,
        )
        configured = {source.source_id for source in legacy_sources}
        for source in legacy_sources:
            if selected and source.source_id not in selected:
                continue
            summaries.append(
                await run_source_sync(
                    engine, source, registry, requested=None, today=datetime.now(UTC).date()
                )
            )

        if selected:
            missing = selected.difference(configured).difference({"fred"})
            if missing:
                logger.error(
                    "Requested provider is not configured or credentials are missing: %s",
                    sorted(missing),
                )
                return_code = 1

        if any(summary.status != "succeeded" for summary in summaries):
            return_code = 1
        logger.info(
            "provider sync complete",
            extra={
                "providers_run": len(summaries),
                "failed_runs": sum(summary.status != "succeeded" for summary in summaries),
            },
        )
        return return_code
    finally:
        await engine.dispose()


async def _build_site(settings: WorkerSettings, as_of: date | None = None) -> int:
    engine = create_engine(settings.database_url, use_null_pool=True)
    try:
        manifest = await build_static_site(
            engine,
            output_dir=settings.site_output_dir,
            as_of=as_of,
            allow_raw_series_exports=settings.publish_raw_series,
        )
    finally:
        await engine.dispose()
    logger.info(
        "static site built",
        extra={
            "series": manifest["series_count"],
            "as_of": manifest["as_of"],
            "output_dir": manifest["report"],
        },
    )
    return 0


async def _cost_check(settings: WorkerSettings) -> int:
    engine = create_engine(settings.database_url, use_null_pool=True)
    try:
        async with engine.connect() as conn:
            report = await collect_storage(
                conn,
                settings.neon_storage_limit_bytes,
                settings.research_archive_limit_bytes,
            )
    finally:
        await engine.dispose()
    log_report(report)
    return 1 if report.level == "critical" else 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run one worker command and return the process exit code."""
    args = build_parser().parse_args(argv)
    settings = WorkerSettings()
    configure_logging("worker", settings.log_level)
    init_sentry(
        dsn=settings.sentry_dsn,
        environment=settings.environment,
        service="worker",
        release=settings.release,
    )
    if args.command == "sync-fred":
        return asyncio.run(_sync_fred(settings, args.series))
    if args.command == "sync-all":
        return asyncio.run(_sync_all(settings, args.source))
    if args.command == "build-site":
        return asyncio.run(_build_site(settings, args.as_of))
    if args.command == "cost-check":
        return asyncio.run(_cost_check(settings))
    raise RuntimeError(f"Unhandled command {args.command!r}")


if __name__ == "__main__":
    raise SystemExit(main())
