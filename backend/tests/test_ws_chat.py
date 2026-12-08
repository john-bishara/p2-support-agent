"""Task 10: WebSocket chat `/ws/v1/chat/{session_id}` on the real app (TestClient runs the lifespan). Since the
2026-12-08 limitations sweep the JWT is the first frame `{"token": ...}` (never in the URL) and the server answers
`ready`; a newer token re-authenticates the open socket, and the server closes 4401 when the token expires.

Close codes: 4401 = missing/invalid/expired token, 4403 = token for another session or a session owned by someone
else.
Real Postgres and Redis (per-run database, per-run key prefix). Offline template model: no paid calls.
"""

from typing import Any

import pytest
from conftest import APP_JWT_SECRET, chat_socket
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from support_v2.core.jwt_auth import issue_session_jwt
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.db.models import AuditLog, Message

A, B = "c-alice", "c-bob"
EVENT_TYPES = {"token", "cache_hit", "guardrail_event", "tool_result", "approval_queued", "done", "error"}
NO_FRAME = object()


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


def close_code(client: TestClient, session_id: str, frame: Any) -> int:
    """Connect, send `frame` (a token string, raw text, or NO_FRAME) and return the server's close code."""
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(f"/ws/v1/chat/{session_id}") as ws:
            if isinstance(frame, str):
                ws.send_json({"token": frame})
            elif frame is not NO_FRAME:
                ws.send_text(str(frame))
            ws.receive_json()
    return closed.value.code


@pytest.fixture
async def orders(make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None, amount_cents=4250)
    await make_order("2002", customer_id=B, status="shipped", delivered_at=None, amount_cents=1999)


async def test_full_round_trip_streams_tool_result_tokens_then_done(
    make_app, orders, domain_factory, redis_client, redis_prefix
) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client, chat_socket(client, "s-1", jwt_for(A, "s-1")) as ws:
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


class RawFrame:
    """A first frame sent as raw text (not a token frame)."""

    def __init__(self, text: str) -> None:
        self.text = text

    def __str__(self) -> str:
        return self.text


@pytest.mark.parametrize("frame", ["", "not-a-jwt", RawFrame('{"text": "hello"}')], ids=["empty", "junk", "text"])
async def test_missing_or_invalid_token_closes_4401(make_app, frame: Any) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        assert close_code(client, "s-1", frame) == 4401


async def test_a_token_in_the_url_is_ignored(make_app) -> None:  # type: ignore[no-untyped-def]
    """No fallback: `?token=` is not read; without a token frame the socket closes 4401 after the auth timeout."""
    from support_v2.channels import ws_chat

    original = ws_chat.AUTH_TIMEOUT_S
    ws_chat.AUTH_TIMEOUT_S = 0.3
    try:
        with TestClient(make_app()) as client, pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect(f"/ws/v1/chat/s-1?token={jwt_for(A, "s-1")}") as ws:
                ws.receive_json()
        assert closed.value.code == 4401
    finally:
        ws_chat.AUTH_TIMEOUT_S = original


async def test_token_signed_with_another_secret_closes_4401(make_app) -> None:  # type: ignore[no-untyped-def]
    forged = jwt_for(A, "s-1", secret="another-secret-of-at-least-32-bytes-long")  # pragma: allowlist secret
    with TestClient(make_app()) as client:
        assert close_code(client, "s-1", forged) == 4401


async def test_jwt_for_session_s1_on_path_s2_closes_4403(make_app, redis_client, redis_prefix) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        assert close_code(client, "s-2", jwt_for(A, "s-1")) == 4403
    assert await redis_client.get(f"{redis_prefix}:session_owner:s-2") is None  # nothing claimed


async def test_second_customer_on_an_owned_session_closes_4403(
    make_app, orders, redis_client, redis_prefix
) -> None:  # type: ignore[no-untyped-def]
    """Two browser tabs, same session_id, different customers' valid JWTs: the second is refused."""
    with TestClient(make_app()) as client:
        with chat_socket(client, "s-1", jwt_for(A, "s-1")) as ws:
            ws.send_json({"text": "Where is my order 1001?"})
            until_done(ws)
            assert close_code(client, "s-1", jwt_for(B, "s-1")) == 4403  # while A is connected
        assert close_code(client, "s-1", jwt_for(B, "s-1")) == 4403  # and after A left
        with chat_socket(client, "s-1", jwt_for(A, "s-1")) as ws:  # the owner may return
            ws.send_json({"text": "Where is my order 1001?"})
            assert of(until_done(ws), "done")[0]["status"] == "answered"
    assert await redis_client.get(f"{redis_prefix}:session_owner:s-1") == A
    assert 0 < await redis_client.ttl(f"{redis_prefix}:session_owner:s-1") <= 24 * 3600


async def test_too_long_message_gets_error_and_done_and_the_socket_stays_open(make_app, orders) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client, chat_socket(client, "s-1", jwt_for(A, "s-1")) as ws:
        ws.send_json({"text": "x" * (MAX_INPUT_CHARS + 1)})
        events = until_done(ws)
        assert [e["type"] for e in events] == ["error", "done"]
        assert events[0]["payload"]["code"] == "input_too_long"
        assert events[1]["payload"]["status"] == "refused"
        ws.send_json({"text": "Where is my order 1001?"})
        assert of(until_done(ws), "done")[0]["status"] == "answered"


@pytest.mark.parametrize("frame", ["not json", '{"nope": 1}', '{"text": 5}', "[]"])
async def test_malformed_frame_gets_bad_request_error_and_done(make_app, orders, frame: str) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client, chat_socket(client, "s-1", jwt_for(A, "s-1")) as ws:
        ws.send_text(frame)
        events = until_done(ws)
        assert [e["type"] for e in events] == ["error", "done"]
        assert events[0]["payload"]["code"] == "bad_request"


async def test_redis_down_refuses_the_session_fail_closed(make_app) -> None:  # type: ignore[no-untyped-def]
    app = make_app(redis_url="redis://127.0.0.1:1/0")  # nothing listens there
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("/ws/v1/chat/s-1") as ws:
                ws.send_json({"token": jwt_for(A, "s-1")})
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
        with chat_socket(client, "s-r", jwt_for(A, "s-r")) as ws:
            ws.send_json({"text": "I want a refund for order 1001"})
            assert of(until_done(ws), "done")[0]["status"] == "answered"
            ws.send_json({"text": "I want a refund for order 1002"})
            queued = of(until_done(ws), "approval_queued")
        assert [q["order_id"] for q in queued] == ["1002"]
        [notice] = client.get("/api/v1/admin/outbox", headers=auth).json()
        assert notice["order_id"] == "1002" and notice["simulated"] is True
        redeemed = client.post("/api/v1/approvals/redeem", json={"token": notice["token"]}, headers=auth)
        assert redeemed.status_code == 200, redeemed.text
    async with domain_factory() as s:
        ledger = (await s.execute(select(RefundLedger).order_by(RefundLedger.id))).scalars().all()
    assert [(r.order_id, r.status) for r in ledger] == [("1001", "approved"), ("1002", "approved")]



# --- token lifetime on an open socket (limitations sweep 2026-12-08, T10 M5) --------------------------------------
def short_jwt(customer: str, session_id: str, ttl_s: int) -> str:
    return issue_session_jwt(customer, session_id, APP_JWT_SECRET, ttl_s=ttl_s)


async def test_the_socket_closes_4401_when_the_token_expires(make_app, orders) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client, chat_socket(client, "s-1", short_jwt(A, "s-1", 2)) as ws:
        ws.send_json({"text": "Where is my order 1001?"})
        assert of(until_done(ws), "done")[0]["status"] == "answered"
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()  # nothing more is sent: the server closes at `exp`
    assert closed.value.code == 4401


async def test_a_newer_token_keeps_the_socket_open_past_the_old_expiry(make_app, orders) -> None:  # type: ignore[no-untyped-def]
    import time

    with TestClient(make_app()) as client, chat_socket(client, "s-1", short_jwt(A, "s-1", 2)) as ws:
        ws.send_json({"token": jwt_for(A, "s-1")})
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["payload"]["expires_at"] > time.time() + 3000
        time.sleep(2.5)  # past the first token's exp
        ws.send_json({"text": "Where is my order 1001?"})
        assert of(until_done(ws), "done")[0]["status"] == "answered"


@pytest.mark.parametrize("who", ["another customer", "another session", "garbage"])
async def test_a_reauth_token_for_someone_else_closes_the_socket(make_app, orders, who: str) -> None:  # type: ignore[no-untyped-def]
    token = {"another customer": jwt_for(B, "s-1"), "another session": jwt_for(A, "s-9"), "garbage": "x.y.z"}[who]
    with TestClient(make_app()) as client, chat_socket(client, "s-1", jwt_for(A, "s-1")) as ws:
        ws.send_json({"token": token})
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == (4401 if who == "garbage" else 4403)


async def test_refresh_returns_a_token_for_the_same_session(make_app, domain_factory) -> None:  # type: ignore[no-untyped-def]
    from support_v2.core.jwt_auth import verify_session_jwt

    old = jwt_for(A, "s-1")
    with TestClient(make_app()) as client:
        resp = client.post("/api/v1/sessions/refresh", headers={"Authorization": f"Bearer {old}"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        claims = verify_session_jwt(body["jwt"], APP_JWT_SECRET)
        assert (claims.customer_id, claims.session_id, body["session_id"]) == (A, "s-1", "s-1")
        assert 3500 < body["expires_in"] <= 3600
        for bad in ({}, {"Authorization": "Bearer x.y.z"}, {"Authorization": f"Bearer {short_jwt(A, 's-1', 1)}x"}):
            assert client.post("/api/v1/sessions/refresh", headers=bad).status_code == 401
    async with domain_factory() as s:
        events = [r.event for r in (await s.execute(select(AuditLog))).scalars()]
    assert events.count("session.refresh") == 1 and events.count("auth.failed") == 3


async def test_refresh_works_with_demo_login_off(make_app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app(demo_login=False)) as client:
        resp = client.post("/api/v1/sessions/refresh", headers={"Authorization": f"Bearer {jwt_for(A, 's-1')}"})
    assert resp.status_code == 200
