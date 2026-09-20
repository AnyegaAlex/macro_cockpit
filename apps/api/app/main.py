"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from mc_runtime.db import create_engine
from mc_runtime.logging import configure_logging
from mc_runtime.sentry import init_sentry

from app.core.middleware import request_context
from app.routers import health, series
from app.settings import Settings


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application. Settings default to the environment."""
    resolved = settings if settings is not None else Settings()
    configure_logging("api", resolved.log_level)
    init_sentry(
        dsn=resolved.sentry_dsn,
        environment=resolved.environment,
        service="api",
        release=resolved.release,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(resolved.database_url, pool_size=5, max_overflow=0)
        app.state.engine = engine
        app.state.settings = resolved
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(
        title="Macro Cockpit API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.middleware("http")(request_context)
    app.include_router(health.router)
    app.include_router(series.router)
    return app
