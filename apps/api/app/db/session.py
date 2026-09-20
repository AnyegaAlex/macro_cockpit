"""Per-request database connection."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine


async def get_connection(request: Request) -> AsyncIterator[AsyncConnection]:
    """Yield a connection in a transaction with a statement timeout."""
    engine: AsyncEngine = request.app.state.engine
    timeout_ms = int(request.app.state.settings.statement_timeout_seconds) * 1000
    async with engine.connect() as conn:
        await conn.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
        yield conn
