"""SA-15: the current `jti` of each chat session, in Redis `{prefix}:session_jti:{session_id}` (TTL = the longest
session life). A demo login stores its jti; a refresh rotates it by compare-and-set (`rotate`), so the token it
replaced stops working and a revocation is never overwritten; a logout stores a revocation marker, so every token of
that session stops working. The WebSocket checks the jti at authentication and again before every turn and every
push.

Rotation grace (re-review Minor 1): the frontend refreshes over HTTP and only then sends the new token on its open
socket, so a message sent in between carries the socket's previous token. A rotation therefore keeps the previous
jti under `{key}:prev` for ROTATION_GRACE_S, and an OPEN socket (`is_current_or_previous`) accepts it while the
session is not revoked. Authentication, refresh and rotation stay strict. A logout deletes `:prev` in the same
step, so it revokes at once.

A session with no record is accepted: tokens minted outside the API (tests, the red-team harness) have none, and a
Redis flush must not lock every customer out. The cost: after a flush, a retired token works again until it expires
(at most an hour). Redis down -> GuardrailUnavailable (the caller fails closed).
"""

import redis.asyncio as aioredis

from support_v2.core.jwt_auth import MAX_TTL_S, SessionClaims
from support_v2.core.redis_guard import guarded

REVOKED = "revoked"  # never a jti (a jti is >= 16 urlsafe characters)
ROTATION_GRACE_S = 30


def jti_key(prefix: str, session_id: str) -> str:
    return f"{prefix}:session_jti:{session_id}"


async def remember(redis: aioredis.Redis, prefix: str, claims: SessionClaims) -> None:
    await guarded(redis.set(jti_key(prefix, claims.session_id), claims.jti, ex=MAX_TTL_S), "session store")


async def is_current(redis: aioredis.Redis, prefix: str, claims: SessionClaims) -> bool:
    stored = await guarded(redis.get(jti_key(prefix, claims.session_id)), "session store")
    if stored is None:
        return True
    value = stored.decode() if isinstance(stored, bytes) else str(stored)
    return value == claims.jti


async def is_current_or_previous(redis: aioredis.Redis, prefix: str, claims: SessionClaims) -> bool:
    """For an already open socket only: the current jti, or the one it replaced within the grace period."""
    key = jti_key(prefix, claims.session_id)
    stored, previous = await guarded(redis.mget([key, f"{key}:prev"]), "session store")
    values = [v.decode() if isinstance(v, bytes) else v for v in (stored, previous)]
    if values[0] is None:
        return True
    return values[0] != REVOKED and claims.jti in values


# One step: the revocation marker set and the grace entry gone, so a logout never leaves a token in grace.
_REVOKE = """
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('DEL', KEYS[2])
return 1
"""


async def revoke(redis: aioredis.Redis, prefix: str, session_id: str) -> None:
    key = jti_key(prefix, session_id)
    await guarded(redis.eval(_REVOKE, 2, key, f"{key}:prev", REVOKED, str(MAX_TTL_S)), "session store")


# Compare-and-set (review I2): the new jti is stored only when the session still holds the old one, or holds nothing
# (a token minted outside the API). A revocation is never overwritten, so a refresh racing a logout cannot revive it.
# On success the replaced jti is kept under KEYS[2] for the grace period (open sockets only).
_ROTATE = """
local stored = redis.call('GET', KEYS[1])
if stored == ARGV[3] then return 0 end
if stored == false or stored == ARGV[1] then
  redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[4])
  redis.call('SET', KEYS[2], ARGV[1], 'EX', ARGV[5])
  return 1
end
return 0
"""


async def rotate(redis: aioredis.Redis, prefix: str, old: SessionClaims, new: SessionClaims) -> bool:
    """Make `new` the session's current token if `old` still is. False: retired, revoked or rotated meanwhile."""
    key = jti_key(prefix, old.session_id)
    script = redis.eval(_ROTATE, 2, key, f"{key}:prev", old.jti, new.jti, REVOKED, str(MAX_TTL_S), ROTATION_GRACE_S)
    done = await guarded(script, "session store")
    return bool(int(done))
