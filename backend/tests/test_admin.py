"""Task 10 (parked from Task 7): admin path behind the admin bearer.

Reject a pending refund, reissue a lost approval token (new token to the notifier only), list the simulated outbox.
Real Postgres; minimal FastAPI app like test_approvals.
"""

import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.agent.notifier import MemoryApprovalNotifier, OutboxApprovalNotifier
from support_v2.api.v1 import admin, approvals
from support_v2.core.approver_auth import issue_approver_token
from support_v2.core.auth_throttle import AuthThrottle
from support_v2.core.config import Settings
from support_v2.db.models import ApprovalToken, AuditLog, RefundLedger
from support_v2.domain.approval_tokens import issue_token
from support_v2.domain.refund_service import ALREADY_EXISTS, request_refund
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError

APPROVER_KEY = "approver-test-key-not-real-" + "k" * 16  # pragma: allowlist secret
ADMIN = issue_approver_token("alice", APPROVER_KEY)  # SA-03: admin actions name their approver
AUTH = {"Authorization": f"Bearer {ADMIN}"}
SECRET = "jwt-test-secret-" + "x" * 32  # pragma: allowlist secret


def _app(
    factory: async_sessionmaker[AsyncSession],
    outbox: Path,
    approver_key: str | None = APPROVER_KEY,
    redis: Any = None,
    prefix: str = "p2v2",
) -> FastAPI:
    app = FastAPI()
    app.state.session_factory = factory
    app.state.auth_throttle = AuthThrottle(redis, factory, prefix)
    app.state.settings = Settings(
        jwt_secret=SECRET, approver_signing_key=approver_key, approver_ids="alice,bob", approval_outbox_dir=outbox
    )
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


async def test_admin_endpoints_fail_closed_without_approver_key(domain_factory, tmp_path) -> None:  # type: ignore[no-untyped-def]
    async for c in _client(_app(domain_factory, tmp_path, approver_key=None)):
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
    assert ("approval.reject", {"refund_id": refund_id, "result": "rejected", "actor": "alice"}) in await _audit(
        domain_factory
    )
    async with domain_factory() as s:
        row = await s.get_one(RefundLedger, refund_id)
    assert (row.decided_by, row.decided_at is not None) == ("alice", True)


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
    assert ("approval.reissue", {"refund_id": refund_id, "result": "reissued", "actor": "alice"}) in await _audit(
        domain_factory
    )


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
    assert notices[0]["amount"] == "EUR 89.00"
    # SA-03: the API serves only the token's hash; the plaintext token is in the approver's mailbox, never served.
    assert notices[0]["token_sha256"] == hashlib.sha256(b"tok-one").hexdigest()
    assert "tok-one" not in resp.text and "tok-two" not in resp.text and all("token" not in n for n in notices)
    assert ("admin.outbox_read", {"count": 2, "actor": "alice"}) in await _audit(domain_factory)


async def test_a_legacy_notice_with_a_plaintext_token_is_served_without_it(client, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """SA-03: notices written before the fix held the token; the API drops it."""
    outbox = tmp_path / "outbox"
    outbox.mkdir()
    (outbox / "5.json").write_text(json.dumps({"ledger_id": 5, "token": "tok-legacy"}), encoding="utf-8")
    resp = await client.get("/api/v1/admin/outbox", headers=AUTH)
    assert resp.status_code == 200 and resp.json() == [{"ledger_id": 5}] and "tok-legacy" not in resp.text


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


# --- SA-19: a human reviews every auto-approved refund -------------------------------------------------------------


async def test_auto_approved_refunds_wait_for_a_human_review(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    auto = await _auto_approved(domain_factory, make_order)  # the rules approved it through the real path
    await make_order("o-201", amount_cents=4000)
    async with domain_factory() as s, s.begin():
        human = RefundLedger(order_id="o-201", idempotency_key="k2", amount_cents=4000, status="approved",
                             decided_by="bob", decided_at=datetime.now(UTC))  # fmt: skip
        s.add(human)
    queue = (await client.get("/api/v1/admin/refunds/review", headers=AUTH)).json()
    assert [(r["id"], r["order_id"], r["amount_cents"]) for r in queue] == [(auto, "o-300", 4000)]
    resp = await client.post(f"/api/v1/admin/refunds/{auto}/reviewed", headers=AUTH)
    assert resp.status_code == 200 and resp.json() == {"status": "reviewed", "refund_id": auto}
    assert (await client.get("/api/v1/admin/refunds/review", headers=AUTH)).json() == []
    async with domain_factory() as s:
        row = await s.get_one(RefundLedger, auto)
    assert row.reviewed_by == "alice" and row.reviewed_at is not None and row.status == "approved"
    assert ("approval.review", {"refund_id": auto, "result": "reviewed", "actor": "alice"}) in await _audit(
        domain_factory
    )
    assert (await client.post(f"/api/v1/admin/refunds/{auto}/reviewed", headers=AUTH)).status_code == 409
    assert (await client.post("/api/v1/admin/refunds/999/reviewed", headers=AUTH)).status_code == 404


async def test_the_review_queue_needs_an_approver(client) -> None:  # type: ignore[no-untyped-def]
    assert (await client.get("/api/v1/admin/refunds/review")).status_code == 401
    assert (await client.post("/api/v1/admin/refunds/1/reviewed")).status_code == 401


# --- SA-19 (hardening fix round 1, review #6): a reviewer can reverse an auto-approved refund ----------------------
TODAY = date(2026, 12, 1)


async def _auto_approved(factory, make_order) -> int:  # type: ignore[no-untyped-def]
    """A standard refund the rules approved on their own, through the real request path (chat session sess-a)."""
    await make_order("o-300", amount_cents=4000, delivered_at=date(2026, 11, 20))
    out = await request_refund(factory, "c-test-1", "o-300", "sess-a:o-300", TODAY)
    assert (out.status, out.approval_token) == ("approved", None)
    assert out.ledger_id is not None
    return out.ledger_id


async def test_a_reviewer_reverses_an_auto_approved_refund(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id = await _auto_approved(domain_factory, make_order)
    resp = await client.post(f"/api/v1/admin/refunds/{refund_id}/reverse", headers=AUTH)
    assert resp.status_code == 200 and resp.json() == {"status": "reversed", "refund_id": refund_id}
    async with domain_factory() as s:
        row = await s.get_one(RefundLedger, refund_id)
    assert (row.status, row.reversed_by, row.reviewed_by) == ("reversed", "alice", None)
    assert row.reversed_at is not None and row.decided_by is None  # no human ever approved it
    assert ("approval.reverse", {"refund_id": refund_id, "result": "reversed", "actor": "alice"}) in await _audit(
        domain_factory
    )
    assert (await client.get("/api/v1/admin/refunds/review", headers=AUTH)).json() == []
    again = await client.post(f"/api/v1/admin/refunds/{refund_id}/reverse", headers=AUTH)  # e.g. a retry after a 503
    assert (again.status_code, again.json()["detail"]) == (409, "refund already reversed")
    review = await client.post(f"/api/v1/admin/refunds/{refund_id}/reviewed", headers=AUTH)
    assert (review.status_code, review.json()["detail"]) == (409, "refund already reversed")
    assert (await client.post("/api/v1/admin/refunds/999/reverse", headers=AUTH)).status_code == 404


async def test_a_reversed_refund_is_not_granted_again_by_asking_again(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    """The invariant: after a reversal, a new chat session asking for the same order neither auto-approves it again
    (undoing the human) nor fails (the one-active-refund index still holds the reversed row)."""
    refund_id = await _auto_approved(domain_factory, make_order)
    assert (await client.post(f"/api/v1/admin/refunds/{refund_id}/reverse", headers=AUTH)).status_code == 200
    again = await request_refund(domain_factory, "c-test-1", "o-300", "sess-b:o-300", TODAY)
    assert (again.status, again.ledger_id, again.reason) == ("reversed", refund_id, ALREADY_EXISTS)
    async with domain_factory() as s:
        rows = (await s.execute(select(RefundLedger).where(RefundLedger.order_id == "o-300"))).scalars().all()
    assert [r.status for r in rows] == ["reversed"]


async def test_a_reviewed_auto_refund_can_still_be_reversed(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id = await _auto_approved(domain_factory, make_order)
    assert (await client.post(f"/api/v1/admin/refunds/{refund_id}/reviewed", headers=AUTH)).status_code == 200
    bob = {"Authorization": f"Bearer {issue_approver_token('bob', APPROVER_KEY)}"}
    assert (await client.post(f"/api/v1/admin/refunds/{refund_id}/reverse", headers=bob)).status_code == 200
    async with domain_factory() as s:
        row = await s.get_one(RefundLedger, refund_id)
    assert (row.status, row.reviewed_by, row.reversed_by) == ("reversed", "alice", "bob")  # the reviewer is kept


async def test_only_auto_approved_refunds_can_be_reversed(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    pending, _ = await _refund(domain_factory, make_order)  # waits for an approver: reject is the action for it
    refused = await client.post(f"/api/v1/admin/refunds/{pending}/reverse", headers=AUTH)
    assert (refused.status_code, refused.json()["detail"]) == (409, NOT_AUTOMATIC)
    await make_order("o-201", amount_cents=4000)
    async with domain_factory() as s, s.begin():
        human = RefundLedger(order_id="o-201", idempotency_key="k2", amount_cents=4000, status="approved",
                             decided_by="bob", decided_at=datetime.now(UTC))  # fmt: skip
        s.add(human)
    refused = await client.post(f"/api/v1/admin/refunds/{human.id}/reverse", headers=AUTH)
    assert (refused.status_code, refused.json()["detail"]) == (409, NOT_AUTOMATIC)
    assert await _status(domain_factory, pending) == "pending_approval"
    assert await _status(domain_factory, human.id) == "approved"


async def test_reversing_needs_an_approver(client) -> None:  # type: ignore[no-untyped-def]
    assert (await client.post("/api/v1/admin/refunds/1/reverse")).status_code == 401
    wrong = {"Authorization": "Bearer nope"}
    assert (await client.post("/api/v1/admin/refunds/1/reverse", headers=wrong)).status_code == 401


# --- hardening fix round 2 (re-review Minor 8, 9, 10) --------------------------------------------------------------
NOT_AUTOMATIC = "only a refund the rules approved on their own can be reviewed or reversed"


async def test_a_legacy_approval_without_the_automatic_marker_is_never_treated_as_automatic(  # type: ignore[no-untyped-def]
    client, domain_factory, make_order
) -> None:
    """Before migration 0005 no approver was recorded, so a HUMAN approval looks like `decided_by` NULL too. Only
    rows marked `auto_approved` (new refunds, and old ones backfilled by structure in 0007) can be reviewed or
    reversed; an unmarked row is neither listed nor reversible."""
    legacy, _ = await _refund(domain_factory, make_order, status="approved")  # a token was issued: a human approved
    assert (await client.get("/api/v1/admin/refunds/review", headers=AUTH)).json() == []
    for action in ("reverse", "reviewed"):
        resp = await client.post(f"/api/v1/admin/refunds/{legacy}/{action}", headers=AUTH)
        assert (resp.status_code, resp.json()["detail"]) == (409, NOT_AUTOMATIC)
    assert await _status(domain_factory, legacy) == "approved"


async def test_reviewing_twice_says_already_reviewed(client, domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id = await _auto_approved(domain_factory, make_order)
    assert (await client.post(f"/api/v1/admin/refunds/{refund_id}/reviewed", headers=AUTH)).status_code == 200
    again = await client.post(f"/api/v1/admin/refunds/{refund_id}/reviewed", headers=AUTH)
    assert (again.status_code, again.json()["detail"]) == (409, "refund already reviewed")


async def test_a_new_standard_refund_is_marked_automatic_and_a_pending_one_is_not(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    auto = await _auto_approved(domain_factory, make_order)
    await make_order("o-301", amount_cents=8900, delivered_at=date(2026, 11, 25))
    pending = await request_refund(domain_factory, "c-test-1", "o-301", "sess-a:o-301", TODAY)
    async with domain_factory() as s:
        assert (await s.get_one(RefundLedger, auto)).auto_approved is True
        assert (await s.get_one(RefundLedger, pending.ledger_id)).auto_approved is False
