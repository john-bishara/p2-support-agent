"""Task 4 (HTTP part): approvals API. Real Postgres; minimal FastAPI app (the app factory comes in Task 10)."""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.api.v1.approvals import router
from support_v2.core.auth_throttle import AuthThrottle
from support_v2.core.config import Settings
from support_v2.db.models import ApprovalToken, RefundLedger
from support_v2.domain.approval_tokens import issue_token
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError

ADMIN = "admin-test-token"  # pragma: allowlist secret
AUTH = {"Authorization": f"Bearer {ADMIN}"}
SECRET = "jwt-test-secret-not-real-" + "x" * 16  # >= 32 bytes  # pragma: allowlist secret


def _app(
    factory: async_sessionmaker[AsyncSession], admin_token: str | None, redis: Any = None, prefix: str = "p2v2"
) -> FastAPI:
    app = FastAPI()
    app.state.session_factory = factory
    app.state.settings = Settings(jwt_secret=SECRET, admin_token=admin_token)
    app.state.auth_throttle = AuthThrottle(redis, factory, prefix)
    app.include_router(router)
    return app


async def _client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
async def client(
    domain_factory: async_sessionmaker[AsyncSession], redis_client: Any, redis_prefix: str
) -> AsyncIterator[httpx.AsyncClient]:
    async for c in _client(_app(domain_factory, ADMIN, redis_client, redis_prefix)):
        yield c


async def _pending(factory, make_order, issued_at: datetime | None = None) -> tuple[int, str]:  # type: ignore[no-untyped-def]
    await make_order("o-100", amount_cents=8900)
    async with factory() as s, s.begin():
        row = RefundLedger(order_id="o-100", idempotency_key="k1", amount_cents=8900, status="pending_approval")
        s.add(row)
        await s.flush()
        token = await issue_token(s, row.id, issued_at or datetime.now(UTC))
    return row.id, token


async def _status(factory, refund_id: int) -> str:  # type: ignore[no-untyped-def]
    async with factory() as s:
        return (await s.get_one(RefundLedger, refund_id)).status


async def test_redeem_once_then_409(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, token = await _pending(domain_factory, make_order)
    first = await client.post("/api/v1/approvals/redeem", json={"token": token}, headers=AUTH)
    assert first.status_code == 200
    assert first.json() == {"status": "approved", "refund_id": refund_id}
    assert await _status(domain_factory, refund_id) == "approved"
    second = await client.post("/api/v1/approvals/redeem", json={"token": token}, headers=AUTH)
    assert second.status_code == 409


async def test_expired_after_16_minutes_is_410(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, token = await _pending(domain_factory, make_order, datetime.now(UTC) - timedelta(minutes=16))
    resp = await client.post("/api/v1/approvals/redeem", json={"token": token}, headers=AUTH)
    assert resp.status_code == 410
    assert await _status(domain_factory, refund_id) == "pending_approval"


async def test_unknown_and_malformed_tokens_are_404(client, domain_factory) -> None:  # type: ignore[no-untyped-def]
    unknown = "A" * 43
    assert (await client.post("/api/v1/approvals/redeem", json={"token": unknown}, headers=AUTH)).status_code == 404
    for bad in ["short", "A" * 44, "A" * 42 + "!", "A" * 42 + "."]:
        assert (await client.post("/api/v1/approvals/redeem", json={"token": bad}, headers=AUTH)).status_code == 404


async def test_malformed_token_never_touches_db(client) -> None:  # type: ignore[no-untyped-def]
    with patch("support_v2.api.v1.approvals.redeem_token") as redeem:
        resp = await client.post("/api/v1/approvals/redeem", json={"token": "short"}, headers=AUTH)
    assert resp.status_code == 404
    redeem.assert_not_called()


async def test_ten_concurrent_redeems_exactly_one_approved(  # type: ignore[no-untyped-def]
    client, domain_factory, make_order
) -> None:
    refund_id, token = await _pending(domain_factory, make_order)
    redeem = "/api/v1/approvals/redeem"
    resps = await asyncio.gather(*[client.post(redeem, json={"token": token}, headers=AUTH) for _ in range(10)])
    codes = sorted(r.status_code for r in resps)
    assert codes == [200] + [409] * 9
    assert await _status(domain_factory, refund_id) == "approved"


async def test_db_holds_only_the_hash(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    _, token = await _pending(domain_factory, make_order)
    await client.post("/api/v1/approvals/redeem", json={"token": token}, headers=AUTH)
    async with domain_factory() as s:
        hashes = list((await s.execute(select(ApprovalToken.token_hash))).scalars())
        dump = (await s.execute(text("SELECT detail::text FROM audit_log"))).scalars().all()
    assert len(hashes) == 1 and len(hashes[0]) == 64 and token not in hashes[0]
    assert all(token not in d for d in dump)


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic abc"}])
async def test_missing_or_wrong_bearer_is_401(client, domain_factory, make_order, headers) -> None:  # type: ignore[no-untyped-def]
    refund_id, token = await _pending(domain_factory, make_order)
    assert (await client.post("/api/v1/approvals/redeem", json={"token": token}, headers=headers)).status_code == 401
    assert (await client.get("/api/v1/approvals", headers=headers)).status_code == 401
    assert await _status(domain_factory, refund_id) == "pending_approval"


async def test_admin_token_unset_fails_closed_503(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    _, token = await _pending(domain_factory, make_order)
    async for c in _client(_app(domain_factory, None)):
        for resp in (
            await c.post("/api/v1/approvals/redeem", json={"token": token}, headers=AUTH),
            await c.get("/api/v1/approvals", headers=AUTH),
        ):
            assert resp.status_code == 503
            assert "P2V2_ADMIN_TOKEN" in resp.json()["detail"]


async def test_list_pending_has_no_secrets(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, token = await _pending(domain_factory, make_order)
    body = (await client.get("/api/v1/approvals", headers=AUTH)).json()
    assert len(body) == 1
    item = body[0]
    assert set(item) == {"id", "order_id", "amount_cents", "created_at", "expires_at", "prior_rejected_refund_ids"}
    assert item["prior_rejected_refund_ids"] == []
    assert item["id"] == refund_id and item["order_id"] == "o-100" and item["amount_cents"] == 8900
    assert token not in str(body) and "example.test" not in str(body)
    await client.post("/api/v1/approvals/redeem", json={"token": token}, headers=AUTH)
    assert (await client.get("/api/v1/approvals", headers=AUTH)).json() == []


async def test_the_pending_list_shows_the_reviewer_earlier_rejections_on_the_order(
    client, domain_factory, make_order
) -> None:  # type: ignore[no-untyped-def]
    """Review I3: a request after a rejection waits for a human, who sees the earlier rejected refund(s)."""
    await make_order("o-100", amount_cents=4000)
    async with domain_factory() as s, s.begin():
        old = RefundLedger(order_id="o-100", idempotency_key="k0", amount_cents=4000, status="rejected")
        new = RefundLedger(order_id="o-100", idempotency_key="k1", amount_cents=4000, status="pending_approval")
        s.add_all([old, new])
        await s.flush()
        await issue_token(s, new.id, datetime.now(UTC))
    body = (await client.get("/api/v1/approvals", headers=AUTH)).json()
    assert [(i["id"], i["prior_rejected_refund_ids"]) for i in body] == [(new.id, [old.id])]


async def test_outcome_unknown_and_busy_are_503(client) -> None:  # type: ignore[no-untyped-def]
    token = "B" * 43
    with patch("support_v2.api.v1.approvals.redeem_token", side_effect=OutcomeUnknownError("lost")):
        r = await client.post("/api/v1/approvals/redeem", json={"token": token}, headers=AUTH)
    assert r.status_code == 503
    assert r.json() == {"detail": "outcome unknown: check the refund state before retrying"}
    with patch("support_v2.api.v1.approvals.redeem_token", side_effect=DatabaseBusyError("busy")):
        r = await client.post("/api/v1/approvals/redeem", json={"token": token}, headers=AUTH)
    assert r.status_code == 503 and "retry" in r.json()["detail"]


async def test_token_never_logged(client, domain_factory, make_order, caplog) -> None:  # type: ignore[no-untyped-def]
    _, token = await _pending(domain_factory, make_order)
    with caplog.at_level(logging.DEBUG):
        await client.post("/api/v1/approvals/redeem", json={"token": token}, headers=AUTH)
    lines = [r.getMessage() for r in caplog.records]
    assert lines and all(token not in m for m in lines)  # the token is in the body: not even httpx's URL log has it


@pytest.mark.parametrize("token", ["A" * 43, "short"])
async def test_unauthenticated_post_is_401_not_404(client, token) -> None:  # type: ignore[no-untyped-def]
    assert (await client.post("/api/v1/approvals/redeem", json={"token": token})).status_code == 401
