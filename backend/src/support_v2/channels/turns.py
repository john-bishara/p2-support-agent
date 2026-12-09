"""Shared by every channel: the per-process dependencies, and one chat turn run with its `chat.turn` audit row.

The audit row (what, when, ids, result) feeds GET /api/v1/metrics: status, cache hit, guardrail kinds and tool calls
(counts only, never text), cost and latency. Writing it is best effort: a failed audit write is logged, never shown.
"""

import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.agent.graph import TurnContext
from support_v2.agent.notifier import ApprovalNotifier
from support_v2.agent.tools import ToolContext
from support_v2.agent.turn import failed_turn, run_turn
from support_v2.core.clock import Clock
from support_v2.core.config import Settings
from support_v2.core.tracing import Tracer
from support_v2.db.models import Customer
from support_v2.domain.audit import record
from support_v2.domain.tx import SessionFactory, run_in_transaction

log = logging.getLogger("support_v2.channels")

Send = Callable[[dict[str, Any]], Awaitable[None]]


class NamesUnavailable(RuntimeError):
    """The customer's stored name could not be read, so it could not be masked: the turn must not run (fail closed)."""


@dataclass(frozen=True)
class ChannelDeps:
    """Built once in the app lifespan; shared by the WebSocket, the webhook and the retry worker."""

    settings: Settings
    session_factory: SessionFactory
    redis: aioredis.Redis
    graph: Any
    tracer: Tracer
    notifier: ApprovalNotifier
    clock: Clock
    redis_prefix: str

    def turn_context(
        self,
        customer_id: str,
        session_id: str,
        turn_ref: str | None = None,
        names: tuple[str, ...] = (),
        channel: str = "chat",
    ) -> TurnContext:
        now = self.clock.now()  # business time: date rules and slot checks only (tokens use real UTC)
        tool = ToolContext(customer_id, session_id, self.session_factory, now.date(), now, self.notifier)
        return TurnContext(tool=tool, turn_ref=turn_ref, customer_names=names, channel=channel)


@dataclass
class TurnSummary:
    status: str = "error"
    cache_hit: bool = False
    cost_usd: float = 0.0
    error_code: str | None = None
    parts: list[str] = field(default_factory=list)
    guardrails: Counter[str] = field(default_factory=Counter)
    tools: Counter[str] = field(default_factory=Counter)

    @property
    def reply(self) -> str:
        return "".join(self.parts)

    def feed(self, event: dict[str, Any]) -> None:
        kind, payload = event["type"], event["payload"]
        if kind == "token":
            self.parts.append(str(payload.get("text", "")))
        elif kind == "guardrail_event":
            self.guardrails[str(payload.get("kind"))] += 1
        elif kind == "tool_result":
            self.tools[str(payload.get("tool"))] += 1
        elif kind == "error":
            self.error_code = str(payload.get("code"))
        elif kind == "done":
            self.status = str(payload.get("status"))
            self.cache_hit = bool(payload.get("cache_hit"))
            self.cost_usd = float(payload.get("cost_usd", 0.0))


async def run_channel_turn(
    deps: ChannelDeps,
    channel: str,
    customer_id: str,
    session_id: str,
    text: str,
    send: Send | None = None,
    turn_ref: str | None = None,
) -> TurnSummary:
    """Run one turn and hand each event to `send` (if any). The `chat.turn` audit row is written BEFORE `done` is
    forwarded, so a client that has seen `done` also sees the turn in /api/v1/metrics."""
    summary = TurnSummary()
    started = time.monotonic()
    try:
        names = await customer_names(deps.session_factory, customer_id)
    except NamesUnavailable:  # the internal error, no graph run: WhatsApp's retry worker tries the event again
        stream = failed_turn("internal")
    else:
        source = "whatsapp" if channel == "whatsapp" else "chat"
        ctx = deps.turn_context(customer_id, session_id, turn_ref, names, source)
        stream = run_turn(deps.graph, ctx, session_id, text, deps.tracer)
    # aclosing: if `send` fails (client gone), the generator is closed and run_turn cancels its graph task.
    async with aclosing(stream) as events:
        async for event in events:
            summary.feed(event)
            if event["type"] == "done":
                latency_ms = round((time.monotonic() - started) * 1000)
                await _audit_turn(deps.session_factory, channel, customer_id, session_id, summary, latency_ms)
            if send is not None:
                await send(event)
    return summary


async def customer_names(factory: SessionFactory, customer_id: str) -> tuple[str, ...]:
    """The signed-in customer's stored name (SA-10: masked anywhere in a message). Empty if none is stored. Unreadable
    raises NamesUnavailable: the message would reach the model and the database with the name unmasked."""

    async def read(session: AsyncSession) -> str | None:
        stmt = select(Customer.name).where(Customer.id == customer_id)
        return (await session.execute(stmt)).scalar_one_or_none()

    try:
        name = await run_in_transaction(factory, read)
    except Exception as exc:  # DB down, timeout, busy: the type only, never the text (it may hold parameters)
        log.warning("customer name for the masker not read: %s", type(exc).__name__)
        raise NamesUnavailable("customer name not readable: the message cannot be masked") from exc
    return (name,) if name else ()


async def _audit_turn(
    factory: SessionFactory, channel: str, customer_id: str, session_id: str, summary: TurnSummary, latency_ms: int
) -> None:
    async def write(session: AsyncSession) -> None:
        record(
            session,
            "chat.turn",
            channel=channel,
            customer_id=customer_id,
            session_id=session_id,
            status=summary.status,
            cache_hit=int(summary.cache_hit),
            cost_micro_usd=round(summary.cost_usd * 1_000_000),
            latency_ms=latency_ms,
            guardrails=dict(summary.guardrails),
            tools=dict(summary.tools),
        )

    try:
        await run_in_transaction(factory, write)
    except Exception as exc:  # metrics are best effort; the turn already answered
        log.error("chat.turn audit for session=%s not written: %s", session_id, type(exc).__name__)
