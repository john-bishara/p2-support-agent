"""Brute-force throttle on the approvals and admin endpoints (limitations sweep 2026-12-08; README limitation
"no brute-force throttle"). Real Postgres and Redis; minimal FastAPI app like test_approvals."""

import hashlib
import logging
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import redis.asyncio as aioredis
import yaml
from fastapi import FastAPI, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from support_v2.api.v1 import admin, approvals, metrics, sessions
from support_v2.core.approver_auth import issue_approver_token
from support_v2.core.auth_throttle import ADMIN as ADMIN_CLASS
from support_v2.core.auth_throttle import (
    FAIL_LIMIT,
    GLOBAL_FAIL_LIMIT,
    REFRESH,
    WINDOW_S,
    AuthThrottle,
    fingerprint,
    fingerprint_key_from,
)
from support_v2.core.auth_throttle import OPS as OPS_CLASS
from support_v2.core.config import REPO_ROOT, Settings
from support_v2.core.jwt_auth import issue_session_jwt
from support_v2.db.models import AuditLog
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError

APPROVER_KEY = "approver-test-key-for-the-throttle-" + "k" * 12  # pragma: allowlist secret
ADMIN = issue_approver_token("alice", APPROVER_KEY)  # SA-03: approvals and admin take a named approver token
OPS = "ops-bearer-for-the-metrics-endpoint"  # pragma: allowlist secret
AUTH = {"Authorization": f"Bearer {ADMIN}"}
SECRET = "jwt-test-secret-" + "x" * 32  # pragma: allowlist secret
REDEEM = "/api/v1/approvals/redeem"
REFRESH_URL = "/api/v1/sessions/refresh"
KEY = fingerprint_key_from(SECRET)


def _app(factory: async_sessionmaker[AsyncSession], redis: Any, prefix: str) -> FastAPI:
    app = FastAPI()
    app.state.session_factory = factory
    app.state.settings = Settings(
        jwt_secret=SECRET, admin_token=OPS, approver_signing_key=APPROVER_KEY, approver_ids="alice,bob"
    )
    app.state.auth_throttle = AuthThrottle(redis, factory, prefix, fingerprint_key=KEY)
    app.include_router(approvals.router)
    app.include_router(admin.router)
    return app


@pytest.fixture
async def client(domain_factory, redis_client, redis_prefix) -> AsyncIterator[httpx.AsyncClient]:  # type: ignore[no-untyped-def]
    app = _app(domain_factory, redis_client, redis_prefix)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _audit(factory: async_sessionmaker[AsyncSession], event: str) -> list[dict[str, Any]]:
    async with factory() as s:
        return [r.detail for r in (await s.execute(select(AuditLog).where(AuditLog.event == event))).scalars()]


async def test_wrong_bearers_from_one_address_are_throttled_with_retry_after(client, domain_factory) -> None:  # type: ignore[no-untyped-def]
    for i in range(FAIL_LIMIT):
        r = await client.get("/api/v1/approvals", headers={"Authorization": f"Bearer guess-{i}"})
        assert r.status_code == 401
    blocked = await client.get("/api/v1/approvals", headers={"Authorization": "Bearer guess-next"})
    assert blocked.status_code == 429
    assert 0 < int(blocked.headers["Retry-After"]) <= WINDOW_S
    failed = await _audit(domain_factory, "auth.failed")
    assert len(failed) == FAIL_LIMIT and {f["reason"] for f in failed} == {"bad_bearer"}
    assert all("guess" not in str(f) and ADMIN not in str(f) for f in failed)  # no credential in the audit log
    assert len(await _audit(domain_factory, "auth.throttled")) == 1


async def test_admin_routes_share_the_throttle(client) -> None:  # type: ignore[no-untyped-def]
    for _ in range(FAIL_LIMIT):
        assert (await client.post("/api/v1/admin/refunds/1/reject")).status_code == 401
    wrong = {"Authorization": "Bearer guess"}
    assert (await client.get("/api/v1/admin/outbox", headers=wrong)).status_code == 429


async def test_a_valid_approver_is_never_locked_out_by_failures(client, redis_client, redis_prefix) -> None:  # type: ignore[no-untyped-def]
    """SA-21: the credential is checked first; only failures meet the windows. Failures that fill the approver's
    address window and the global window do not block a valid approver token."""
    for i in range(FAIL_LIMIT):  # same address as the approver
        wrong = {"Authorization": f"Bearer guess-{i}"}
        assert (await client.get("/api/v1/approvals", headers=wrong)).status_code == 401
    throttle = AuthThrottle(redis_client, None, redis_prefix, fingerprint_key=KEY)
    for i in range(GLOBAL_FAIL_LIMIT):  # and the global admin window, from many addresses
        await throttle.failed(ADMIN_CLASS, "r", f"10.7.{i}.1", f"guess-{i}", "bad_bearer")
    assert (await client.get("/api/v1/approvals", headers={"Authorization": "Bearer guess-z"})).status_code == 429
    assert (await client.get("/api/v1/approvals", headers=AUTH)).status_code == 200
    assert (await client.get("/api/v1/admin/outbox", headers=AUTH)).status_code == 200


async def test_guessing_approval_tokens_with_a_valid_bearer_is_throttled(client, domain_factory) -> None:  # type: ignore[no-untyped-def]
    for i in range(FAIL_LIMIT):
        token = "A" * 42 + "BCDEFGHIJK"[i] if i % 2 else "malformed"
        assert (await client.post(REDEEM, json={"token": token}, headers=AUTH)).status_code == 404
    r = await client.post(REDEEM, json={"token": "Z" * 43}, headers=AUTH)
    assert r.status_code == 429 and "Retry-After" in r.headers
    reasons = {f["reason"] for f in await _audit(domain_factory, "auth.failed")}
    assert reasons == {"unknown_token", "malformed_token"}


async def test_successful_requests_are_never_counted(client) -> None:  # type: ignore[no-untyped-def]
    for _ in range(FAIL_LIMIT * 3):
        assert (await client.get("/api/v1/approvals", headers=AUTH)).status_code == 200


async def test_one_credential_is_blocked_across_addresses_and_one_address_across_credentials(
    redis_client, redis_prefix
) -> None:  # type: ignore[no-untyped-def]
    throttle = AuthThrottle(redis_client, None, redis_prefix)
    for i in range(FAIL_LIMIT):  # the same bearer from ten addresses
        await throttle.failed(ADMIN_CLASS, "r", f"10.0.0.{i}", "stolen-bearer", "unknown_token", now_ms=1_000)
    with pytest.raises(HTTPException) as blocked:
        await throttle.check(ADMIN_CLASS, "r", "10.9.9.9", "stolen-bearer", now_ms=2_000)
    assert blocked.value.status_code == 429
    # other credential, fresh address: allowed
    await throttle.check(ADMIN_CLASS, "r", "10.9.9.9", "another-bearer", now_ms=2_000)


async def test_the_block_ends_when_the_failures_leave_the_window(redis_client, redis_prefix) -> None:  # type: ignore[no-untyped-def]
    throttle = AuthThrottle(redis_client, None, redis_prefix)
    for _ in range(FAIL_LIMIT):
        await throttle.failed(ADMIN_CLASS, "r", "10.0.0.1", "x", "bad_bearer", now_ms=1_000)
    with pytest.raises(HTTPException) as blocked:
        await throttle.check(ADMIN_CLASS, "r", "10.0.0.1", "y", now_ms=1_000 + 100_000)
    assert blocked.value.headers == {"Retry-After": str(WINDOW_S - 100)}
    await throttle.check(ADMIN_CLASS, "r", "10.0.0.1", "y", now_ms=1_000 + WINDOW_S * 1000 + 1)  # window passed


async def test_redis_keys_hold_only_fingerprints(redis_client, redis_prefix) -> None:  # type: ignore[no-untyped-def]
    throttle = AuthThrottle(redis_client, None, redis_prefix, fingerprint_key=KEY)
    await throttle.failed(ADMIN_CLASS, "r", "203.0.113.7", "secret-bearer-value", "bad_bearer")
    keys = [k async for k in redis_client.scan_iter(match=f"{redis_prefix}:authfail:*")]
    addr = f"{redis_prefix}:authfail:admin:addr:{fingerprint('203.0.113.7', KEY)}"
    cred = f"{redis_prefix}:authfail:admin:cred:{fingerprint('secret-bearer-value', KEY)}"
    assert sorted(keys) == sorted([addr, cred, f"{redis_prefix}:authfail:admin:all"])
    assert all("secret" not in k and "203.0" not in k for k in keys)


async def test_redis_down_fails_closed_with_503(domain_factory) -> None:  # type: ignore[no-untyped-def]
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.5, socket_timeout=0.5)
    app = _app(domain_factory, dead, "p2v2-dead")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        # A failure cannot be counted, so it is refused, never let through uncounted (fail closed).
        assert (await c.get("/api/v1/approvals", headers={"Authorization": "Bearer wrong"})).status_code == 503
        # Redeeming checks the approver's own guess window first, so it fails closed too.
        assert (await c.post(REDEEM, json={"token": "Z" * 43}, headers=AUTH)).status_code == 503
    await dead.aclose()


# --- sweep fix round 1 (review I1, I2, M3, M5) --------------------------------------------------------------------
async def test_rotating_addresses_and_bearers_hit_the_global_admin_cap(redis_client, redis_prefix) -> None:  # type: ignore[no-untyped-def]
    """I1: every guess from a new address with a new bearer misses the address and credential windows; the admin
    class's global window still stops it after GLOBAL_FAIL_LIMIT failures."""
    throttle = AuthThrottle(redis_client, None, redis_prefix)
    for i in range(GLOBAL_FAIL_LIMIT):
        await throttle.check(ADMIN_CLASS, "r", f"10.1.{i}.1", f"guess-{i}", now_ms=1_000 + i)
        await throttle.failed(ADMIN_CLASS, "r", f"10.1.{i}.1", f"guess-{i}", "bad_bearer", now_ms=1_000 + i)
    with pytest.raises(HTTPException) as blocked:
        await throttle.check(ADMIN_CLASS, "r", "10.2.0.1", "guess-new", now_ms=2_000)
    assert blocked.value.status_code == 429
    await throttle.check(REFRESH, "r", "10.2.0.1", "guess-new", now_ms=2_000)  # the refresh class is not capped by it
    await throttle.check(ADMIN_CLASS, "r", "10.2.0.1", "x", now_ms=1_000 + WINDOW_S * 1000 + GLOBAL_FAIL_LIMIT)


async def test_a_blocked_window_is_audited_once_not_per_request(client, domain_factory) -> None:  # type: ignore[no-untyped-def]
    """M5: a blocked client cannot make Postgres write one row per request."""
    for i in range(FAIL_LIMIT):
        await client.get("/api/v1/approvals", headers={"Authorization": f"Bearer guess-{i}"})
    for _ in range(5):
        assert (await client.get("/api/v1/approvals", headers={"Authorization": "Bearer guess-x"})).status_code == 429
    assert len(await _audit(domain_factory, "auth.throttled")) == 1


def _refresh_app(factory: async_sessionmaker[AsyncSession], redis: Any, prefix: str) -> FastAPI:
    app = _app(factory, redis, prefix)
    app.include_router(sessions.router)
    return app


async def test_garbage_refreshes_never_block_a_valid_refresh_from_the_same_address(
    domain_factory, redis_client, redis_prefix
) -> None:  # type: ignore[no-untyped-def]
    """I2: many users share one address (an office, nginx without real_ip). One client's garbage blocks only failing
    refreshes from that address; a valid token still gets a new one, and the admin class is untouched."""
    app = _refresh_app(domain_factory, redis_client, redis_prefix)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        for i in range(FAIL_LIMIT):
            assert (await c.post(REFRESH_URL, headers={"Authorization": f"Bearer junk-{i}"})).status_code == 401
        assert (await c.post(REFRESH_URL, headers={"Authorization": "Bearer junk-more"})).status_code == 429
        valid = issue_session_jwt("c-test-1", "s-1", SECRET)
        resp = await c.post(REFRESH_URL, headers={"Authorization": f"Bearer {valid}"})
        assert resp.status_code == 200, resp.text
        assert (await c.get("/api/v1/approvals", headers=AUTH)).status_code == 200  # separate class, separate window


async def test_a_refresh_whose_audit_row_cannot_be_written_answers_503(
    domain_factory, redis_client, redis_prefix, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    """M3: the refresh is refused with a retryable 503, not an unhandled 500."""
    for error in (DatabaseBusyError, OutcomeUnknownError):

        async def broken(*_: Any, error: type[Exception] = error) -> None:
            raise error("audit failed")

        monkeypatch.setattr(sessions, "run_in_transaction", broken)
        app = _refresh_app(domain_factory, redis_client, redis_prefix)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            valid = issue_session_jwt("c-test-1", "s-1", SECRET)
            resp = await c.post(REFRESH_URL, headers={"Authorization": f"Bearer {valid}"})
        assert resp.status_code == 503 and resp.headers["Retry-After"] == "2" and "jwt" not in resp.text


def _compose_proxy_addresses() -> tuple[str, str]:
    """(the api's default FORWARDED_ALLOW_IPS, the frontend's fixed address) as docker-compose.yml sets them."""
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    allow = compose["services"]["api"]["environment"]["FORWARDED_ALLOW_IPS"]
    default = re.fullmatch(r"\$\{P2V2_FORWARDED_ALLOW_IPS:-([^}]*)\}", allow)
    assert default is not None, allow
    frontend = compose["services"]["frontend"]["networks"]["proxy"]["ipv4_address"]
    return default.group(1), frontend


async def test_a_direct_caller_cannot_spoof_its_address_but_nginx_forwards_the_client(
    domain_factory, redis_client, redis_prefix
) -> None:  # type: ignore[no-untyped-def]
    """I1: uvicorn's proxy-header handling with compose's trusted address. A caller on 8022 arrives from a Docker
    gateway (untrusted): a fresh X-Forwarded-For per guess still lands in ONE address window. nginx (trusted) does
    forward distinct clients."""
    trusted, nginx = _compose_proxy_addresses()
    assert trusted == nginx  # only the frontend's nginx is trusted, nothing else (no Docker-wide ranges)
    app = ProxyHeadersMiddleware(_app(domain_factory, redis_client, redis_prefix), trusted_hosts=trusted)

    def caller(peer: str) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=app, client=(peer, 40000))  # type: ignore[arg-type]
        return httpx.AsyncClient(transport=transport, base_url="http://test")

    gateway = nginx.rsplit(".", 1)[0] + ".1"
    async with caller(gateway) as direct:
        for i in range(FAIL_LIMIT):
            spoofed = {"Authorization": f"Bearer guess-{i}", "X-Forwarded-For": f"10.{i}.{i}.{i}"}
            assert (await direct.get("/api/v1/approvals", headers=spoofed)).status_code == 401
        again = {"Authorization": "Bearer guess-x", "X-Forwarded-For": "10.99.99.99"}
        assert (await direct.get("/api/v1/approvals", headers=again)).status_code == 429
        # SA-21: the approver's valid token is never blocked by the failures on his address.
        assert (
            await direct.get("/api/v1/approvals", headers={**AUTH, "X-Forwarded-For": "10.9.9.9"})
        ).status_code == 200
    async with caller(nginx) as proxy:
        for i in range(FAIL_LIMIT):
            bad = {"Authorization": f"Bearer other-{i}", "X-Forwarded-For": "203.0.113.5"}
            assert (await proxy.get("/api/v1/approvals", headers=bad)).status_code == 401
        blocked = {"Authorization": "Bearer other-x", "X-Forwarded-For": "203.0.113.5"}
        assert (await proxy.get("/api/v1/approvals", headers=blocked)).status_code == 429
        other_client = {"Authorization": "Bearer other-y", "X-Forwarded-For": "198.51.100.7"}
        assert (await proxy.get("/api/v1/approvals", headers=other_client)).status_code == 401  # its own window


# --- fix round 2 (A-M3, A-M6) -------------------------------------------------------------------------------------
def _plain_sha256_prefixes(value: str) -> set[str]:
    digest = hashlib.sha256(value.encode()).hexdigest()
    return {digest[:n] for n in (12, 16, 20, 32)} | {digest}


async def test_no_redis_key_is_an_unsalted_hash_of_the_admin_bearer(client, redis_client, redis_prefix) -> None:  # type: ignore[no-untyped-def]
    """A-M3: a failed approval token is counted under the VALID admin bearer. Its key must be a keyed HMAC, so anyone
    who can read Redis cannot brute-force a short admin token offline from a key name."""
    for token in ("malformed", "Q" * 43):
        assert (await client.post(REDEEM, json={"token": token}, headers=AUTH)).status_code == 404
    for i in range(FAIL_LIMIT):  # and a block, so the :noted markers exist too
        await client.get("/api/v1/approvals", headers={"Authorization": f"Bearer guess-{i}"})
    assert (await client.get("/api/v1/approvals", headers={"Authorization": "Bearer guess-x"})).status_code == 429
    keys = [k async for k in redis_client.scan_iter(match=f"{redis_prefix}:authfail:*")]
    assert any(k.endswith(":noted") for k in keys)
    plain = _plain_sha256_prefixes(ADMIN) | _plain_sha256_prefixes("127.0.0.1")
    assert not any(part in plain or ADMIN in part for k in keys for part in k.split(":")), keys
    assert f"{redis_prefix}:authfail:admin:cred:{fingerprint(ADMIN, KEY)}" in keys


def test_fingerprints_depend_on_the_server_key() -> None:
    assert fingerprint("x", fingerprint_key_from("a" * 32)) != fingerprint("x", fingerprint_key_from("b" * 32))
    assert fingerprint("x", KEY) == fingerprint("x", fingerprint_key_from(SECRET))  # stable across restarts


def test_without_a_server_key_a_random_salt_is_used_and_logged(redis_client, caplog) -> None:  # type: ignore[no-untyped-def]
    with caplog.at_level(logging.WARNING, logger="support_v2.auth_throttle"):
        one, two = AuthThrottle(redis_client), AuthThrottle(redis_client)
    assert one.fingerprint_key != two.fingerprint_key and len(one.fingerprint_key) == 32
    assert "random per-process salt" in caplog.text


def test_the_check_script_declares_every_key_it_writes() -> None:
    """A-M6: Redis Cluster and ACL key patterns need every touched key in KEYS; no key name is built inside Lua."""
    from support_v2.core import auth_throttle

    assert ".. ':noted'" not in auth_throttle._CHECK and "KEYS[n + i]" in auth_throttle._CHECK


# --- hardening fix round 1 (review #5) ----------------------------------------------------------------------------
def _ops_app(factory: async_sessionmaker[AsyncSession], redis: Any, prefix: str) -> FastAPI:
    app = _app(factory, redis, prefix)
    app.include_router(metrics.router)
    return app


async def test_a_full_window_refuses_even_the_right_ops_bearer(domain_factory, redis_client, redis_prefix) -> None:  # type: ignore[no-untyped-def]
    """Review #5: the ops bearer meets the throttle BEFORE it is compared. Once the guessing windows are full, the right
    bearer also gets 429, so a guesser cannot tell a hit from a miss (an oracle that ignored the cap)."""
    app = _ops_app(domain_factory, redis_client, redis_prefix)
    throttle = AuthThrottle(redis_client, None, redis_prefix, fingerprint_key=KEY)
    for i in range(GLOBAL_FAIL_LIMIT):  # rotating addresses and guesses fill the ops bearer's own global window
        await throttle.failed(OPS_CLASS, "r", f"10.8.{i}.1", f"guess-{i}", "bad_bearer")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        hit = await c.get("/api/v1/metrics", headers={"Authorization": f"Bearer {OPS}"})
        miss = await c.get("/api/v1/metrics", headers={"Authorization": "Bearer ops-guess-0001"})
    assert hit.status_code == miss.status_code == 429
    assert hit.headers["Retry-After"] and miss.headers["Retry-After"]


async def test_the_right_ops_bearer_passes_while_windows_are_free(domain_factory, redis_client, redis_prefix) -> None:  # type: ignore[no-untyped-def]
    app = _ops_app(domain_factory, redis_client, redis_prefix)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        for _ in range(FAIL_LIMIT * 2):  # successes are never counted
            assert (await c.get("/api/v1/metrics", headers={"Authorization": f"Bearer {OPS}"})).status_code == 200


# --- hardening fix round 2 (re-review Minor 7) ---------------------------------------------------------------------
async def test_approver_failures_never_lock_out_the_metrics_bearer(domain_factory, redis_client, redis_prefix) -> None:  # type: ignore[no-untyped-def]
    """The ops bearer has windows of its own: junk on the approver endpoints (even a valid approver's malformed
    approval tokens) fills the approvers' windows, never the one in front of metrics, and the reverse holds too."""
    app = _ops_app(domain_factory, redis_client, redis_prefix)
    throttle = AuthThrottle(redis_client, None, redis_prefix, fingerprint_key=KEY)
    for i in range(GLOBAL_FAIL_LIMIT):
        await throttle.failed(ADMIN_CLASS, "r", f"10.9.{i}.1", f"guess-{i}", "bad_bearer")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/api/v1/metrics", headers={"Authorization": f"Bearer {OPS}"})).status_code == 200
        for i in range(FAIL_LIMIT):
            guess = {"Authorization": f"Bearer ops-guess-{i}"}
            assert (await c.get("/api/v1/metrics", headers=guess)).status_code == 401
        assert (await c.get("/api/v1/metrics", headers={"Authorization": "Bearer ops-guess-x"})).status_code == 429
        assert (await c.get("/api/v1/approvals", headers=AUTH)).status_code == 200
