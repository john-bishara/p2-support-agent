"""WebSocket chat: `WS /ws/v1/chat/{session_id}?token=<jwt>`.

Handshake: accept, then verify (closing after accept lets a browser see the code; a close before accept becomes an
HTTP 403 and the code is lost):
- 4401: token missing, malformed, forged or expired;
- 4403: the token was issued for another session, or the session already belongs to another customer
  (Redis `{prefix}:session_owner:{session_id}`, SET NX on first connect, 24 h TTL);
- 1011 after an `error` event: Redis is unavailable, so ownership cannot be checked (fail closed).
Frames: the client sends `{"text": "..."}`; the server answers with the graph's events, always ending in `done`.
A malformed or oversized frame gets `error` + `done` and the socket stays open.
"""

import json
import logging
import re
from typing import Any

import redis.asyncio as aioredis
from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from support_v2.agent.replies import error_text
from support_v2.channels.turns import ChannelDeps, run_channel_turn
from support_v2.core.jwt_auth import MAX_TTL_S, AuthError, SessionClaims, verify_session_jwt
from support_v2.core.limits import MAX_INPUT_CHARS, InputTooLongError, check_input_length
from support_v2.core.redis_guard import GuardrailUnavailable, guarded

router = APIRouter()
log = logging.getLogger("support_v2.ws")

CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_UNAVAILABLE = 1011
OWNER_TTL_S = MAX_TTL_S  # a session token lives at most a day
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_FRAME_CHARS = 4 * MAX_INPUT_CHARS + 256  # JSON escaping can grow the text; anything larger is refused unread


def owner_key(prefix: str, session_id: str) -> str:
    return f"{prefix}:session_owner:{session_id}"


async def claim_session(redis: aioredis.Redis, prefix: str, session_id: str, customer_id: str) -> bool:
    """True if `customer_id` owns the session (first claim wins). Raises GuardrailUnavailable if Redis is down."""
    key = owner_key(prefix, session_id)
    if await guarded(redis.set(key, customer_id, nx=True, ex=OWNER_TTL_S), "session ownership"):
        return True
    owner = await guarded(redis.get(key), "session ownership")
    return bool(owner == customer_id)


def _event(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"type": kind, "payload": payload}


def _refusal(code: str, status: str) -> list[dict[str, Any]]:
    done = {"status": status, "cost_usd": 0.0, "cache_hit": False, "source": "guardrail"}
    return [_event("error", {"code": code, "message": error_text(code)}), _event("done", done)]


def _verify(token: str | None, secret: str) -> SessionClaims | None:
    if not token:
        return None
    try:
        return verify_session_jwt(token, secret)
    except AuthError:
        return None


def parse_frame(raw: str | None) -> str | None:
    """The `text` of a `{"text": "..."}` frame, or None for anything else."""
    if raw is None or len(raw) > MAX_FRAME_CHARS:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    text = data.get("text") if isinstance(data, dict) else None
    return text if isinstance(text, str) and text.strip() else None


@router.websocket("/ws/v1/chat/{session_id}")
async def chat(websocket: WebSocket, session_id: str, token: str | None = None) -> None:
    deps: ChannelDeps = websocket.app.state.channel
    await websocket.accept()
    claims = _verify(token, deps.settings.jwt_secret)
    if claims is None:
        await websocket.close(CLOSE_UNAUTHORIZED, "invalid or missing token")
        return
    if claims.session_id != session_id or not SESSION_ID.fullmatch(session_id):
        log.info("ws refused: token not issued for this session")
        await websocket.close(CLOSE_FORBIDDEN, "token not valid for this session")
        return
    try:
        owned = await claim_session(deps.redis, deps.redis_prefix, session_id, claims.customer_id)
    except GuardrailUnavailable:
        log.error("ws session=%s refused: session ownership unavailable (Redis)", session_id)
        await websocket.send_json(_refusal("guardrail_unavailable", "error")[0])
        await websocket.close(CLOSE_UNAVAILABLE, "service unavailable")
        return
    if not owned:
        log.warning("ws session=%s refused: owned by another customer", session_id)
        await websocket.close(CLOSE_FORBIDDEN, "session belongs to another customer")
        return
    try:
        await _serve(websocket, deps, claims)
    except WebSocketDisconnect:
        log.info("ws session=%s closed by the client", session_id)


async def _serve(websocket: WebSocket, deps: ChannelDeps, claims: SessionClaims) -> None:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        text = parse_frame(message.get("text"))
        if text is None:
            await _send_all(websocket, _refusal("bad_request", "refused"))
            continue
        try:
            check_input_length(text)  # also checked in the graph; refused here before any work
        except InputTooLongError:
            await _send_all(websocket, _refusal("input_too_long", "refused"))
            continue
        await run_channel_turn(deps, "ws", claims.customer_id, claims.session_id, text, send=websocket.send_json)


async def _send_all(websocket: WebSocket, events: list[dict[str, Any]]) -> None:
    for event in events:
        await websocket.send_json(event)
