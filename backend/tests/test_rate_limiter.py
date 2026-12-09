import asyncio

import pytest
import redis.asyncio as aioredis

from support_v2.cache.rate_limiter import allow_request
from support_v2.core.redis_guard import GuardrailUnavailable


async def test_21st_request_in_window_is_refused_then_allowed_after(redis_client, redis_prefix):
    t0 = 1_000_000
    results = [await allow_request(redis_client, "u1", now_ms=t0 + i, prefix=redis_prefix) for i in range(21)]
    assert results == [True] * 20 + [False]
    assert await allow_request(redis_client, "u1", now_ms=t0 + 59_000, prefix=redis_prefix) is False
    assert await allow_request(redis_client, "u1", now_ms=t0 + 60_021, prefix=redis_prefix) is True


async def test_refused_requests_are_not_recorded(redis_client, redis_prefix):
    for i in range(20):
        await allow_request(redis_client, "u2", now_ms=1000 + i, prefix=redis_prefix)
    for _ in range(5):
        assert await allow_request(redis_client, "u2", now_ms=2000, prefix=redis_prefix) is False
    assert await redis_client.zcard(f"{redis_prefix}:rl:u2") == 20


async def test_same_millisecond_requests_all_count(redis_client, redis_prefix):
    results = [await allow_request(redis_client, "u3", limit=3, now_ms=5000, prefix=redis_prefix) for _ in range(4)]
    assert results == [True, True, True, False]


async def test_keys_are_independent(redis_client, redis_prefix):
    assert await allow_request(redis_client, "a", limit=1, now_ms=1, prefix=redis_prefix)
    assert not await allow_request(redis_client, "a", limit=1, now_ms=2, prefix=redis_prefix)
    assert await allow_request(redis_client, "b", limit=1, now_ms=2, prefix=redis_prefix)


async def test_concurrent_requests_never_exceed_limit(redis_client, redis_prefix):
    out = await asyncio.gather(
        *(allow_request(redis_client, "c", limit=5, now_ms=9000, prefix=redis_prefix) for _ in range(30))
    )
    assert sum(out) == 5


async def test_key_has_ttl(redis_client, redis_prefix):
    await allow_request(redis_client, "ttl", now_ms=None, prefix=redis_prefix)
    assert 0 < await redis_client.pttl(f"{redis_prefix}:rl:ttl") <= 60_000


async def test_redis_down_fails_closed():
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.5, socket_timeout=0.5)
    with pytest.raises(GuardrailUnavailable, match="rate limiter"):
        await allow_request(dead, "x", now_ms=1)
    await dead.aclose()
