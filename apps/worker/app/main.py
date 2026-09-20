"""Worker entry point.

Usage:
    python -m app.main sync-fred [--series DGS10 --series fred.PAYEMS]
    python -m app.main cost-check
Exit code is non-zero if any series failed or storage is at the limit.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, datetime

import httpx
from mc_runtime.db import create_engine
from mc_runtime.logging import configure_logging
from mc_runtime.sentry import init_sentry

from app.core.config import WorkerSettings
from app.ingest.pipeline import run_source_sync
from app.ingest.registry import load_registry
from app.ops.cost import collect_storage, log_report
from app.sources.fred import FredSource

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
    sub.add_parser("cost-check", help="Log database size against the storage limit")
    return parser


async def _sync_fred(settings: WorkerSettings, requested: Sequence[str] | None) -> int:
    if not settings.fred_api_key:
        raise RuntimeError("FRED_API_KEY is not set")
    registry = load_registry(settings.series_registry_path)
    engine = create_engine(settings.database_url, use_null_pool=True)
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            source = FredSource(
                api_key=settings.fred_api_key, client=client, base_url=settings.fred_base_url
            )
            summary = await run_source_sync(
                engine,
                source,
                registry,
                requested=requested,
                today=datetime.now(UTC).date(),
            )
    finally:
        await engine.dispose()
    return 0 if summary.status == "succeeded" else 1


async def _cost_check(settings: WorkerSettings) -> int:
    engine = create_engine(settings.database_url, use_null_pool=True)
    try:
        async with engine.connect() as conn:
            report = await collect_storage(conn, settings.neon_storage_limit_bytes)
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
    if args.command == "cost-check":
        return asyncio.run(_cost_check(settings))
    raise RuntimeError(f"Unhandled command {args.command!r}")


if __name__ == "__main__":
    raise SystemExit(main())
