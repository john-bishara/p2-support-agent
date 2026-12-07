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
