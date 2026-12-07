import pytest
import redis.asyncio as aioredis

from support_v2.core.budget_breaker import BudgetState, budget_state, charge_tokens
from support_v2.core.redis_guard import GuardrailUnavailable


async def test_exactly_budget_is_allowed_and_one_more_is_exceeded(redis_client, redis_prefix):
    s = await charge_tokens(redis_client, "s1", 30000, prefix=redis_prefix)
    assert s == BudgetState(used=30000, exceeded=False)
    s = await charge_tokens(redis_client, "s1", 1, prefix=redis_prefix)
    assert s == BudgetState(used=30001, exceeded=True)


async def test_charges_accumulate_per_session(redis_client, redis_prefix):
    await charge_tokens(redis_client, "s2", 100, prefix=redis_prefix)
    assert (await charge_tokens(redis_client, "s2", 50, prefix=redis_prefix)).used == 150
    assert (await charge_tokens(redis_client, "s3", 5, prefix=redis_prefix)).used == 5


async def test_ttl_24h_set_once(redis_client, redis_prefix):
    await charge_tokens(redis_client, "s4", 1, prefix=redis_prefix)
    ttl = await redis_client.ttl(f"{redis_prefix}:budget:s4")
    assert 86300 < ttl <= 86400
    await redis_client.expire(f"{redis_prefix}:budget:s4", 1000)
    await charge_tokens(redis_client, "s4", 1, prefix=redis_prefix)
    assert await redis_client.ttl(f"{redis_prefix}:budget:s4") <= 1000


async def test_budget_state_is_read_only(redis_client, redis_prefix):
    assert await budget_state(redis_client, "s5", prefix=redis_prefix) == BudgetState(0, False)
    assert await redis_client.exists(f"{redis_prefix}:budget:s5") == 0
    await charge_tokens(redis_client, "s5", 30001, prefix=redis_prefix)
    assert (await budget_state(redis_client, "s5", prefix=redis_prefix)).exceeded is True


async def test_negative_tokens_rejected(redis_client, redis_prefix):
    with pytest.raises(ValueError):
        await charge_tokens(redis_client, "s6", -1, prefix=redis_prefix)


async def test_redis_down_fails_closed():
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.5, socket_timeout=0.5)
    with pytest.raises(GuardrailUnavailable, match="token budget"):
        await charge_tokens(dead, "x", 1)
    with pytest.raises(GuardrailUnavailable):
        await budget_state(dead, "x")
    await dead.aclose()


async def test_hanging_redis_call_times_out_as_guardrail_unavailable():
    import asyncio

    from support_v2.core.redis_guard import guarded

    with pytest.raises(GuardrailUnavailable, match="slow thing"):
        await guarded(asyncio.sleep(10), "slow thing", timeout_s=0.1)
