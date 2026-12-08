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


# --- atomic reservation and latch (limitations sweep 2026-12-08) -------------------------------------------------
async def test_concurrent_reservations_cannot_share_the_same_headroom(redis_client, redis_prefix):
    """Two turns of one session reserve at the same moment: only one fits in the 1,000 tokens left."""
    import asyncio

    from support_v2.core.budget_breaker import reserve_tokens

    await charge_tokens(redis_client, "c1", 29000, prefix=redis_prefix)
    results = await asyncio.gather(
        *(reserve_tokens(redis_client, "c1", 800, prefix=redis_prefix) for _ in range(10))
    )
    assert sum(r.granted for r in results) == 1
    assert int(await redis_client.get(f"{redis_prefix}:budget:c1")) == 29800


async def test_settle_replaces_the_reservation_by_the_real_usage(redis_client, redis_prefix):
    from support_v2.core.budget_breaker import reserve_tokens, settle_tokens

    held = await reserve_tokens(redis_client, "c2", 2300, prefix=redis_prefix)
    assert held.granted and held.used == 2300
    state = await settle_tokens(redis_client, "c2", held.tokens, 900, prefix=redis_prefix)
    assert state == BudgetState(used=900, exceeded=False)


async def test_a_refused_reservation_latches_the_session(redis_client, redis_prefix):
    """Kill switch: once a reservation did not fit, even a call that would fit now is refused."""
    from support_v2.core.budget_breaker import reserve_tokens, settle_tokens

    big = await reserve_tokens(redis_client, "c3", 29500, prefix=redis_prefix)
    assert big.granted
    assert not (await reserve_tokens(redis_client, "c3", 800, prefix=redis_prefix)).granted  # 30,300 > 30,000
    await settle_tokens(redis_client, "c3", big.tokens, 100, prefix=redis_prefix)  # usage drops far below the budget
    assert (await budget_state(redis_client, "c3", prefix=redis_prefix)) == BudgetState(used=100, exceeded=True)
    assert not (await reserve_tokens(redis_client, "c3", 10, prefix=redis_prefix)).granted


async def test_crossing_the_budget_latches_and_the_latch_expires_with_the_counter(redis_client, redis_prefix):
    await charge_tokens(redis_client, "c4", 30001, prefix=redis_prefix)
    counter_ttl = await redis_client.pttl(f"{redis_prefix}:budget:c4")
    latch_ttl = await redis_client.pttl(f"{redis_prefix}:budget_latch:c4")
    assert 0 < latch_ttl <= counter_ttl <= 86_400_000


async def test_reservation_fails_closed_when_redis_is_down():
    from support_v2.core.budget_breaker import reserve_tokens, settle_tokens

    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.5, socket_timeout=0.5)
    with pytest.raises(GuardrailUnavailable, match="token budget"):
        await reserve_tokens(dead, "x", 1)
    with pytest.raises(GuardrailUnavailable, match="token budget"):
        await settle_tokens(dead, "x", 1, 1)
    await dead.aclose()


async def test_a_settle_after_the_counter_expired_never_goes_negative(redis_client, redis_prefix):
    """Review M6: the reservation's counter expired (24 h TTL) before the settle; a negative delta on the fresh key
    must not leave a negative counter, which would be extra headroom for the next 24 h."""
    from support_v2.core.budget_breaker import reserve_tokens, settle_tokens

    state = await settle_tokens(redis_client, "s-exp", reserved=900, actual=100, prefix=redis_prefix)
    assert state.used == 0
    key = f"{redis_prefix}:budget:s-exp"
    assert int(await redis_client.get(key)) == 0
    assert 0 < await redis_client.ttl(key) <= 24 * 3600
    await reserve_tokens(redis_client, "s-exp", 500, budget=1000, prefix=redis_prefix)
    assert int(await redis_client.get(key)) == 500
