"""One place that wraps every Redis call: a hard timeout and a single, clear failure type.

Callers (rate limiter, budget, cache) fail CLOSED: when Redis cannot be reached they get `GuardrailUnavailable`
and must refuse the request instead of letting it through unchecked.
"""

import asyncio
from collections.abc import Awaitable

import redis

REDIS_CALL_TIMEOUT_S = 2.0
DEFAULT_PREFIX = "p2v2"


class GuardrailUnavailable(RuntimeError):
    """Redis (rate limit / token budget / cache) could not be reached in time; the caller must refuse (fail closed)."""


async def guarded[T](call: Awaitable[T], what: str, timeout_s: float = REDIS_CALL_TIMEOUT_S) -> T:
    try:
        return await asyncio.wait_for(call, timeout=timeout_s)
    except (redis.RedisError, OSError, TimeoutError) as exc:  # asyncio.TimeoutError is TimeoutError on 3.11+
        raise GuardrailUnavailable(
            f"{what} is unavailable (Redis: {type(exc).__name__}); refusing the request (fail closed)"
        ) from exc


def make_redis(url: str) -> "redis.asyncio.Redis":
    """Redis client with socket timeouts (every command is also wrapped by `guarded`)."""
    import redis.asyncio as aioredis

    return aioredis.from_url(url, socket_connect_timeout=2, socket_timeout=2, decode_responses=True)
