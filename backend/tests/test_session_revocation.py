"""SA-15: session JWTs carry `aud` ("p2v2-session") and a `jti`. The current jti of each session is kept in Redis
(`{prefix}:session_jti:{session_id}`): a refresh rotates it, so the token it replaced stops working (refresh and
WebSocket alike), and `POST /api/v1/sessions/logout` revokes the session. Real app, Postgres and Redis."""

import time
from typing import Any

import jwt
import pytest
from conftest import APP_JWT_SECRET
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from support_v2.core.jwt_auth import AUDIENCE, AuthError, issue_session_jwt, verify_session_jwt

A = "c-test-1"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _ws_code(client: TestClient, session_id: str, token: str) -> int | str:
    try:
        with client.websocket_connect(f"/ws/v1/chat/{session_id}") as ws:
            ws.send_json({"token": token})
            return str(ws.receive_json()["type"])
    except WebSocketDisconnect as closed:
        return closed.code


def test_session_tokens_carry_aud_and_jti() -> None:
    token = issue_session_jwt(A, "s-1", APP_JWT_SECRET)
    claims = jwt.decode(token, APP_JWT_SECRET, algorithms=["HS256"], audience=AUDIENCE)
    assert claims["aud"] == AUDIENCE and len(claims["jti"]) >= 16
    assert verify_session_jwt(token, APP_JWT_SECRET).jti == claims["jti"]


def test_a_token_without_aud_or_jti_is_refused() -> None:
    now = int(time.time())
    base = {"iss": "p2v2", "sub": A, "sid": "s-1", "iat": now, "exp": now + 60}
    for claims in (
        base | {"jti": "j" * 22},
        base | {"aud": AUDIENCE},
        base | {"aud": "p2v2-approver", "jti": "j" * 22},
    ):
        with pytest.raises(AuthError):
            verify_session_jwt(jwt.encode(claims, APP_JWT_SECRET, algorithm="HS256"), APP_JWT_SECRET)


async def test_a_refresh_retires_the_token_it_replaced(make_app: Any, make_order: Any) -> None:
    await make_order("1001", A)
    with TestClient(make_app()) as client:
        login = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()
        first, sid = login["jwt"], login["session_id"]
        second = client.post("/api/v1/sessions/refresh", headers=_bearer(first)).json()["jwt"]
        assert client.post("/api/v1/sessions/refresh", headers=_bearer(first)).status_code == 401
        assert _ws_code(client, sid, first) == 4401
        assert _ws_code(client, sid, second) == "ready"


async def test_logout_revokes_the_session(make_app: Any, make_order: Any) -> None:
    await make_order("1001", A)
    with TestClient(make_app()) as client:
        login = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()
        token, sid = login["jwt"], login["session_id"]
        assert client.post("/api/v1/sessions/logout", headers=_bearer(token)).status_code == 204
        assert _ws_code(client, sid, token) == 4401
        assert client.post("/api/v1/sessions/refresh", headers=_bearer(token)).status_code == 401
        assert client.post("/api/v1/sessions/logout", headers=_bearer("junk")).status_code == 401


async def test_a_logout_closes_nothing_else(make_app: Any, make_order: Any) -> None:
    await make_order("1001", A)
    with TestClient(make_app()) as client:
        one = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()
        two = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()
        client.post("/api/v1/sessions/logout", headers=_bearer(one["jwt"]))
        assert _ws_code(client, two["session_id"], two["jwt"]) == "ready"


async def test_a_logout_closes_an_open_socket_at_its_next_turn(make_app: Any, make_order: Any) -> None:
    """Review I2: the jti is checked before every turn, not only at authentication, so the socket of a logged-out
    (or refreshed-away) token cannot keep running turns until `exp`."""
    await make_order("1001", A)
    with TestClient(make_app()) as client:
        login = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()
        token, sid = login["jwt"], login["session_id"]
        with client.websocket_connect(f"/ws/v1/chat/{sid}") as ws:
            ws.send_json({"token": token})
            assert ws.receive_json()["type"] == "ready"
            assert client.post("/api/v1/sessions/logout", headers=_bearer(token)).status_code == 204
            ws.send_json({"text": "Where is my order 1001?"})
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    assert ws.receive_json()["type"] != "token", "a turn ran after the logout"
        assert closed.value.code == 4401


async def test_a_refresh_cannot_revive_a_logged_out_session(redis_client: Any, redis_prefix: str) -> None:
    """Review I2 race: a refresh that passed its check before a logout must not overwrite the revocation. Rotation is
    a compare-and-set on the old jti; a revoked session stays revoked."""
    from support_v2.core import session_store

    old = verify_session_jwt(issue_session_jwt(A, "s-race", APP_JWT_SECRET), APP_JWT_SECRET)
    new = verify_session_jwt(issue_session_jwt(A, "s-race", APP_JWT_SECRET), APP_JWT_SECRET)
    await session_store.remember(redis_client, redis_prefix, old)
    await session_store.revoke(redis_client, redis_prefix, "s-race")  # the logout lands between check and rotate
    assert await session_store.rotate(redis_client, redis_prefix, old, new) is False
    assert await redis_client.get(session_store.jti_key(redis_prefix, "s-race")) == session_store.REVOKED
    assert not await session_store.is_current(redis_client, redis_prefix, new)


async def test_rotation_needs_the_current_jti(redis_client: Any, redis_prefix: str) -> None:
    from support_v2.core import session_store

    first = verify_session_jwt(issue_session_jwt(A, "s-rot", APP_JWT_SECRET), APP_JWT_SECRET)
    second = verify_session_jwt(issue_session_jwt(A, "s-rot", APP_JWT_SECRET), APP_JWT_SECRET)
    third = verify_session_jwt(issue_session_jwt(A, "s-rot", APP_JWT_SECRET), APP_JWT_SECRET)
    await session_store.remember(redis_client, redis_prefix, first)
    assert await session_store.rotate(redis_client, redis_prefix, first, second) is True
    assert await session_store.rotate(redis_client, redis_prefix, first, third) is False  # first was retired
    assert await session_store.is_current(redis_client, redis_prefix, second)


# --- hardening fix round 2 (re-review Minor 1, 2, 6) --------------------------------------------------------------
async def _audit_rows(factory: Any, event: str) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from support_v2.db.models import AuditLog

    async with factory() as s:
        return list((await s.execute(select(AuditLog.detail).where(AuditLog.event == event))).scalars())


def _until_done_or_closed(ws: Any) -> list[str]:
    kinds = []
    while (kind := ws.receive_json()["type"]) != "done":
        kinds.append(kind)
    return [*kinds, kind]


async def test_a_message_sent_while_a_refresh_is_in_flight_still_gets_its_turn(make_app: Any, make_order: Any) -> None:
    """The frontend refreshes over HTTP and only then sends the new token on the socket. A message sent in that gap
    must not close the chat: the socket's previous token is honoured for a short grace period."""
    await make_order("1001", A)
    with TestClient(make_app()) as client:
        login = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()
        token, sid = login["jwt"], login["session_id"]
        with client.websocket_connect(f"/ws/v1/chat/{sid}") as ws:
            ws.send_json({"token": token})
            assert ws.receive_json()["type"] == "ready"
            assert client.post("/api/v1/sessions/refresh", headers=_bearer(token)).status_code == 200
            ws.send_json({"text": "Where is my order 1001?"})
            assert _until_done_or_closed(ws)[-1] == "done"
        assert _ws_code(client, sid, token) == 4401  # a NEW socket never gets the grace


async def test_the_grace_covers_only_the_previous_token_and_ends_at_logout(
    redis_client: Any, redis_prefix: str
) -> None:
    from support_v2.core import session_store

    first, second, third = (
        verify_session_jwt(issue_session_jwt(A, "s-grace", APP_JWT_SECRET), APP_JWT_SECRET) for _ in range(3)
    )
    await session_store.remember(redis_client, redis_prefix, first)
    assert await session_store.rotate(redis_client, redis_prefix, first, second)
    assert not await session_store.is_current(redis_client, redis_prefix, first)  # strict check: retired
    assert await session_store.is_current_or_previous(redis_client, redis_prefix, first)  # open socket: grace
    ttl = await redis_client.ttl(session_store.jti_key(redis_prefix, "s-grace") + ":prev")
    assert 0 < ttl <= session_store.ROTATION_GRACE_S
    assert await session_store.rotate(redis_client, redis_prefix, second, third)
    assert not await session_store.is_current_or_previous(redis_client, redis_prefix, first)  # one step back only
    await session_store.revoke(redis_client, redis_prefix, "s-grace")
    for claims in (second, third):
        assert not await session_store.is_current_or_previous(redis_client, redis_prefix, claims)


async def test_a_logout_right_after_a_refresh_still_closes_the_socket(make_app: Any, make_order: Any) -> None:
    await make_order("1001", A)
    with TestClient(make_app()) as client:
        login = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()
        token, sid = login["jwt"], login["session_id"]
        with client.websocket_connect(f"/ws/v1/chat/{sid}") as ws:
            ws.send_json({"token": token})
            assert ws.receive_json()["type"] == "ready"
            new = client.post("/api/v1/sessions/refresh", headers=_bearer(token)).json()["jwt"]
            assert client.post("/api/v1/sessions/logout", headers=_bearer(new)).status_code == 204
            ws.send_json({"text": "Where is my order 1001?"})
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    assert ws.receive_json()["type"] != "token", "a turn ran after the logout"
        assert closed.value.code == 4401


async def test_an_idle_logged_out_socket_gets_no_push(
    make_app: Any, make_order: Any, redis_client: Any, redis_prefix: str
) -> None:
    """Re-review Minor 2: an approval decision for the session must not reach a socket whose session was logged out,
    even when no turn re-checks it."""
    import asyncio
    import json

    from support_v2.channels.push import decision_event, push_channel

    await make_order("1001", A)
    with TestClient(make_app()) as client:
        login = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()
        token, sid = login["jwt"], login["session_id"]
        with client.websocket_connect(f"/ws/v1/chat/{sid}") as ws:
            ws.send_json({"token": token})
            assert ws.receive_json()["type"] == "ready"
            assert client.post("/api/v1/sessions/logout", headers=_bearer(token)).status_code == 204
            decision = json.dumps(decision_event(7, "1001", "approved"))
            await redis_client.publish(push_channel(redis_prefix, sid), decision)
            with pytest.raises(WebSocketDisconnect) as closed:
                event = await asyncio.to_thread(ws.receive_json)
                pytest.fail(f"a push reached a logged-out socket: {event}")
        assert closed.value.code == 4401


async def test_a_refresh_is_audited_after_its_rotation_and_a_refused_one_on_its_own(
    make_app: Any, make_order: Any, domain_factory: Any, monkeypatch: Any
) -> None:
    from support_v2.core import session_store

    await make_order("1001", A)
    with TestClient(make_app()) as client:
        token = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()["jwt"]
        assert client.post("/api/v1/sessions/refresh", headers=_bearer(token)).status_code == 200

        async def lost_race(*_: Any) -> bool:  # a logout landed between the check and the rotation
            return False

        monkeypatch.setattr(session_store, "rotate", lost_race)
        other = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()["jwt"]
        assert client.post("/api/v1/sessions/refresh", headers=_bearer(other)).status_code == 401
    rows = await _audit_rows(domain_factory, "session.refresh")
    assert sorted(r["result"] for r in rows) == ["refused", "rotated"]


async def test_a_refresh_whose_audit_fails_leaves_the_old_token_usable(
    make_app: Any, make_order: Any, monkeypatch: Any
) -> None:
    """The rotation happened, the audit row could not be written: 503, and the rotation is undone, so the client's
    retry with the token it still holds succeeds."""
    from support_v2.api.v1 import sessions
    from support_v2.domain.tx import DatabaseBusyError

    real = sessions.run_in_transaction
    await make_order("1001", A)
    with TestClient(make_app()) as client:
        token = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()["jwt"]

        async def broken(*_: Any) -> None:
            raise DatabaseBusyError("audit failed")

        monkeypatch.setattr(sessions, "run_in_transaction", broken)
        assert client.post("/api/v1/sessions/refresh", headers=_bearer(token)).status_code == 503
        monkeypatch.setattr(sessions, "run_in_transaction", real)
        assert client.post("/api/v1/sessions/refresh", headers=_bearer(token)).status_code == 200


async def test_the_push_task_closes_a_revoked_socket_only_under_the_send_lock(monkeypatch: Any) -> None:
    """Re-review 2, Minor 2: a logout landing while a turn streams must not close the socket in the middle of the
    turn's send; the push task waits for the send lock the turn holds, then closes."""
    import asyncio
    from types import SimpleNamespace

    from support_v2.channels import ws_chat
    from support_v2.core import session_store

    async def revoked(*_: Any) -> bool:
        return False

    monkeypatch.setattr(session_store, "is_current_or_previous", revoked)
    lock = asyncio.Lock()
    closed_while_locked: list[bool] = []

    class Socket:
        async def close(self, code: int, reason: str) -> None:
            closed_while_locked.append(lock.locked() and not owner_released.is_set())

    owner_released = asyncio.Event()
    sent: list[dict[str, Any]] = []

    async def send(event: dict[str, Any]) -> None:
        async with lock:
            sent.append(event)

    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    claims = verify_session_jwt(issue_session_jwt(A, "s-1", APP_JWT_SECRET), APP_JWT_SECRET)
    deps = SimpleNamespace(redis=None, redis_prefix="p")
    await lock.acquire()  # a turn's send is in progress
    pusher = asyncio.create_task(
        ws_chat._forward_pushes(queue, send, Socket(), deps, ws_chat.SocketAuth(claims), lock)  # type: ignore[arg-type]
    )
    await queue.put({"type": "approval_decided", "payload": {}})
    for _ in range(20):
        await asyncio.sleep(0)
    assert closed_while_locked == []  # still waiting for the turn's send
    owner_released.set()
    lock.release()
    await asyncio.wait_for(pusher, 5)
    assert closed_while_locked == [False] and sent == []
