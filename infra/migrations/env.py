"""Alembic environment. Runs migrations through an asyncpg connection.

Migrations must use the direct (non-pooled) Neon endpoint. DDL and advisory locks
do not work reliably through PgBouncer in transaction mode.
"""

from __future__ import annotations

import asyncio
import os

from alembic import context
from mc_runtime.db import create_engine, is_pooled_host
from mc_runtime.logging import configure_logging
from sqlalchemy.engine import Connection, make_url

config = context.config


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL_DIRECT")
    if not url:
        raise RuntimeError("DATABASE_URL_DIRECT is not set. Migrations need the direct Neon URL.")
    if is_pooled_host(make_url(url).host):
        raise RuntimeError("DATABASE_URL_DIRECT points at a pooled host. Use the direct host.")
    return url


def _run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()


async def _run_online() -> None:
    engine = create_engine(_database_url(), use_null_pool=True)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline migrations are not supported. Run against a database.")

configure_logging("migrations")
asyncio.run(_run_online())
