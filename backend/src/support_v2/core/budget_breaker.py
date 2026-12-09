"""Per-session token budget: a counter in Redis (`{prefix}:budget:{session_id}`, 24 h TTL from the first charge) and a
latch (`{prefix}:budget_latch:{session_id}`, expiring with the counter).

- `reserve_tokens`: before a model call, ONE Lua script checks "used + need <= budget" and adds `need` at once, so two
  concurrent turns of one session (two tabs, web plus WhatsApp) can never both pass the check on the same headroom.
- `settle_tokens`: after the call, replace the reservation by the real usage (the difference may be negative). The
  counter is clamped at 0: if it expired between reserve and settle, a negative delta must not become extra headroom.
- The latch is a kill switch: it is set the first time a reservation does not fit or a charge passes the budget, and
  from then on every check refuses, even if a shorter call would fit again (DECISIONS "Token budget: atomic
  reservation and a session latch").
- `latch=False` (the LLM judge's own budget, `judge:{session_id}`): the same atomic counter, but a refusal or an
  overrun refuses only that turn and never sets a latch (judge fix round 1, controller ruling).
"""

from dataclasses import dataclass

import redis.asyncio as aioredis

from support_v2.core.redis_guard import DEFAULT_PREFIX, guarded

BUDGET_TTL_S = 24 * 3600

# Sets the latch with the counter's remaining TTL (so both expire together), or the full TTL if there is no counter.
_LATCH = """
local function latch(counter, key, ttl_s)
  local pttl = redis.call('PTTL', counter)
  if pttl > 0 then redis.call('SET', key, '1', 'PX', pttl) else redis.call('SET', key, '1', 'EX', ttl_s) end
end
"""

# KEYS: counter, latch. ARGV: tokens, budget, ttl, latch (1/0). Returns {used, latched}.
_CHARGE = (
    _LATCH
    + """
local used = redis.call('INCRBY', KEYS[1], tonumber(ARGV[1]))
if used < 0 then  -- a settle whose reservation expired with the counter: never grant extra headroom
  used = 0
  redis.call('SET', KEYS[1], 0, 'KEEPTTL')
end
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]), 'NX')
if used > tonumber(ARGV[2]) and ARGV[4] == '1' then latch(KEYS[1], KEYS[2], tonumber(ARGV[3])) end
return {used, redis.call('EXISTS', KEYS[2])}
"""
)

# KEYS: counter, latch. ARGV: need, budget, ttl, latch (1/0). Returns {granted (0/1), used}.
_RESERVE = (
    _LATCH
    + """
local used = tonumber(redis.call('GET', KEYS[1]) or '0')
if redis.call('EXISTS', KEYS[2]) == 1 then return {0, used} end
if used + tonumber(ARGV[1]) > tonumber(ARGV[2]) then
  if ARGV[4] == '1' then latch(KEYS[1], KEYS[2], tonumber(ARGV[3])) end
  return {0, used}
end
used = redis.call('INCRBY', KEYS[1], tonumber(ARGV[1]))
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]), 'NX')
return {1, used}
"""
)


@dataclass(frozen=True)
class BudgetState:
    used: int
    exceeded: bool  # used > budget, or the session's latch is set: exactly the budget is still allowed


@dataclass(frozen=True)
class Reservation:
    granted: bool
    tokens: int  # what was added to the counter (0 if not granted)
    used: int  # the counter after the reservation


def _key(prefix: str, session_id: str) -> str:
    return f"{prefix}:budget:{session_id}"


def _latch_key(prefix: str, session_id: str) -> str:
    return f"{prefix}:budget_latch:{session_id}"


async def charge_tokens(
    redis: aioredis.Redis, session_id: str, tokens: int, budget: int = 30000, prefix: str = DEFAULT_PREFIX
) -> BudgetState:
    """Add `tokens` to the session's counter and report the new state (sets the latch if the budget is passed)."""
    if tokens < 0:
        raise ValueError("tokens must be >= 0")
    return await _apply(redis, session_id, tokens, budget, prefix)


async def settle_tokens(
    redis: aioredis.Redis,
    session_id: str,
    reserved: int,
    actual: int,
    budget: int = 30000,
    prefix: str = DEFAULT_PREFIX,
    latch: bool = True,
) -> BudgetState:
    """Replace a reservation by the call's real usage (`actual - reserved` may be negative)."""
    if reserved < 0 or actual < 0:
        raise ValueError("reserved and actual must be >= 0")
    return await _apply(redis, session_id, actual - reserved, budget, prefix, latch)


async def _apply(
    redis: aioredis.Redis, session_id: str, delta: int, budget: int, prefix: str, latch: bool = True
) -> BudgetState:
    keys = [_key(prefix, session_id), _latch_key(prefix, session_id)]
    script = redis.register_script(_CHARGE)  # EVALSHA, with a transparent EVAL fallback
    args = [delta, budget, BUDGET_TTL_S, int(latch)]
    used, latched = await guarded(script(keys=keys, args=args), "the token budget")
    return BudgetState(used=int(used), exceeded=int(used) > budget or bool(int(latched)))


async def reserve_tokens(
    redis: aioredis.Redis,
    session_id: str,
    need: int,
    budget: int = 30000,
    prefix: str = DEFAULT_PREFIX,
    latch: bool = True,
) -> Reservation:
    """Atomically add `need` if it still fits (and the latch is not set); otherwise set the latch (unless
    `latch=False`) and add nothing."""
    if need < 0:
        raise ValueError("need must be >= 0")
    keys = [_key(prefix, session_id), _latch_key(prefix, session_id)]
    script = redis.register_script(_RESERVE)
    args = [need, budget, BUDGET_TTL_S, int(latch)]
    granted, used = await guarded(script(keys=keys, args=args), "the token budget")
    return Reservation(granted=bool(int(granted)), tokens=need if int(granted) else 0, used=int(used))


async def budget_state(
    redis: aioredis.Redis, session_id: str, budget: int = 30000, prefix: str = DEFAULT_PREFIX
) -> BudgetState:
    """Read-only: lets the graph refuse BEFORE calling the model."""

    async def _read() -> tuple[str | None, int]:
        pipe = redis.pipeline(transaction=True)
        pipe.get(_key(prefix, session_id))
        pipe.exists(_latch_key(prefix, session_id))
        raw, latched = await pipe.execute()
        return raw, int(latched)

    raw, latched = await guarded(_read(), "the token budget")
    used = int(raw) if raw is not None else 0
    return BudgetState(used=used, exceeded=used > budget or bool(latched))
