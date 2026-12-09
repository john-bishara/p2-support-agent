"""WebSocket chat: `WS /ws/v1/chat/{session_id}`. The session JWT never travels in the URL.

Limits (SA-07): before accept, a per-address and a global cap on open sockets (1013 when full; in-process, one api
replica). After accept, a session id that is not `[A-Za-z0-9_-]{1,64}` closes 4400 before anything is read or logged;
any frame over P2V2_WS_MAX_FRAME_BYTES closes 1009; more than P2V2_WS_FRAMES_PER_MINUTE frames get `rate_limited`.

Handshake: accept, then the FIRST frame must be `{"token": "<jwt>"}` within P2V2_WS_AUTH_TIMEOUT_S (closing after
accept lets a browser see the code; a close before accept becomes an HTTP 403 and the code is lost). The token must
also be the session's current one (SA-15, core/session_store.py: a refreshed-away or logged-out token is 4401;
checked again before every turn, so an open socket closes with 4401 at its next turn after a logout). Then:
- 4401: no token frame in time, or the token is malformed, forged or expired;
- 4403: the token was issued for another session, or the session already belongs to another customer
  (Redis `{prefix}:session_owner:{session_id}`, SET NX on first connect, 24 h TTL);
- 1011 after an `error` event: Redis is unavailable, so ownership cannot be checked (fail closed);
- otherwise the server sends `ready` (`{"expires_at": <unix s>}`): only now is the chat open.
Frames: `{"text": "..."}` runs one turn and the server answers with the graph's events, always ending in `done`.
`{"token": "<newer jwt>"}` re-authenticates the open socket (same session and customer, else 4403; invalid -> 4401)
and is answered with a new `ready`. When the current token expires and no newer one arrived, the server closes with
4401 ("token expired"); a turn that is running finishes first. A malformed frame gets `error` + `done` and the socket
stays open.
Live push: the process's PushHub (channels/push.py, one Redis subscription) hands this socket each well-formed
`approval_decided` event published on `{prefix}:push:{session_id}` when a human approves or rejects its refund.
"""

import asyncio
import contextlib
import json
import logging
import re
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import redis.asyncio as aioredis
from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from support_v2.agent.replies import error_text
from support_v2.channels.push import PushHub
from support_v2.channels.turns import ChannelDeps, run_channel_turn
from support_v2.core import session_store
from support_v2.core.jwt_auth import MAX_TTL_S, AuthError, SessionClaims, verify_session_jwt
from support_v2.core.limits import MAX_INPUT_CHARS, InputTooLongError, check_input_length
from support_v2.core.redis_guard import GuardrailUnavailable, guarded

router = APIRouter()
log = logging.getLogger("support_v2.ws")

CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_UNAVAILABLE = 1011
CLOSE_BAD_SESSION = 4400  # the path's session id is not [A-Za-z0-9_-]{1,64}
CLOSE_TOO_BIG = 1009  # a frame over P2V2_WS_MAX_FRAME_BYTES
CLOSE_TRY_AGAIN = 1013  # a connection cap is reached (refused before accept)
PUSH_READY_TIMEOUT_S = 2.0
OWNER_TTL_S = MAX_TTL_S  # a session token lives at most a day
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_FRAME_CHARS = 4 * MAX_INPUT_CHARS + 256  # JSON escaping can grow the text; anything larger is refused unread
MAX_TOKEN_CHARS = 2048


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


async def _first_token(websocket: WebSocket, deps: ChannelDeps, limits: "FrameLimits") -> str | None:
    try:
        message = await asyncio.wait_for(websocket.receive(), timeout=deps.settings.ws_auth_timeout_s)
    except TimeoutError:
        return None
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", 1000))
    if limits.too_big(message):
        raise FrameTooBig
    limits.count()
    return parse_token_frame(message.get("text"))


class FrameTooBig(Exception):
    """A frame over P2V2_WS_MAX_FRAME_BYTES: the socket closes 1009."""


class FrameLimits:
    """Per socket: the frame size cap and a sliding one-minute frame count (SA-07)."""

    def __init__(self, max_bytes: int, per_minute: int) -> None:
        self.max_bytes, self.per_minute = max_bytes, per_minute
        self.stamps: deque[float] = deque()

    def too_big(self, message: Mapping[str, Any]) -> bool:
        """Text frames in UTF-8 bytes; binary frames too (review #13), so the cap never rests on --ws-max-size."""
        raw, data = message.get("text"), message.get("bytes")
        size = len(raw.encode("utf-8", "surrogatepass")) if raw is not None else len(data or b"")
        return size > self.max_bytes

    def count(self) -> bool:
        """Record one frame; False if the socket is over its per-minute rate."""
        now = time.monotonic()
        while self.stamps and now - self.stamps[0] >= 60.0:
            self.stamps.popleft()
        self.stamps.append(now)
        return len(self.stamps) <= self.per_minute


class ConnectionGate:
    """In-process caps on open sockets (SA-07): per client address and in total. Checked before accept, so an
    unauthenticated flood holds no more than the cap. One api process: compose runs one replica."""

    def __init__(self, per_address: int, total: int) -> None:
        self.per_address, self.total = per_address, total
        self.by_address: Counter[str] = Counter()

    def acquire(self, address: str) -> bool:
        if self.by_address[address] >= self.per_address or sum(self.by_address.values()) >= self.total:
            return False
        self.by_address[address] += 1
        return True

    def release(self, address: str) -> None:
        self.by_address[address] -= 1
        if self.by_address[address] <= 0:
            del self.by_address[address]


def _gate(websocket: WebSocket, settings: Any) -> ConnectionGate:
    state = websocket.app.state
    if getattr(state, "ws_gate", None) is None:
        state.ws_gate = ConnectionGate(settings.ws_max_connections_per_address, settings.ws_max_connections)
    gate: ConnectionGate = state.ws_gate
    return gate


@router.websocket("/ws/v1/chat/{session_id}")
async def chat(websocket: WebSocket, session_id: str) -> None:
    deps: ChannelDeps = websocket.app.state.channel
    gate = _gate(websocket, deps.settings)
    address = websocket.client.host if websocket.client else "unknown"
    if not gate.acquire(address):
        log.warning("ws refused: connection cap reached")
        await websocket.close(CLOSE_TRY_AGAIN, "too many connections")
        return
    try:
        await websocket.accept()
        if not SESSION_ID.fullmatch(session_id):  # before anything else: the raw path id is never logged (SA-06)
            await websocket.close(CLOSE_BAD_SESSION, "invalid session id")
            return
        limits = FrameLimits(deps.settings.ws_max_frame_bytes, deps.settings.ws_frames_per_minute)
        await _authenticate_and_serve(websocket, deps, session_id, limits)
    except WebSocketDisconnect:
        log.info("ws session=%s closed by the client", session_id if SESSION_ID.fullmatch(session_id) else "-")
    except FrameTooBig:
        log.info("ws closed: frame over %d bytes", deps.settings.ws_max_frame_bytes)
        await _close_quietly(websocket, CLOSE_TOO_BIG, "frame too big")
    finally:
        gate.release(address)


async def _close_quietly(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code, reason)
    except RuntimeError:  # already closed
        pass


async def _verify_current(token: str | None, deps: ChannelDeps) -> SessionClaims | None:
    """A valid session JWT whose jti is still the session's current one (SA-15). Raises GuardrailUnavailable."""
    claims = _verify(token, deps.settings.jwt_secret)
    if claims is None or not await session_store.is_current(deps.redis, deps.redis_prefix, claims):
        return None
    return claims


async def _unavailable(websocket: WebSocket, session_id: str) -> None:
    log.error("ws session=%s refused: Redis unavailable", session_id)
    await websocket.send_json(_refusal("guardrail_unavailable", "error")[0])
    await websocket.close(CLOSE_UNAVAILABLE, "service unavailable")


async def _authenticate_and_serve(
    websocket: WebSocket, deps: ChannelDeps, session_id: str, limits: FrameLimits
) -> None:
    try:
        claims = await _verify_current(await _first_token(websocket, deps, limits), deps)
        if claims is None:
            await websocket.close(CLOSE_UNAUTHORIZED, "invalid or missing token")
            return
        if claims.session_id != session_id:
            log.info("ws refused: token not issued for this session")
            await websocket.close(CLOSE_FORBIDDEN, "token not valid for this session")
            return
        owned = await claim_session(deps.redis, deps.redis_prefix, session_id, claims.customer_id)
    except GuardrailUnavailable:
        await _unavailable(websocket, session_id)
        return
    if not owned:
        log.warning("ws session=%s refused: owned by another customer", session_id)
        await websocket.close(CLOSE_FORBIDDEN, "session belongs to another customer")
        return
    lock = asyncio.Lock()

    async def send(event: dict[str, Any]) -> None:
        async with lock:  # the turn and the push share one socket
            await websocket.send_json(event)

    hub: PushHub | None = getattr(websocket.app.state, "push_hub", None)
    queue = hub.register(session_id) if hub is not None else None
    auth = SocketAuth(claims)
    pusher = None
    if queue is not None:
        pusher = asyncio.create_task(_forward_pushes(queue, send, websocket, deps, auth, lock))
    try:
        if hub is not None:
            with contextlib.suppress(TimeoutError):  # best effort: the chat works without the live push
                await asyncio.wait_for(hub.ready.wait(), PUSH_READY_TIMEOUT_S)
        await send(_event("ready", {"expires_at": claims.expires_at}))
        await _serve(websocket, deps, auth, limits, send)
    finally:
        if pusher is not None:
            pusher.cancel()
            with contextlib.suppress(BaseException):
                await pusher
        if hub is not None and queue is not None:
            hub.unregister(session_id, queue)


@dataclass
class SocketAuth:
    """The socket's current claims: a reauth frame replaces them; the push task reads the same object."""

    claims: SessionClaims


async def _forward_pushes(
    queue: "asyncio.Queue[dict[str, Any]]",
    send: Callable[[dict[str, Any]], Awaitable[None]],
    websocket: WebSocket,
    deps: ChannelDeps,
    auth: SocketAuth,
    lock: asyncio.Lock,
) -> None:
    """Forward this session's `approval_decided` events (channels/push.py PushHub) to the socket. Each one only
    while the socket's token is still current (re-review Minor 2): an idle socket of a logged-out session closes.
    The check, and the close it may do, run under the turn's send `lock` (re-review 2, Minor 2), so a logout never
    closes the socket in the middle of a turn's send."""
    while True:
        event = await queue.get()
        async with lock:
            current = await _still_current(websocket, deps, auth.claims)
        if not current:
            return
        await send(event)


async def _serve(
    websocket: WebSocket,
    deps: ChannelDeps,
    auth: SocketAuth,
    limits: FrameLimits,
    send: Callable[[dict[str, Any]], Awaitable[None]],
) -> None:
    claims = auth.claims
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
        if limits.too_big(message):
            raise FrameTooBig
        raw = message.get("text")  # a binary frame has none: refused below as a bad request
        if not limits.count():
            await _send_all(send, _refusal("rate_limited", "refused"))
            continue
        if (token := parse_token_frame(raw)) is not None:
            renewed = await _reauthenticate(websocket, deps, claims, token, send)
            if renewed is None:
                return
            claims = auth.claims = renewed
            continue
        text = parse_frame(raw)
        if text is None:
            await _send_all(send, _refusal("bad_request", "refused"))
            continue
        try:
            check_input_length(text)  # also checked in the graph; refused here before any work
        except InputTooLongError:
            await _send_all(send, _refusal("input_too_long", "refused"))
            continue
        if not await _still_current(websocket, deps, claims):
            return
        await run_channel_turn(deps, "ws", claims.customer_id, claims.session_id, text, send=send)


async def _still_current(websocket: WebSocket, deps: ChannelDeps, claims: SessionClaims) -> bool:
    """Before every turn and push (review I2): a logged-out session, or a token refreshed away more than the grace
    period ago (session_store.ROTATION_GRACE_S), stops this socket too (4401)."""
    try:
        current = await session_store.is_current_or_previous(deps.redis, deps.redis_prefix, claims)
    except GuardrailUnavailable:
        await _unavailable(websocket, claims.session_id)
        return False
    if not current:
        log.info("ws session=%s closed: token retired or session revoked", claims.session_id)
        await websocket.close(CLOSE_UNAUTHORIZED, "session revoked")
    return current


async def _reauthenticate(
    websocket: WebSocket,
    deps: ChannelDeps,
    claims: SessionClaims,
    token: str,
    send: Callable[[dict[str, Any]], Awaitable[None]],
) -> SessionClaims | None:
    """A newer token for the SAME session and customer extends the socket's life; anything else closes it."""
    try:
        renewed = await _verify_current(token, deps)
    except GuardrailUnavailable:
        await _unavailable(websocket, claims.session_id)
        return None
    if renewed is None:
        await websocket.close(CLOSE_UNAUTHORIZED, "invalid or expired token")
        return None
    if (renewed.session_id, renewed.customer_id) != (claims.session_id, claims.customer_id):
        log.warning("ws session=%s refused: re-auth token for another session or customer", claims.session_id)
        await websocket.close(CLOSE_FORBIDDEN, "token not valid for this session")
        return None
    await send(_event("ready", {"expires_at": renewed.expires_at}))
    return renewed


async def _send_all(send: Callable[[dict[str, Any]], Awaitable[None]], events: list[dict[str, Any]]) -> None:
    for event in events:
        await send(event)
