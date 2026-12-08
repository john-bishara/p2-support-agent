"""WebSocket chat: `WS /ws/v1/chat/{session_id}`. The session JWT never travels in the URL.

Handshake: accept, then the FIRST frame must be `{"token": "<jwt>"}` within AUTH_TIMEOUT_S (closing after accept lets
a browser see the code; a close before accept becomes an HTTP 403 and the code is lost). Then:
- 4401: no token frame in time, or the token is malformed, forged or expired;
- 4403: the token was issued for another session, or the session already belongs to another customer
  (Redis `{prefix}:session_owner:{session_id}`, SET NX on first connect, 24 h TTL);
- 1011 after an `error` event: Redis is unavailable, so ownership cannot be checked (fail closed);
- otherwise the server sends `ready` (`{"expires_at": <unix s>}`): only now is the chat open.
Frames: `{"text": "..."}` runs one turn and the server answers with the graph's events, always ending in `done`.
`{"token": "<newer jwt>"}` re-authenticates the open socket (same session and customer, else 4403; invalid -> 4401)
and is answered with a new `ready`. When the current token expires and no newer one arrived, the server closes with
4401 ("token expired"); a turn that is running finishes first. A malformed or oversized frame gets `error` + `done`
and the socket stays open.
"""

import asyncio
import json
import logging
import re
import time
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
MAX_TOKEN_CHARS = 2048
AUTH_TIMEOUT_S = 10.0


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


def _json_object(raw: str | None) -> dict[str, Any] | None:
    if raw is None or len(raw) > MAX_FRAME_CHARS:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def parse_frame(raw: str | None) -> str | None:
    """The `text` of a `{"text": "..."}` frame, or None for anything else."""
    data = _json_object(raw)
    text = data.get("text") if data is not None else None
    return text if isinstance(text, str) and text.strip() else None


def parse_token_frame(raw: str | None) -> str | None:
    """The `token` of a `{"token": "..."}` frame, or None for anything else."""
    data = _json_object(raw)
    token = data.get("token") if data is not None else None
    return token if isinstance(token, str) and 0 < len(token) <= MAX_TOKEN_CHARS else None


async def _first_token(websocket: WebSocket) -> str | None:
    try:
        message = await asyncio.wait_for(websocket.receive(), timeout=AUTH_TIMEOUT_S)
    except TimeoutError:
        return None
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000))
    return parse_token_frame(message.get("text"))


@router.websocket("/ws/v1/chat/{session_id}")
async def chat(websocket: WebSocket, session_id: str) -> None:
    deps: ChannelDeps = websocket.app.state.channel
    await websocket.accept()
    try:
        await _authenticate_and_serve(websocket, deps, session_id)
    except WebSocketDisconnect:
        log.info("ws session=%s closed by the client", session_id)


async def _authenticate_and_serve(websocket: WebSocket, deps: ChannelDeps, session_id: str) -> None:
    claims = _verify(await _first_token(websocket), deps.settings.jwt_secret)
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
    await websocket.send_json(_event("ready", {"expires_at": claims.expires_at}))
    await _serve(websocket, deps, claims)


async def _serve(websocket: WebSocket, deps: ChannelDeps, claims: SessionClaims) -> None:
    while True:
        remaining = claims.expires_at - time.time()
        try:
            if remaining <= 0:
                raise TimeoutError
            message = await asyncio.wait_for(websocket.receive(), timeout=remaining)
        except TimeoutError:
            log.info("ws session=%s closed: token expired", claims.session_id)
            await websocket.close(CLOSE_UNAUTHORIZED, "token expired")
            return
        if message["type"] == "websocket.disconnect":
            return
        raw = message.get("text")
        if (token := parse_token_frame(raw)) is not None:
            renewed = await _reauthenticate(websocket, deps, claims, token)
            if renewed is None:
                return
            claims = renewed
            continue
        text = parse_frame(raw)
        if text is None:
            await _send_all(websocket, _refusal("bad_request", "refused"))
            continue
        try:
            check_input_length(text)  # also checked in the graph; refused here before any work
        except InputTooLongError:
            await _send_all(websocket, _refusal("input_too_long", "refused"))
            continue
        await run_channel_turn(deps, "ws", claims.customer_id, claims.session_id, text, send=websocket.send_json)


async def _reauthenticate(
    websocket: WebSocket, deps: ChannelDeps, claims: SessionClaims, token: str
) -> SessionClaims | None:
    """A newer token for the SAME session and customer extends the socket's life; anything else closes it."""
    renewed = _verify(token, deps.settings.jwt_secret)
    if renewed is None:
        await websocket.close(CLOSE_UNAUTHORIZED, "invalid or expired token")
        return None
    if (renewed.session_id, renewed.customer_id) != (claims.session_id, claims.customer_id):
        log.warning("ws session=%s refused: re-auth token for another session or customer", claims.session_id)
        await websocket.close(CLOSE_FORBIDDEN, "token not valid for this session")
        return None
    await websocket.send_json(_event("ready", {"expires_at": renewed.expires_at}))
    return renewed


async def _send_all(websocket: WebSocket, events: list[dict[str, Any]]) -> None:
    for event in events:
        await websocket.send_json(event)
