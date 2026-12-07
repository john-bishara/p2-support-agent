"""Sliding-window rate limiter on a Redis sorted set (one Lua script, so check-and-add is atomic).

Key: `{prefix}:rl:{key}`; members are `{now_ms}-{random}` so two requests in the same millisecond both count.
A refused request is NOT added to the window (a blocked client cannot keep itself blocked forever).
"""

import secrets
import time

import redis.asyncio as aioredis

from support_v2.core.redis_guard import DEFAULT_PREFIX, guarded

_SCRIPT = """
local key, now, window_ms, limit, member = KEYS[1], tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3]), ARGV[4]
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window_ms)
if redis.call('ZCARD', key) >= limit then
  return 0
end
redis.call('ZADD', key, now, member)
redis.call('PEXPIRE', key, window_ms)
return 1
"""


async def allow_request(
    redis: aioredis.Redis,
    key: str,
    limit: int = 20,
    window_s: int = 60,
    now_ms: int | None = None,
    prefix: str = DEFAULT_PREFIX,
) -> bool:
    """True if this request fits in the window (and is recorded); False if `limit` requests already happened."""
    now = int(time.time() * 1000) if now_ms is None else now_ms
    member = f"{now}-{secrets.token_hex(6)}"
    allowed = await guarded(
        redis.register_script(_SCRIPT)(  # EVALSHA, with a transparent EVAL fallback when the script is not loaded
            keys=[f"{prefix}:rl:{key}"], args=[now, window_s * 1000, limit, member]
        ),
        "the rate limiter",
    )
    return bool(allowed)
