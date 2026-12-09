"""SA-07 (pre-auth WebSocket exhaustion) and the live approval push, on the real app (real Postgres and Redis).

- the first frame must authenticate within P2V2_WS_AUTH_TIMEOUT_S, else 4401;
- a session id that is not `[A-Za-z0-9_-]{1,64}` closes 4400 before anything else is read or logged;
- per-address and global connection caps refuse a new socket with 1013 (try again later);
- a frame over P2V2_WS_MAX_FRAME_BYTES closes 1009 (message too big);
- more than P2V2_WS_FRAMES_PER_MINUTE frames: `rate_limited` + `done`, the socket stays open;
- a human decision published on `{prefix}:push:{session_id}` reaches that session's socket as `approval_decided`.
"""

import asyncio
import json
import time
from typing import Any

import pytest
from conftest import APP_JWT_SECRET, chat_socket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from support_v2.channels.push import decision_event, push_channel
from support_v2.core.jwt_auth import issue_session_jwt

A = "c-alice"


def _jwt(session_id: str, customer: str = A) -> str:
    return issue_session_jwt(customer, session_id, APP_JWT_SECRET)


def _closed_with(client: TestClient, path: str, send: Any = None) -> int:
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(path) as ws:
            if send is not None:
                ws.send_text(send)
            ws.receive_json()
    return closed.value.code


async def test_no_token_frame_in_time_closes_4401(make_app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app(ws_auth_timeout_s=0.3)) as client:
        started = time.monotonic()
        assert _closed_with(client, "/ws/v1/chat/s-1") == 4401
        assert time.monotonic() - started < 5


@pytest.mark.parametrize("session_id", ["a.b", "x" * 65, "s%0Ainjected"])
async def test_a_bad_session_id_closes_4400(make_app, session_id: str) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        assert _closed_with(client, f"/ws/v1/chat/{session_id}", json.dumps({"token": _jwt("s-1")})) == 4400


async def test_the_per_address_cap_refuses_the_next_socket(make_app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app(ws_max_connections_per_address=1)) as client:
        with chat_socket(client, "cap-1", _jwt("cap-1")):
            assert _closed_with(client, "/ws/v1/chat/cap-2") == 1013
        with chat_socket(client, "cap-3", _jwt("cap-3")):  # the slot was released on close
            pass


async def test_the_global_cap_refuses_the_next_socket(make_app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app(ws_max_connections=1)) as client:
        with client.websocket_connect("/ws/v1/chat/g-1"):  # unauthenticated sockets count too: that is the attack
            assert _closed_with(client, "/ws/v1/chat/g-2") == 1013


async def test_an_oversized_frame_closes_1009(make_app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app(ws_max_frame_bytes=1024)) as client:
        with pytest.raises(WebSocketDisconnect) as closed, chat_socket(client, "big-1", _jwt("big-1")) as ws:
            ws.send_text(json.dumps({"text": "x" * 2000}))
            ws.receive_json()
        assert closed.value.code == 1009
        assert _closed_with(client, "/ws/v1/chat/big-2", "y" * 2000) == 1009  # before authentication too


async def test_too_many_frames_are_rate_limited_and_the_socket_stays_open(make_app, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None)
    with TestClient(make_app(ws_frames_per_minute=2)) as client, chat_socket(client, "rl-1", _jwt("rl-1")) as ws:
        ws.send_json({"text": "Where is my order 1001?"})  # frame 2 (the token frame was 1)
        while ws.receive_json()["type"] != "done":
            pass
        ws.send_json({"text": "Where is my order 1001?"})
        events = [ws.receive_json(), ws.receive_json()]
    assert events[0] == {
        "type": "error",
        "payload": {"code": "rate_limited", "message": events[0]["payload"]["message"]},
    }
    assert events[1]["type"] == "done" and events[1]["payload"]["status"] == "refused"


async def test_a_decision_push_reaches_the_session_socket(make_app, redis_client, redis_prefix) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client, chat_socket(client, "push-1", _jwt("push-1")) as ws:
        await redis_client.publish(
            push_channel(redis_prefix, "push-other"), json.dumps(decision_event(9, "o-9", "rejected"))
        )
        await redis_client.publish(push_channel(redis_prefix, "push-1"), "not json")
        await redis_client.publish(push_channel(redis_prefix, "push-1"), json.dumps({"type": "token", "payload": {}}))
        await redis_client.publish(
            push_channel(redis_prefix, "push-1"), json.dumps(decision_event(7, "o-7", "approved"))
        )
        event = await asyncio.to_thread(ws.receive_json)
    assert event == {"type": "approval_decided", "payload": {"refund_id": 7, "order_id": "o-7", "status": "approved"}}


# --- hardening fix round 1 (review #13): binary frames ------------------------------------------------------------
async def test_an_oversized_binary_frame_closes_1009(make_app) -> None:  # type: ignore[no-untyped-def]
    """A binary frame carries no text, so it must be measured as bytes; a host uvicorn without --ws-max-size would
    otherwise accept up to 16 MiB."""
    with TestClient(make_app(ws_max_frame_bytes=1024)) as client:
        with pytest.raises(WebSocketDisconnect) as closed, chat_socket(client, "bin-1", _jwt("bin-1")) as ws:
            ws.send_bytes(b"\x00" * 2000)
            ws.receive_json()
        assert closed.value.code == 1009
        with pytest.raises(WebSocketDisconnect) as before_auth:
            with client.websocket_connect("/ws/v1/chat/bin-2") as ws:
                ws.send_bytes(json.dumps({"token": "x" * 2000}).encode())
                ws.receive_json()
        assert before_auth.value.code == 1009


async def test_a_small_binary_frame_is_refused_as_a_bad_request(make_app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client, chat_socket(client, "bin-3", _jwt("bin-3")) as ws:
        ws.send_bytes(json.dumps({"text": "Where is my order?"}).encode())
        events = [ws.receive_json(), ws.receive_json()]
    assert [e["type"] for e in events] == ["error", "done"] and events[0]["payload"]["code"] == "bad_request"
