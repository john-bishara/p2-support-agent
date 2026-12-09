import redis.asyncio as aioredis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker


async def test_db_engine_connects(db_engine: AsyncEngine) -> None:
    async with db_engine.connect() as conn:
        assert (await conn.execute(text("SELECT 1"))).scalar_one() == 1


async def test_db_session_factory_connects(db_session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with db_session_factory() as session:
        assert (await session.execute(text("SELECT 1"))).scalar_one() == 1


async def test_redis_client_pings(redis_client: aioredis.Redis) -> None:
    assert await redis_client.ping() is True


async def test_run_uses_its_own_database(db_engine: AsyncEngine) -> None:
    async with db_engine.connect() as conn:
        name = (await conn.execute(text("SELECT current_database()"))).scalar_one()
    assert name.startswith("p2v2_test_") and name != "p2v2_test"


async def test_redis_cleanup_touches_only_this_runs_prefix(redis_client: aioredis.Redis, redis_prefix: str) -> None:
    from conftest import _delete_prefixed

    other = "p2v2test:someone-else:k"
    await redis_client.set(redis_prefix + "k", "1")
    await redis_client.set(other, "1", ex=60)
    try:
        await _delete_prefixed(redis_client, redis_prefix)
        assert await redis_client.get(redis_prefix + "k") is None
        assert await redis_client.get(other) == "1"
    finally:
        await redis_client.delete(other)


def test_only_old_run_databases_count_as_stale() -> None:
    from conftest import _is_stale

    now = 1_800_000_000.0
    assert not _is_stale("p2v2_test", now)  # the shared base DB is never dropped
    assert not _is_stale("p2v2_test_abc_123_ff00aa", now)  # no epoch: not ours
    assert not _is_stale(f"p2v2_test_{int(now) - 60}_123_ff00aa", now)  # a run that is still going
    assert _is_stale(f"p2v2_test_{int(now) - 3601}_123_ff00aa", now)
