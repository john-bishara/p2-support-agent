"""Shared fixtures. Postgres and Redis must be running; if not, tests FAIL (never skip).

Schema comes from `alembic upgrade head` once per session; `clean_db` truncates all tables per test.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import redis.asyncio as aioredis
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

TEST_DATABASE_URL = os.environ.get("P2V2_TEST_DATABASE_URL", "postgresql+asyncpg://p2v2:p2v2@127.0.0.1:55432/p2v2_test")
TEST_REDIS_URL = os.environ.get("P2V2_TEST_REDIS_URL", "redis://127.0.0.1:56379/15")
START_HINT = "start it: docker compose -f docker-compose.yml up -d postgres redis"


@pytest.fixture(scope="session")
async def db_engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(TEST_DATABASE_URL, connect_args={"timeout": 5})
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        await engine.dispose()
        pytest.fail(f"Postgres is not reachable at {TEST_DATABASE_URL} ({exc!r}); {START_HINT}", pytrace=False)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
async def db_session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False)


@pytest.fixture
async def redis_client() -> AsyncIterator["aioredis.Redis"]:
    client = aioredis.from_url(
        TEST_REDIS_URL, socket_connect_timeout=5, socket_timeout=5, decode_responses=True
    )
    try:
        await client.ping()
    except Exception as exc:
        await client.aclose()
        pytest.fail(f"Redis is not reachable at {TEST_REDIS_URL} ({exc!r}); {START_HINT}", pytrace=False)
    await client.flushdb()  # DB 15 is test-only
    yield client
    await client.aclose()


BACKEND_DIR = Path(__file__).resolve().parents[1]


def alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL.replace("%", "%%"))
    return cfg


async def _run_alembic(action: str, revision: str) -> None:
    """Run an alembic command in a worker thread (env.py starts its own event loop)."""
    fn = command.upgrade if action == "upgrade" else command.downgrade
    await asyncio.to_thread(fn, alembic_config(), revision)


@pytest.fixture
def run_alembic():  # type: ignore[no-untyped-def]
    return _run_alembic


@pytest.fixture(scope="session")
async def migrated_engine(db_engine: AsyncEngine) -> AsyncEngine:
    await _run_alembic("upgrade", "head")
    return db_engine


@pytest.fixture
async def clean_db(migrated_engine: AsyncEngine) -> AsyncEngine:
    """Empty every table (except alembic_version) before the test, so tests never leak rows."""
    async with migrated_engine.begin() as conn:
        rows = await conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'")
        )
        names = ", ".join(f'"{r[0]}"' for r in rows)
        if names:
            await conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
    return migrated_engine
