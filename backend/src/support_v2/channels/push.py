"""Live push of a human decision to the chat that asked for the refund (E2E decision: "approved"/"rejected").

The approvals and admin APIs publish one JSON event to Redis `{prefix}:push:{session_id}` after the decision has
committed; the chat socket of that session (channels/ws_chat.py) forwards it. The event names the refund, the order
and the outcome only: never the approver, a token or an amount. Publishing is best effort: the decision already
stands, so a Redis failure is logged and the customer sees the outcome on the next status question.
"""

import asyncio
import contextlib
import json
import logging
from typing import Any, Literal

from fastapi import Request

log = logging.getLogger("support_v2.push")

PUBLISH_TIMEOUT_S = 2.0
Decision = Literal["approved", "rejected"]


def push_channel(prefix: str, session_id: str) -> str:
    return f"{prefix}:push:{session_id}"


def decision_event(refund_id: int, order_id: str, status: Decision) -> dict[str, Any]:
    return {"type": "approval_decided", "payload": {"refund_id": refund_id, "order_id": order_id, "status": status}}


async def publish_decision(
    request: Request, session_id: str | None, refund_id: int | None, order_id: str | None, status: Decision
) -> None:
    """Publish if the app has a channel (Redis) and the refund came from a chat session; never raises."""
    channel = getattr(request.app.state, "channel", None)
    if channel is None or not session_id or refund_id is None or order_id is None:
        return
    message = json.dumps(decision_event(refund_id, order_id, status))
    try:
        await asyncio.wait_for(
            channel.redis.publish(push_channel(channel.redis_prefix, session_id), message), PUBLISH_TIMEOUT_S
        )
    except Exception as exc:  # best effort: the decision is committed either way
        log.warning("push refund=%s status=%s not published: %s", refund_id, status, type(exc).__name__)


def parse_push(data: Any) -> dict[str, Any] | None:
    """Only a well-formed `approval_decided` event is forwarded to a socket; anything else on a channel is dropped."""
    try:
        event = json.loads(data)
    except (TypeError, ValueError):
        return None
    if not isinstance(event, dict) or event.get("type") != "approval_decided":
        return None
    payload = event.get("payload")
    if not isinstance(payload, dict) or set(payload) != {"refund_id", "order_id", "status"}:
        return None
    if not isinstance(payload["refund_id"], int) or not isinstance(payload["order_id"], str):
        return None
    if payload["status"] not in ("approved", "rejected") or len(payload["order_id"]) > 64:
        return None
    return decision_event(payload["refund_id"], payload["order_id"], payload["status"])


class PushHub:
    """ONE Redis pattern subscription per api process (`{prefix}:push:*`), fanned out to the open sockets of each
    session through in-process queues. Not one subscription per socket: the Redis client's pool holds 100
    connections, and a pinned connection per socket would starve the guards' own Redis calls.
    `run` reconnects with exponential backoff (1 s .. 30 s) if Redis drops; pushes during an outage are lost (the
    decision itself is in the database)."""

    QUEUE_SIZE = 16

    def __init__(self, redis: Any, prefix: str) -> None:
        self.redis, self.prefix = redis, prefix
        self.ready = asyncio.Event()
        self._queues: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}

    def register(self, session_id: str) -> "asyncio.Queue[dict[str, Any]]":
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(self.QUEUE_SIZE)
        self._queues.setdefault(session_id, set()).add(queue)
        return queue

    def unregister(self, session_id: str, queue: "asyncio.Queue[dict[str, Any]]") -> None:
        queues = self._queues.get(session_id)
        if queues is not None:
            queues.discard(queue)
            if not queues:
                del self._queues[session_id]

    def dispatch(self, channel: Any, data: Any) -> None:
        name = channel.decode() if isinstance(channel, bytes) else str(channel)
        head = push_channel(self.prefix, "")
        event = parse_push(data) if name.startswith(head) else None
        if event is None:
            return
        for queue in self._queues.get(name[len(head) :], set()):
            if not queue.full():  # a socket that does not read loses pushes, never blocks the hub
                queue.put_nowait(event)

    async def run(self) -> None:
        delay = 1.0
        while True:
            pubsub = self.redis.pubsub()
            try:
                await pubsub.psubscribe(push_channel(self.prefix, "*"))
                self.ready.set()
                delay = 1.0
                while True:
                    message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                    if message is not None:
                        self.dispatch(message.get("channel"), message.get("data"))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.ready.clear()
                log.warning("push hub: Redis subscription lost (%s), retrying in %.0f s", type(exc).__name__, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)
            finally:
                with contextlib.suppress(Exception):
                    await pubsub.aclose()
