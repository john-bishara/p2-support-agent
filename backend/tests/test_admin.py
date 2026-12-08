"""Task 10 (parked from Task 7): admin path behind the admin bearer.

Reject a pending refund, reissue a lost approval token (new token to the notifier only), list the simulated outbox.
Real Postgres; minimal FastAPI app like test_approvals.
"""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.agent.notifier import MemoryApprovalNotifier, OutboxApprovalNotifier
from support_v2.api.v1 import admin, approvals
from support_v2.core.auth_throttle import AuthThrottle
from support_v2.core.config import Settings
from support_v2.db.models import ApprovalToken, AuditLog, RefundLedger
from support_v2.domain.approval_tokens import issue_token
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError

ADMIN = "admin-test-token"  # pragma: allowlist secret
AUTH = {"Authorization": f"Bearer {ADMIN}"}
SECRET = "jwt-test-secret-" + "x" * 32  # pragma: allowlist secret


def _app(
    factory: async_sessionmaker[AsyncSession],
    outbox: Path,
    admin_token: str | None = ADMIN,
    redis: Any = None,
    prefix: str = "p2v2",
) -> FastAPI:
    app = FastAPI()
    app.state.session_factory = factory
    app.state.auth_throttle = AuthThrottle(redis, factory, prefix)
    app.state.settings = Settings(jwt_secret=SECRET, admin_token=admin_token, approval_outbox_dir=outbox)
    app.state.notifier = MemoryApprovalNotifier()
    app.include_router(approvals.router)
    app.include_router(admin.router)
    return app


async def _client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
def app(domain_factory, tmp_path, redis_client, redis_prefix) -> FastAPI:  # type: ignore[no-untyped-def]
    return _app(domain_factory, tmp_path / "outbox", redis=redis_client, prefix=redis_prefix)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async for c in _client(app):
        yield c


async def _refund(factory, make_order, status: str = "pending_approval") -> tuple[int, str]:  # type: ignore[no-untyped-def]
    await make_order("o-200", amount_cents=8900)
    async with factory() as s, s.begin():
        row = RefundLedger(order_id="o-200", idempotency_key="k1", amount_cents=8900, status=status)
        s.add(row)
        await s.flush()
        token = await issue_token(s, row.id, datetime.now(UTC))
    return row.id, token


async def _status(factory, refund_id: int) -> str:  # type: ignore[no-untyped-def]
    async with factory() as s:
        return (await s.get_one(RefundLedger, refund_id)).status


async def _audit(factory) -> list[tuple[str, dict]]:  # type: ignore[no-untyped-def,type-arg]
    async with factory() as s:
        return [(a.event, a.detail) for a in (await s.execute(select(AuditLog).order_by(AuditLog.id))).scalars()]


# --- auth --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "/api/v1/admin/refunds/1/reject"), ("POST", "/api/v1/admin/refunds/1/reissue"),
     ("GET", "/api/v1/admin/outbox")],
)  # fmt: skip
async def test_admin_endpoints_need_the_bearer(client, method: str, path: str) -> None:  # type: ignore[no-untyped-def]
    assert (await client.request(method, path)).status_code == 401
    wrong = {"Authorization": "Bearer nope"}
    assert (await client.request(method, path, headers=wrong)).status_code == 401


async def test_admin_endpoints_fail_closed_without_admin_token(domain_factory, tmp_path) -> None:  # type: ignore[no-untyped-def]
    async for c in _client(_app(domain_factory, tmp_path, admin_token=None)):
        assert (await c.get("/api/v1/admin/outbox", headers=AUTH)).status_code == 503
        assert (await c.post("/api/v1/admin/refunds/1/reject", headers=AUTH)).status_code == 503


# --- reject ------------------------------------------------------------------------------------------------------


async def test_reject_pending_refund_spends_its_token(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, token = await _refund(domain_factory, make_order)
    resp = await client.post(f"/api/v1/admin/refunds/{refund_id}/reject", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json() == {"status": "rejected", "refund_id": refund_id}
    assert await _status(domain_factory, refund_id) == "rejected"
    # The old token can no longer approve it.
    assert (await client.post("/api/v1/approvals/redeem", json={"token": token}, headers=AUTH)).status_code == 409
    assert await _status(domain_factory, refund_id) == "rejected"
    assert ("approval.reject", {"refund_id": refund_id, "result": "rejected"}) in await _audit(domain_factory)


async def test_reject_twice_is_409_and_unknown_is_404(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, _ = await _refund(domain_factory, make_order)
    assert (await client.post(f"/api/v1/admin/refunds/{refund_id}/reject", headers=AUTH)).status_code == 200
    assert (await client.post(f"/api/v1/admin/refunds/{refund_id}/reject", headers=AUTH)).status_code == 409
    assert (await client.post("/api/v1/admin/refunds/999/reject", headers=AUTH)).status_code == 404


async def test_approved_refund_cannot_be_rejected(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, _ = await _refund(domain_factory, make_order, status="approved")
    assert (await client.post(f"/api/v1/admin/refunds/{refund_id}/reject", headers=AUTH)).status_code == 409
    assert await _status(domain_factory, refund_id) == "approved"


# --- reissue -----------------------------------------------------------------------------------------------------


async def test_reissue_replaces_the_lost_token(app, client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, old = await _refund(domain_factory, make_order)
    resp = await client.post(f"/api/v1/admin/refunds/{refund_id}/reissue", headers=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "reissued" and body["refund_id"] == refund_id and body["expires_at"]
    sent = app.state.notifier.sent
    assert [(n.ledger_id, n.order_id, n.amount_cents) for n in sent] == [(refund_id, "o-200", 8900)]
    new = sent[0].token
    assert new != old and new not in resp.text  # the token goes to the notifier, never into the response
    assert (await client.post("/api/v1/approvals/redeem", json={"token": old}, headers=AUTH)).status_code == 409
    approved = await client.post("/api/v1/approvals/redeem", json={"token": new}, headers=AUTH)
    assert approved.json() == {"status": "approved", "refund_id": refund_id}
    async with domain_factory() as s:
        live = (await s.execute(select(ApprovalToken).where(ApprovalToken.used_at.is_(None)))).scalars().all()
    assert live == []
    assert ("approval.reissue", {"refund_id": refund_id, "result": "reissued"}) in await _audit(domain_factory)


async def test_reissue_for_a_non_pending_refund_is_409(app, client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, _ = await _refund(domain_factory, make_order, status="approved")
    assert (await client.post(f"/api/v1/admin/refunds/{refund_id}/reissue", headers=AUTH)).status_code == 409
    assert (await client.post("/api/v1/admin/refunds/999/reissue", headers=AUTH)).status_code == 404
    assert app.state.notifier.sent == []


# --- outbox ------------------------------------------------------------------------------------------------------


async def test_outbox_lists_simulated_notices(client, domain_factory, tmp_path) -> None:  # type: ignore[no-untyped-def]
    outbox = tmp_path / "outbox"
    notifier = OutboxApprovalNotifier(outbox)
    await notifier.notify(2, "o-2", 9900, "tok-two")
    await notifier.notify(1, "o-1", 8900, "tok-one")
    (outbox / "junk.txt").write_text("not a notice", encoding="utf-8")
    (outbox / "3.json").write_text("{broken", encoding="utf-8")
    resp = await client.get("/api/v1/admin/outbox", headers=AUTH)
    assert resp.status_code == 200
    notices = resp.json()
    assert [n["ledger_id"] for n in notices] == [1, 2]
    assert all(n["simulated"] is True for n in notices)
    assert notices[0]["amount"] == "EUR 89.00" and notices[0]["token"] == "tok-one"  # admin's simulated inbox
    # Reading the inbox exposes live tokens, so every read is audited (fix round 1).
    assert ("admin.outbox_read", {"count": 2}) in await _audit(domain_factory)


async def test_outbox_empty_when_missing(client) -> None:  # type: ignore[no-untyped-def]
    resp = await client.get("/api/v1/admin/outbox", headers=AUTH)
    assert resp.status_code == 200 and resp.json() == []
    assert json.loads(resp.text) == []


@pytest.mark.parametrize("error", [DatabaseBusyError, OutcomeUnknownError])
async def test_an_outbox_read_that_cannot_be_audited_is_refused(  # type: ignore[no-untyped-def]
    client, tmp_path, monkeypatch, error
) -> None:
    """The inbox holds live tokens: if its read cannot be audited, it is not served (T10 M12)."""
    await OutboxApprovalNotifier(tmp_path / "outbox").notify(1, "o-1", 8900, "tok-one")

    async def audit_fails(*args: Any, **kwargs: Any) -> None:
        raise error("audit write failed")

    monkeypatch.setattr(admin, "run_in_transaction", audit_fails)
    resp = await client.get("/api/v1/admin/outbox", headers=AUTH)
    assert resp.status_code == 503 and resp.headers["Retry-After"] == "2"
    assert "tok-one" not in resp.text
