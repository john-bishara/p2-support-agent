"""Brute-force throttle for the credential-checking endpoints (approvals, admin, metrics, session refresh).

Only FAILURES count: a wrong or missing admin bearer, an unknown or malformed approval token, a bad refresh token.
Three endpoint classes keep separate windows, so failures on one never block another:
- ADMIN (approvals, admin, metrics on 8022). An approver token is verified FIRST (SA-21): a valid one never touches
  the windows, so nobody can lock the real approver out. The ops bearer (metrics only) is checked against the
  windows BEFORE it is compared (review #5), so once they are full a right guess is refused like a wrong one.
- OPS (the metrics bearer): the same three windows as ADMIN, but its own (re-review Minor 7), so approver junk
  never locks metrics out and guesses at metrics never lock approvers out. Being checked before the compare, it
  needs Redis: metrics answer 503 while Redis is down.
  A failing credential is checked against the windows (429 if one is full, so a blocked client learns nothing
  more) and then counted. A valid approver who
  submits unknown approval tokens is checked against his own credential window only (`credential_only`).
  Three Redis sliding windows: per client address, per credential (a keyed HMAC prefix of the supplied bearer, never
  the value), and one GLOBAL window for the whole class, which slows rotating addresses or bearers to
  GLOBAL_FAIL_LIMIT failures per WINDOW_S. The windows only slow guessing down; the real bound is that every
  credential is unguessable: approver tokens are signed, and start-up refuses an ops bearer, approver key or
  WhatsApp secret under 32 bytes (core/startup_safety.py). Because valid approver tokens skip the windows, filling
  them blocks only further guesses, never the real approver.
- REFRESH (`/api/v1/sessions/refresh`, through the frontend's nginx). A refresh token is a signed JWT, which cannot be
  guessed, so a VALID token is never throttled (it does not touch Redis); only failing refreshes are checked and
  counted, per address and per credential. Garbage from one client behind a shared address therefore never blocks
  another user's valid refresh there.
When a window holds its limit, the request is refused with 429 and Retry-After (seconds until the oldest failure
leaves the window). A refused request is not recorded again, so the block ends WINDOW_S after the failures stop.
Redis down -> 503 (fail closed, like the chat limiter).
Each step is one Lua script (atomic), but check -> verify -> record are separate steps: a burst of concurrent bad
requests that all pass the check before any failure lands can exceed the limit by the burst size.
Every failure is audited (`auth.failed`); a refusal is audited (`auth.throttled`) once per blocked window (a Redis
marker that lives as long as the block), later refusals only go to the log, so an attacker cannot make Postgres write
at his request rate. Audit rows hold the route, the reason and an address hash, never a credential. Every hash is an
HMAC with a key derived from the server secret (fingerprint_key_from), so a Redis key name or an audit row cannot be
reversed by trying candidates offline without that secret.
The client address is uvicorn's (`request.client.host`): it takes X-Forwarded-For only from FORWARDED_ALLOW_IPS,
which compose sets to the frontend's fixed address alone (docker-compose.yml, network `proxy`).
"""

import hashlib
import hmac
import logging
import math
import secrets
import time
from dataclasses import dataclass, field
from typing import Literal

import redis.asyncio as aioredis
from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.core.redis_guard import DEFAULT_PREFIX, GuardrailUnavailable, guarded
from support_v2.domain.audit import record
from support_v2.domain.tx import SessionFactory, run_in_transaction

log = logging.getLogger("support_v2.auth_throttle")

Group = Literal["admin", "ops", "refresh"]
ADMIN: Group = "admin"
OPS: Group = "ops"  # the metrics bearer: windows of its own (re-review Minor 7)
REFRESH: Group = "refresh"

FAIL_LIMIT = 10  # failures per window, per address and per credential
GLOBAL_FAIL_LIMIT = 50  # failures per window for the whole ADMIN class, across every address and credential
WINDOW_S = 600

# KEYS: n windows, then their n `:noted` markers (every key the script touches is declared, for Redis Cluster and
# ACL key patterns). ARGV: now, window ms, then one limit per window. Returns {wait ms (0 = allowed), first (0/1)}.
# A window at its limit gets its marker, which lives until the window frees a slot; "first" is 1 only if this call
# created a marker, so a block is audited once per window.
_CHECK = """
local now, window_ms = tonumber(ARGV[1]), tonumber(ARGV[2])
local n = #KEYS / 2
local wait, first = 0, 0
for i = 1, n do
  local key = KEYS[i]
  redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window_ms)
  if redis.call('ZCARD', key) >= tonumber(ARGV[2 + i]) then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local free_at = math.max(1, tonumber(oldest[2]) + window_ms - now)
    if free_at > wait then wait = free_at end
    if redis.call('SET', KEYS[n + i], '1', 'NX', 'PX', free_at) then first = 1 end
  end
end
return {wait, first}
"""

_RECORD = """
local now, window_ms, member = tonumber(ARGV[1]), tonumber(ARGV[2]), ARGV[3]
for _, key in ipairs(KEYS) do
  redis.call('ZADD', key, now, member)
  redis.call('PEXPIRE', key, window_ms)
end
return 1
"""


def fingerprint_key_from(server_secret: str) -> bytes:
    """The HMAC key for fingerprints, derived from a server secret (the app passes P2V2_JWT_SECRET), so the same
    address or credential maps to the same key across restarts, and nobody without the secret can test guesses."""
    return hmac.new(server_secret.encode(), b"p2v2 auth throttle fingerprint v1", hashlib.sha256).digest()


def fingerprint(value: str, key: bytes) -> str:
    """A short keyed id (HMAC-SHA256) for a credential or an address (Redis keys and audit rows only). Unkeyed, a
    short admin token or an IPv4 address could be recovered from it by trying every candidate offline."""
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()[:16]


def _random_key() -> bytes:
    log.warning(
        "auth throttle: no server key given, using a random per-process salt: counts and audit address hashes "
        "do not carry over a restart (the app passes one derived from P2V2_JWT_SECRET)"
    )
    return secrets.token_bytes(32)


@dataclass(frozen=True)
class AuthThrottle:
    redis: aioredis.Redis
    session_factory: SessionFactory | None = None  # None: no audit rows (logs only)
    prefix: str = DEFAULT_PREFIX
    limit: int = FAIL_LIMIT
    window_s: int = WINDOW_S
    global_limit: int = GLOBAL_FAIL_LIMIT
    fingerprint_key: bytes = field(default_factory=_random_key, repr=False)

    def _windows(
        self, group: Group, address: str, credential: str, credential_only: bool = False
    ) -> list[tuple[str, int]]:
        base = f"{self.prefix}:authfail:{group}"
        if credential_only:
            return [(f"{base}:cred:{fingerprint(credential, self.fingerprint_key)}", self.limit)]
        windows = [
            (f"{base}:addr:{fingerprint(address, self.fingerprint_key)}", self.limit),
            (f"{base}:cred:{fingerprint(credential, self.fingerprint_key)}", self.limit),
        ]
        if group in (ADMIN, OPS):
            windows.append((f"{base}:all", self.global_limit))
        return windows

    async def check(
        self,
        group: Group,
        route: str,
        address: str,
        credential: str,
        now_ms: int | None = None,
        credential_only: bool = False,
    ) -> None:
        """Raise 429 (with Retry-After) if a window of this class is full; 503 if Redis is unavailable.
        `credential_only`: only the window of this (verified) credential, for a valid approver's token guesses."""
        now, windows = _now_ms(now_ms), self._windows(group, address, credential, credential_only)
        script = self.redis.register_script(_CHECK)
        keys = [key for key, _ in windows] + [f"{key}:noted" for key, _ in windows]
        args = [now, self.window_s * 1000, *(limit for _, limit in windows)]
        try:
            wait_ms, first = await guarded(script(keys=keys, args=args), "the auth throttle")
        except GuardrailUnavailable:
            log.error("auth throttle unavailable (Redis): refusing %s", route)
            raise HTTPException(503, "service unavailable: retry in a moment", headers={"Retry-After": "5"}) from None
        if int(wait_ms) > 0:
            retry_after = max(1, math.ceil(int(wait_ms) / 1000))
            if int(first):
                await self._audit("auth.throttled", route, address, "too_many_failures")
            else:
                address_hash = fingerprint(address, self.fingerprint_key)
                log.warning("auth.throttled route=%s address=%s (audited once per window)", route, address_hash)
            raise HTTPException(429, "too many failed attempts: retry later", headers={"Retry-After": str(retry_after)})

    async def failed(
        self, group: Group, route: str, address: str, credential: str, reason: str, now_ms: int | None = None
    ) -> None:
        """Record one failure in every window of the class and audit it. Redis down -> 503 (never uncounted)."""
        now = _now_ms(now_ms)
        member = f"{now}-{secrets.token_hex(6)}"
        keys = [key for key, _ in self._windows(group, address, credential)]
        try:
            await guarded(
                self.redis.register_script(_RECORD)(keys=keys, args=[now, self.window_s * 1000, member]),
                "the auth throttle",
            )
        except GuardrailUnavailable:
            log.error("auth throttle unavailable (Redis): failure on %s not recorded, refusing", route)
            raise HTTPException(503, "service unavailable: retry in a moment", headers={"Retry-After": "5"}) from None
        await self._audit("auth.failed", route, address, reason)

    async def _audit(self, event_name: str, route: str, address: str, reason: str) -> None:
        address_hash = fingerprint(address, self.fingerprint_key)
        log.warning("%s route=%s address=%s reason=%s", event_name, route, address_hash, reason)
        if self.session_factory is None:
            return

        async def write(session: AsyncSession) -> None:
            record(session, event_name, route=route, address_hash=address_hash, reason=reason)

        try:
            await run_in_transaction(self.session_factory, write)
        except Exception as exc:  # the refusal stands either way; the log line above already holds the event
            log.error("%s audit row not written: %s", event_name, type(exc).__name__)


def _now_ms(now_ms: int | None) -> int:
    return int(time.time() * 1000) if now_ms is None else now_ms


def client_address(request: Request) -> str:
    """The peer address as uvicorn resolved it (proxy headers only from FORWARDED_ALLOW_IPS)."""
    return request.client.host if request.client else "unknown"


def get_throttle(request: Request) -> AuthThrottle:
    throttle: AuthThrottle = request.app.state.auth_throttle
    return throttle
