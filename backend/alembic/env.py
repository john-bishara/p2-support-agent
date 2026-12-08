"""Async Alembic environment. URL: programmatic `sqlalchemy.url` > P2V2_DATABASE_URL > error."""

import asyncio
import os

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from support_v2.db.models import Base

config = context.config
target_metadata = Base.metadata


def database_url() -> str:
    configured = config.get_main_option("sqlalchemy.url")
    url = configured or os.environ.get("P2V2_DATABASE_URL")
    if not url:
        raise RuntimeError(
            "Set P2V2_DATABASE_URL to run migrations, "
            "e.g. postgresql+asyncpg://user:pass@127.0.0.1:55432/p2v2."  # pragma: allowlist secret
        )
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=database_url(), target_metadata=target_metadata, literal_binds=True, transaction_per_migration=True
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection: Connection) -> None:
    # One transaction per migration file: a migration with an autocommit block (0004, CREATE INDEX CONCURRENTLY)
    # then commits only its own earlier steps, never half of a multi-file upgrade.
    context.configure(connection=connection, target_metadata=target_metadata, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(database_url(), connect_args={"timeout": 5})
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
