"""Live "approved"/"rejected" push (E2E decision): a human decision reaches the chat that asked for the refund.

The approvals and admin APIs publish to Redis `{prefix}:push:{session_id}`; the chat socket of that session forwards
the event. The event names the refund, order and outcome only, never the approver or a token."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from support_v2.api.v1 import admin, approvals
from support_v2.channels.push import push_channel
from support_v2.core.approver_auth import issue_approver_token
from support_v2.core.auth_throttle import AuthThrottle
from support_v2.core.config import Settings
from support_v2.db.models import RefundLedger
from support_v2.domain.approval_tokens import issue_token

KEY = "approver-test-key-for-push-" + "k" * 16  # pragma: allowlist secret
AUTH = {"Authorization": f"Bearer {issue_approver_token('alice', KEY)}"}
SECRET = "jwt-test-secret-" + "x" * 32  # pragma: allowlist secret


@pytest.fixture
async def client(domain_factory, redis_client, redis_prefix, tmp_path) -> AsyncIterator[httpx.AsyncClient]:  # type: ignore[no-untyped-def]
    app = FastAPI()
    app.state.session_factory = domain_factory
    app.state.auth_throttle = AuthThrottle(redis_client, domain_factory, redis_prefix)
    app.state.settings = Settings(
        jwt_secret=SECRET, approver_signing_key=KEY, approver_ids="alice", approval_outbox_dir=tmp_path
    )
    app.state.channel = SimpleNamespace(redis=redis_client, redis_prefix=redis_prefix)
    app.include_router(approvals.router)
    app.include_router(admin.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _pending(factory, make_order) -> tuple[int, str]:  # type: ignore[no-untyped-def]
    await make_order("o-300", amount_cents=8900)
    async with factory() as s, s.begin():
        row = RefundLedger(
            order_id="o-300", idempotency_key="sess-push:o-300", amount_cents=8900, status="pending_approval"
        )
        s.add(row)
        await s.flush()
        token = await issue_token(s, row.id, datetime.now(UTC))
    return row.id, token


async def _next_message(pubsub: Any) -> dict[str, Any]:
    async def wait() -> dict[str, Any]:
        while True:
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if msg is not None:
                return json.loads(msg["data"])  # type: ignore[no-any-return]

    return await asyncio.wait_for(wait(), 5.0)


@pytest.mark.parametrize("decision", ["approved", "rejected"])
async def test_a_decision_is_pushed_to_the_asking_session(  # type: ignore[no-untyped-def]
    client, domain_factory, make_order, redis_client, redis_prefix, decision
) -> None:
    refund_id, token = await _pending(domain_factory, make_order)
    pubsub = redis_client.pubsub()
    await pubsub.subscribe(push_channel(redis_prefix, "sess-push"))
    try:
        if decision == "approved":
            resp = await client.post("/api/v1/approvals/redeem", json={"token": token}, headers=AUTH)
        else:
            resp = await client.post(f"/api/v1/admin/refunds/{refund_id}/reject", headers=AUTH)
        assert resp.status_code == 200
        event = await _next_message(pubsub)
    finally:
        await pubsub.aclose()
    assert event == {
        "type": "approval_decided",
        "payload": {"refund_id": refund_id, "order_id": "o-300", "status": decision},
    }
    assert "alice" not in json.dumps(event) and token not in json.dumps(event)


def test_the_push_channel_is_scoped_by_prefix_and_session() -> None:
    assert push_channel("p2v2", "s-1") == "p2v2:push:s-1"


async def test_the_hub_fans_out_one_subscription_to_the_session_queues_only() -> None:
    from support_v2.channels.push import PushHub, decision_event

    hub = PushHub(redis=None, prefix="p")
    mine, other = hub.register("s-1"), hub.register("s-2")
    hub.dispatch("p:push:s-1", json.dumps(decision_event(1, "o-1", "approved")))
    hub.dispatch("p:push:s-1", "not json")
    hub.dispatch("p:push:s-1", json.dumps({"type": "token", "payload": {"text": "x"}}))
    hub.dispatch("q:push:s-1", json.dumps(decision_event(2, "o-2", "approved")))  # another prefix
    assert mine.qsize() == 1 and other.qsize() == 0
    assert mine.get_nowait() == decision_event(1, "o-1", "approved")
    hub.unregister("s-1", mine)
    hub.dispatch("p:push:s-1", json.dumps(decision_event(3, "o-3", "rejected")))
    assert mine.qsize() == 0
