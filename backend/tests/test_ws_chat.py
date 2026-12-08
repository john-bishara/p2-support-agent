"""Task 10: WebSocket chat `/ws/v1/chat/{session_id}?token=<jwt>` on the real app (TestClient runs the lifespan).

Close codes: 4401 = missing/invalid token, 4403 = token for another session or a session owned by someone else.
Real Postgres and Redis (per-run database, per-run key prefix). Offline template model: no paid calls.
"""

from typing import Any

import pytest
from conftest import APP_JWT_SECRET
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from support_v2.core.jwt_auth import issue_session_jwt
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.db.models import AuditLog, Message

A, B = "c-alice", "c-bob"
EVENT_TYPES = {"token", "cache_hit", "guardrail_event", "tool_result", "approval_queued", "done", "error"}


def jwt_for(customer: str, session_id: str, secret: str = APP_JWT_SECRET) -> str:
    return issue_session_jwt(customer, session_id, secret)


def until_done(ws: Any) -> list[dict[str, Any]]:
    events = []
    while True:
        event = ws.receive_json()
        assert set(event) == {"type", "payload"} and event["type"] in EVENT_TYPES
        events.append(event)
        if event["type"] == "done":
            return events


def of(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [e["payload"] for e in events if e["type"] == kind]


def close_code(client: TestClient, path: str) -> int:
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(path) as ws:
            ws.receive_json()
    return closed.value.code


@pytest.fixture
async def orders(make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None, amount_cents=4250)
    await make_order("2002", customer_id=B, status="shipped", delivered_at=None, amount_cents=1999)


async def test_full_round_trip_streams_tool_result_tokens_then_done(
    make_app, orders, domain_factory, redis_client, redis_prefix
) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client, client.websocket_connect(f"/ws/v1/chat/s-1?token={jwt_for(A, 's-1')}") as ws:
        ws.send_json({"text": "Where is my order 1001?"})
        events = until_done(ws)
        ws.send_json({"text": "Where is my order 1001?"})  # the socket stays open for the next message
        second = until_done(ws)
    kinds = [e["type"] for e in events]
    assert kinds.index("tool_result") < kinds.index("token") < kinds.index("done") == len(kinds) - 1
    reply = "".join(p["text"] for p in of(events, "token"))
    assert "1001" in reply and "EUR 42.50" in reply
    assert of(events, "done")[0]["status"] == "answered"
    assert of(second, "done")[0]["status"] == "answered"
    assert await redis_client.get(f"{redis_prefix}:session_owner:s-1") == A
    async with domain_factory() as s:
        stored = (await s.execute(select(Message).order_by(Message.id))).scalars().all()
        turns = (await s.execute(select(AuditLog).where(AuditLog.event == "chat.turn"))).scalars().all()
    assert [(m.session_id, m.customer_id, m.role) for m in stored][:2] == [("s-1", A, "user"), ("s-1", A, "assistant")]
    assert len(stored) == 4
    assert len(turns) == 2
    detail = turns[0].detail
    assert detail["channel"] == "ws" and detail["status"] == "answered" and detail["tools"] == {"lookup_order": 1}
    assert isinstance(detail["latency_ms"], int) and detail["session_id"] == "s-1"


@pytest.mark.parametrize("query", ["", "?token=", "?token=not-a-jwt"])
async def test_missing_or_invalid_token_closes_4401(make_app, query: str) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        assert close_code(client, f"/ws/v1/chat/s-1{query}") == 4401


async def test_token_signed_with_another_secret_closes_4401(make_app) -> None:  # type: ignore[no-untyped-def]
    forged = jwt_for(A, "s-1", secret="another-secret-of-at-least-32-bytes-long")  # pragma: allowlist secret
    with TestClient(make_app()) as client:
        assert close_code(client, f"/ws/v1/chat/s-1?token={forged}") == 4401


async def test_jwt_for_session_s1_on_path_s2_closes_4403(make_app, redis_client, redis_prefix) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        assert close_code(client, f"/ws/v1/chat/s-2?token={jwt_for(A, 's-1')}") == 4403
    assert await redis_client.get(f"{redis_prefix}:session_owner:s-2") is None  # nothing claimed


async def test_second_customer_on_an_owned_session_closes_4403(
    make_app, orders, redis_client, redis_prefix
) -> None:  # type: ignore[no-untyped-def]
    """Two browser tabs, same session_id, different customers' valid JWTs: the second is refused."""
    with TestClient(make_app()) as client:
        with client.websocket_connect(f"/ws/v1/chat/s-1?token={jwt_for(A, 's-1')}") as ws:
            ws.send_json({"text": "Where is my order 1001?"})
            until_done(ws)
            assert close_code(client, f"/ws/v1/chat/s-1?token={jwt_for(B, 's-1')}") == 4403  # while A is connected
        assert close_code(client, f"/ws/v1/chat/s-1?token={jwt_for(B, 's-1')}") == 4403  # and after A left
        with client.websocket_connect(f"/ws/v1/chat/s-1?token={jwt_for(A, 's-1')}") as ws:  # the owner may return
            ws.send_json({"text": "Where is my order 1001?"})
            assert of(until_done(ws), "done")[0]["status"] == "answered"
    assert await redis_client.get(f"{redis_prefix}:session_owner:s-1") == A
    assert 0 < await redis_client.ttl(f"{redis_prefix}:session_owner:s-1") <= 24 * 3600


async def test_too_long_message_gets_error_and_done_and_the_socket_stays_open(make_app, orders) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client, client.websocket_connect(f"/ws/v1/chat/s-1?token={jwt_for(A, 's-1')}") as ws:
        ws.send_json({"text": "x" * (MAX_INPUT_CHARS + 1)})
        events = until_done(ws)
        assert [e["type"] for e in events] == ["error", "done"]
        assert events[0]["payload"]["code"] == "input_too_long"
        assert events[1]["payload"]["status"] == "refused"
        ws.send_json({"text": "Where is my order 1001?"})
        assert of(until_done(ws), "done")[0]["status"] == "answered"


@pytest.mark.parametrize("frame", ["not json", '{"nope": 1}', '{"text": 5}', "[]"])
async def test_malformed_frame_gets_bad_request_error_and_done(make_app, orders, frame: str) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client, client.websocket_connect(f"/ws/v1/chat/s-1?token={jwt_for(A, 's-1')}") as ws:
        ws.send_text(frame)
        events = until_done(ws)
        assert [e["type"] for e in events] == ["error", "done"]
        assert events[0]["payload"]["code"] == "bad_request"


async def test_redis_down_refuses_the_session_fail_closed(make_app) -> None:  # type: ignore[no-untyped-def]
    app = make_app(redis_url="redis://127.0.0.1:1/0")  # nothing listens there
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect(f"/ws/v1/chat/s-1?token={jwt_for(A, 's-1')}") as ws:
                event = ws.receive_json()
                assert event["type"] == "error" and event["payload"]["code"] == "guardrail_unavailable"
                ws.receive_json()
        assert closed.value.code == 1011


async def test_refund_flow_on_the_business_clock(make_app, make_order, domain_factory) -> None:  # type: ignore[no-untyped-def]
    """Refund dates follow P2V2_REFERENCE_DATE; the token is issued and redeemed on real UTC time (fix round 1)."""
    from datetime import date

    from conftest import APP_ADMIN_TOKEN

    from support_v2.db.models import RefundLedger

    # 18 days before the real 2026-12-08 but 11 days before the reference date: standard only if today = 2026-12-01.
    await make_order("1001", customer_id=A, amount_cents=4000, delivered_at=date(2026, 11, 20))
    await make_order("1002", customer_id=A, amount_cents=8900, delivered_at=date(2026, 11, 25))  # over the cap
    auth = {"Authorization": f"Bearer {APP_ADMIN_TOKEN}"}
    with TestClient(make_app()) as client:
        with client.websocket_connect(f"/ws/v1/chat/s-r?token={jwt_for(A, 's-r')}") as ws:
            ws.send_json({"text": "I want a refund for order 1001"})
            assert of(until_done(ws), "done")[0]["status"] == "answered"
            ws.send_json({"text": "I want a refund for order 1002"})
            queued = of(until_done(ws), "approval_queued")
        assert [q["order_id"] for q in queued] == ["1002"]
        [notice] = client.get("/api/v1/admin/outbox", headers=auth).json()
        assert notice["order_id"] == "1002" and notice["simulated"] is True
        redeemed = client.post(f"/api/v1/approvals/{notice['token']}", headers=auth)
        assert redeemed.status_code == 200, redeemed.text
    async with domain_factory() as s:
        ledger = (await s.execute(select(RefundLedger).order_by(RefundLedger.id))).scalars().all()
    assert [(r.order_id, r.status) for r in ledger] == [("1001", "approved"), ("1002", "approved")]
