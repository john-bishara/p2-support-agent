"""Run one chat turn and yield its WebSocket events, always ending with exactly one `done`.

The graph runs in its own task and hands events over through a queue. That task opens and closes the Langfuse span
itself (OpenTelemetry context must not cross a `yield`), and whatever happens there, it delivers an `error` (on
failure) and then `done`. If the consumer stops early, the task is cancelled (a running tool call is shielded and
finishes). Spans are exported in the background; call `Tracer.shutdown()` at app shutdown to flush them.
Both sides of the turn are stored in `messages`: masked text only, cache_hit, cost_usd and the trace id. A turn with
a `turn_ref` (a WhatsApp delivery, which the retry worker may run again) UPSERTS its two rows on (turn_ref, role): a
retry replaces the failed attempt's text in place (same ids, so the history order holds) and adds its cost, so the
model never sees one message twice.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import suppress
from decimal import Decimal
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.agent.graph import TurnContext
from support_v2.agent.history import NOT_JUDGED, NOT_STORED, WITHHELD
from support_v2.agent.replies import error_text, mask_reply
from support_v2.core.tracing import Tracer
from support_v2.db.models import Message
from support_v2.domain.tx import run_in_transaction

log = logging.getLogger("support_v2.turn")


def _event(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"type": kind, "payload": payload}


async def run_turn(
    graph: Any, ctx: TurnContext, session_id: str, user_text: str, tracer: Tracer | None = None
) -> AsyncGenerator[dict[str, Any]]:
    if session_id != ctx.tool.session_id:  # a wiring error: refuse the turn, never run it for another session
        log.error("turn refused: session id does not match the turn context")
        yield _event("error", {"code": "session_mismatch", "message": error_text("session_mismatch")})
        yield _event("done", _done_payload({}, failed=True))
        return
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    tracer = tracer or Tracer(None)
    task = asyncio.create_task(_produce(graph, ctx, user_text, tracer, queue))
    try:
        while (item := await queue.get()) is not None:
            yield item
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def failed_turn(code: str) -> AsyncGenerator[dict[str, Any]]:
    """A turn refused before the graph runs: `error` with the fixed text for `code`, then `done` (status error)."""
    yield _event("error", {"code": code, "message": error_text(code)})
    yield _event("done", _done_payload({}, failed=True))


async def _produce(
    graph: Any, ctx: TurnContext, user_text: str, tracer: Tracer, queue: "asyncio.Queue[dict[str, Any] | None]"
) -> None:
    final: dict[str, Any] = {}
    failed = False
    trace_id: str | None = None
    try:
        with tracer.trace(ctx.tool.session_id) as trace:
            trace_id = trace.trace_id
            state = _initial_state(ctx.tool.session_id, user_text)
            async for mode, data in graph.astream(state, context=ctx, stream_mode=["custom", "values"]):
                if mode == "custom":
                    queue.put_nowait(data)
                else:
                    final = data
            trace.update(output=_done_payload(final, failed=False))
    except asyncio.CancelledError:  # client gone: store no (possibly unverified) reply
        failed = True
        raise
    except Exception as exc:  # never leave the client without error + done; the type only in the log
        failed = True
        log.error("turn session=%s failed: %s", ctx.tool.session_id, type(exc).__name__)
        queue.put_nowait(_event("error", {"code": "internal", "message": error_text("internal")}))
    finally:
        await _finish(ctx, final, failed, trace_id, queue)


async def _finish(
    ctx: TurnContext,
    final: dict[str, Any],
    failed: bool,
    trace_id: str | None,
    queue: "asyncio.Queue[dict[str, Any] | None]",
) -> None:
    """Store the turn, then always queue `done` and the end marker (also if storing fails)."""
    done = _done_payload(final, failed)
    try:
        await _store(ctx, final, failed, trace_id)
    except Exception as exc:  # the turn already answered; storing is logged, not shown
        log.error("turn session=%s not stored: %s", ctx.tool.session_id, type(exc).__name__)
    finally:
        log.info("turn session=%s done %s", ctx.tool.session_id, done)
        queue.put_nowait(_event("done", done))
        queue.put_nowait(None)


def _initial_state(session_id: str, user_text: str) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "user_text": user_text,
        "history": [],  # loaded by input_guard, after the rate limit and budget checks
        "events": [],
        "tool_results": [],
        "status": "",
        "source": "",
        "cache_hit": False,
        "cost_usd": 0.0,
        "needs_human": False,
    }


def _done_payload(final: dict[str, Any], failed: bool) -> dict[str, Any]:
    return {
        "status": "error" if failed else (final.get("status") or "error"),
        "cost_usd": round(float(final.get("cost_usd", 0.0)), 6),
        "cache_hit": bool(final.get("cache_hit", False)),
        "source": str(final.get("source") or ""),
    }


# --- persistence ---------------------------------------------------------------------------------------------
async def _store(ctx: TurnContext, final: dict[str, Any], failed: bool, trace_id: str | None) -> None:
    tool = ctx.tool
    user_content = final.get("masked") or NOT_STORED  # raw input is never stored
    if final.get("flagged"):
        user_content = WITHHELD  # a flagged message must not reach the model later through the history
    if final.get("unjudged"):
        user_content = NOT_JUDGED  # the guard could not judge it: withheld too, but not called an injection
    # On a crash the reply may not have passed the verifier yet: store nothing then.
    reply = "" if failed else mask_reply(str(final.get("reply", "")), ctx.customer_names)
    cost = Decimal(str(round(float(final.get("cost_usd", 0.0)), 6)))

    def row(role: str, content: str, cache_hit: bool, cost_usd: Decimal) -> dict[str, Any]:
        return {
            "session_id": tool.session_id,
            "customer_id": tool.customer_id,
            "role": role,
            "content_masked": content,
            "cache_hit": cache_hit,
            "cost_usd": cost_usd,
            "langfuse_trace_id": trace_id,
            "turn_ref": ctx.turn_ref,
        }

    rows = [row("user", user_content, False, Decimal(0)), row("assistant", reply, bool(final.get("cache_hit")), cost)]

    async def write(session: AsyncSession) -> None:
        stmt = insert(Message).values(rows)
        if ctx.turn_ref is not None:
            stmt = stmt.on_conflict_do_update(
                index_elements=[Message.turn_ref, Message.role],
                index_where=Message.turn_ref.is_not(None),
                set_={
                    "content_masked": stmt.excluded.content_masked,
                    "cache_hit": stmt.excluded.cache_hit,
                    "cost_usd": Message.cost_usd + stmt.excluded.cost_usd,  # every attempt's spend stays counted
                    "langfuse_trace_id": stmt.excluded.langfuse_trace_id,
                },
            )
        await session.execute(stmt)

    await run_in_transaction(tool.session_factory, write)
