"""Per-session token budget. A counter in Redis (`{prefix}:budget:{session_id}`, 24 h TTL)."""

from dataclasses import dataclass

import redis.asyncio as aioredis

from support_v2.core.redis_guard import DEFAULT_PREFIX, guarded

BUDGET_TTL_S = 24 * 3600


@dataclass(frozen=True)
class BudgetState:
    used: int
    exceeded: bool  # used > budget: exactly the budget is still allowed


def _key(prefix: str, session_id: str) -> str:
    return f"{prefix}:budget:{session_id}"


async def charge_tokens(
    redis: aioredis.Redis, session_id: str, tokens: int, budget: int = 30000, prefix: str = DEFAULT_PREFIX
) -> BudgetState:
    """Add `tokens` to the session's counter and report the new state."""
    if tokens < 0:
        raise ValueError("tokens must be >= 0")
    key = _key(prefix, session_id)

    async def _charge() -> int:
        pipe = redis.pipeline(transaction=True)
        pipe.incrby(key, tokens)
        pipe.expire(key, BUDGET_TTL_S, nx=True)  # TTL starts on first use and is not extended by later charges
        used, _ = await pipe.execute()
        return int(used)

    used = await guarded(_charge(), "the token budget")
    return BudgetState(used=used, exceeded=used > budget)


async def budget_state(
    redis: aioredis.Redis, session_id: str, budget: int = 30000, prefix: str = DEFAULT_PREFIX
) -> BudgetState:
    """Read-only: lets the graph refuse BEFORE calling the model."""
    raw = await guarded(redis.get(_key(prefix, session_id)), "the token budget")
    used = int(raw) if raw is not None else 0
    return BudgetState(used=used, exceeded=used > budget)
