"""The agent's tools. Who they act for comes ONLY from the server-side ToolContext, never from the model (IDOR defence).

`run_tool` validates the model's arguments against the schema (extra keys such as `customer_id` are refused), runs the
tool for `ctx.customer_id`, and returns `ToolResult(ok, data, event)`: `data` goes back to the model, `event` is the
WebSocket `tool_result` payload. Neither ever holds an e-mail, a phone number or an approval token. A foreign order
and a missing order give the identical result. Model mistakes and busy/unknown DB outcomes never raise.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.agent.notifier import ApprovalNotifier, format_eur
from support_v2.agent.tool_schemas import TOOL_NAMES, TOOL_SCHEMAS, parse_starts_at, validate_args
from support_v2.core.pii_masker import mask_text
from support_v2.db.models import DeliverySlot, Order
from support_v2.domain import booking_service, refund_service
from support_v2.domain.refund_rules import OrderView, evaluate_refund
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError, SessionFactory, run_in_transaction

__all__ = ["TOOL_NAMES", "TOOL_SCHEMAS", "ToolContext", "ToolResult", "run_tool"]

log = logging.getLogger("support_v2.tools")

MAX_SESSION_ID = 64  # messages.session_id; the refund key "<session>:<order>" must fit String(128)
FREE_SLOT_LIMIT = 10
BUSY = "busy, try again"
OUTCOME_UNKNOWN = "outcome unknown: a person will check"
_EXISTING = (refund_service.DUPLICATE_KEY, refund_service.ALREADY_EXISTS)
UNAVAILABLE = "temporarily unavailable"
SLOT_UNAVAILABLE = "slot_unavailable"
# Taken, missing and past slots share one answer, so a caller cannot probe which slots other people booked.
# A miss re-offers the real free slots (dev recheck rtd-058: the model sent a day that was not listed); taken and
# missing slots stay indistinguishable, since neither is in the free list.
_OFFER = (
    "that slot is not available; book the one of free_slots the customer asked for, or call list_free_slots to offer"
)
_BOOKING_ERRORS = {
    "not_reschedulable": ("not_reschedulable", "this order can no longer be rescheduled"),
    "already_booked": (SLOT_UNAVAILABLE, _OFFER),
    "slot_not_found": (SLOT_UNAVAILABLE, _OFFER),
}


@dataclass(frozen=True)
class ToolContext:
    """Server-side facts for one chat turn (the LangGraph runtime context). The model never sees or sets these."""

    customer_id: str
    session_id: str
    session_factory: SessionFactory
    today: date
    now: datetime
    notifier: ApprovalNotifier

    def __post_init__(self) -> None:
        if not self.customer_id:
            raise ValueError("customer_id is required")
        if not 0 < len(self.session_id) <= MAX_SESSION_ID:
            raise ValueError(f"session_id must have 1..{MAX_SESSION_ID} characters")
        if self.now.tzinfo is None:
            raise ValueError("now must be timezone-aware (UTC)")


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    data: dict[str, Any]
    event: dict[str, Any]


@dataclass(frozen=True)
class _Outcome:
    data: dict[str, Any]
    summary: str
    needs_human: bool = False


Handler = Callable[[dict[str, Any], ToolContext], Awaitable[_Outcome]]


async def run_tool(name: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    """Run one tool call from the model for `ctx.customer_id`. Never raises for bad arguments or busy/unknown DB."""
    error = validate_args(name, args)
    if error is not None:
        return _finish(name if name in TOOL_NAMES else "unknown", _Outcome({"error": error}, f"rejected: {error}"), ctx)
    try:
        outcome = await _HANDLERS[name](args, ctx)
    except DatabaseBusyError:
        outcome = _Outcome({"error": BUSY}, "database busy")
    except OutcomeUnknownError:  # never retried here: the write may have committed
        outcome = _Outcome({"error": OUTCOME_UNKNOWN}, "outcome unknown", needs_human=True)
    except (DBAPIError, OSError) as exc:  # DB down, connect timeout... the type only, never the exception text
        log.error("tool %s session=%s failed: %s", name, ctx.session_id, type(exc).__name__)
        outcome = _Outcome({"error": UNAVAILABLE}, "temporarily unavailable", needs_human=True)
    return _finish(name, outcome, ctx)


def _finish(tool: str, outcome: _Outcome, ctx: ToolContext) -> ToolResult:
    ok = "error" not in outcome.data
    summary = mask_text(f"{tool}: {outcome.summary}", []).text
    log.info("tool %s session=%s ok=%s needs_human=%s %s", tool, ctx.session_id, ok, outcome.needs_human, summary)
    event = {"tool": tool, "ok": ok, "needs_human": outcome.needs_human, "summary": summary}
    return ToolResult(ok, outcome.data, event)


def _not_found(action: bool = False) -> _Outcome:
    """Identical for a missing order and someone else's order; no order id, so the two cannot be told apart."""
    data = {"status": "not_found", "error": "order not found"} if action else {"error": "order not found"}
    return _Outcome(data, "order not found")


async def _owned_order(ctx: ToolContext, order_id: str) -> OrderView | None:
    """Ownership is part of the WHERE clause. Returns a plain snapshot, so nothing lazy-loads after the session."""
    stmt = select(Order).where(Order.id == order_id, Order.customer_id == ctx.customer_id)

    async def load(session: AsyncSession) -> OrderView | None:
        order: Order | None = await _scalar(session, stmt)
        return None if order is None else refund_service.order_view(order)

    return await run_in_transaction(ctx.session_factory, load)


async def _scalar(session: AsyncSession, stmt: Any) -> Any:
    return (await session.execute(stmt)).scalar_one_or_none()


async def _owned_amount(ctx: ToolContext, order_id: str) -> int | None:
    order = await _owned_order(ctx, order_id)
    return None if order is None else order.amount_cents


async def _lookup_order(args: dict[str, Any], ctx: ToolContext) -> _Outcome:
    order_id = args["order_id"]
    order = await _owned_order(ctx, order_id)
    if order is None:
        return _not_found()
    # Only after ownership is confirmed. Slot times are UTC.
    stmt = select(DeliverySlot.id, DeliverySlot.starts_at).where(DeliverySlot.order_id == order.order_id).limit(1)
    rows = await run_in_transaction(ctx.session_factory, lambda s: _all(s, stmt))
    data = {
        "order_id": order.order_id,
        "status": order.status,
        "amount": format_eur(order.amount_cents),
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
        "delivery_slot": {"slot_id": rows[0][0], "starts_at": rows[0][1].isoformat()} if rows else None,
    }
    if order.note:  # customer-written: the graph hands it to the model only inside an untrusted-data block
        data["note"] = order.note
    return _Outcome(data, f"order {order.order_id} is {order.status}")


async def _evaluate_refund(args: dict[str, Any], ctx: ToolContext) -> _Outcome:
    order = await _owned_order(ctx, args["order_id"])
    if order is None:
        return _not_found()
    decision = evaluate_refund(order, ctx.today)
    data = {
        "order_id": order.order_id,
        "kind": decision.kind,
        "reason": decision.reason,
        "amount": format_eur(decision.amount_cents),
        "note": "check only: no refund was requested",
    }
    return _Outcome(data, f"order {order.order_id} refund check: {decision.kind}")


async def _request_refund(args: dict[str, Any], ctx: ToolContext) -> _Outcome:
    order_id = args["order_id"]
    # Read the amount BEFORE the write: after the commit, nothing may fail before the token reaches the notifier.
    amount = await _owned_amount(ctx, order_id)
    if amount is None:
        return _not_found(action=True)
    key = f"{ctx.session_id}:{order_id}"  # repeated calls in one chat session dedupe on this key
    # `today` (business date) drives the refund rules; the token is stamped on REAL UTC time (now=None), so its
    # 15-minute life never depends on P2V2_REFERENCE_DATE.
    out = await refund_service.request_refund(ctx.session_factory, ctx.customer_id, order_id, key, ctx.today)
    if out.status == "not_found":
        return _not_found(action=True)
    if out.reason in _EXISTING:
        return _already_exists(out, order_id, amount)
    if out.status == "refused":
        data = {"status": "refused", "new_refund_created": False, "reason": out.reason}
        return _Outcome(data, f"order {order_id} refund refused")
    created = {
        "status": out.status,
        "new_refund_created": True,
        "refund_id": out.ledger_id,
        "amount": format_eur(amount),
    }
    if out.status == "approved":
        return _Outcome({**created, "message": "Refund recorded."}, f"order {order_id} refund approved")
    return await _queue_for_approval(out, order_id, amount, created, ctx)


_EXISTING_MESSAGE = "A refund for this order was already requested earlier."
_EXISTING_MESSAGES = {  # the existing row's status, from the DB: a waiting refund must not sound like none exists
    "pending_approval": "A refund for this order was already requested and is waiting for approval by a team member;"
    " it is not approved yet.",
    "approved": "A refund for this order was already recorded.",
}


def _already_exists(out: refund_service.RefundOutcome, order_id: str, amount: int) -> _Outcome:
    data = {
        "status": "already_exists",
        "new_refund_created": False,
        "refund_id": out.ledger_id,
        "existing_refund_status": out.status,
        "amount": format_eur(amount),
        "message": _EXISTING_MESSAGES.get(out.status, _EXISTING_MESSAGE) + " No new refund was created.",
    }
    return _Outcome(data, f"order {order_id} refund already exists ({out.status})")


async def _queue_for_approval(
    out: refund_service.RefundOutcome, order_id: str, amount: int, created: dict[str, Any], ctx: ToolContext
) -> _Outcome:
    """Pending: the token goes ONLY to the notifier. If that fails, the refund waits and a person is flagged."""
    summary = f"order {order_id} refund pending approval"
    waiting = "A person must approve this refund before it is paid; it is not approved yet."
    try:
        if out.ledger_id is None or out.approval_token is None:
            raise RuntimeError("pending refund without ledger id or token")
        await ctx.notifier.notify(out.ledger_id, order_id, amount, out.approval_token)
    except Exception as exc:  # the type only: the message might quote the token
        log.error("approval notice for refund %s failed: %s", out.ledger_id, type(exc).__name__)
        message = waiting + " The approval request could not be sent; a person will check."
        return _Outcome({**created, "message": message}, summary + "; notice failed", needs_human=True)
    return _Outcome({**created, "message": waiting}, summary)


async def _list_free_slots(args: dict[str, Any], ctx: ToolContext) -> _Outcome:
    stmt = (
        select(DeliverySlot.id, DeliverySlot.starts_at)
        .where(DeliverySlot.is_booked.is_(False), DeliverySlot.starts_at > ctx.now)
        .order_by(DeliverySlot.starts_at, DeliverySlot.id)
        .limit(FREE_SLOT_LIMIT)
    )
    rows = await run_in_transaction(ctx.session_factory, lambda s: _all(s, stmt))
    slots = [{"slot_id": slot_id, "starts_at": starts_at.isoformat()} for slot_id, starts_at in rows]
    return _Outcome({"slots": slots}, f"{len(slots)} free slots")


async def _all(session: AsyncSession, stmt: Any) -> list[Any]:
    return list((await session.execute(stmt)).all())


async def _reschedule(args: dict[str, Any], ctx: ToolContext) -> _Outcome:
    """By slot_id or by starts_at (UTC; validated, so it parses). Both give the same answers (one locked path)."""
    order_id, factory = args["order_id"], ctx.session_factory
    if "starts_at" in args:
        asked = parse_starts_at(args["starts_at"])
        assert asked is not None  # validate_args accepted it
        result = await booking_service.reschedule_to_start(factory, ctx.customer_id, order_id, asked, now=ctx.now)
    else:
        result = await booking_service.reschedule_delivery_slot(
            factory, ctx.customer_id, order_id, args["slot_id"], now=ctx.now
        )
    if result.reason == "not_found":
        return _not_found(action=True)
    if not result.ok or result.slot_id is None:
        status, error = _BOOKING_ERRORS.get(result.reason, (SLOT_UNAVAILABLE, "slot could not be booked"))
        data: dict[str, Any] = {"status": status, "error": error}
        if status == SLOT_UNAVAILABLE:
            data["free_slots"] = (await _list_free_slots({}, ctx)).data["slots"]
        return _Outcome(data, f"order {order_id} not rescheduled ({status})")
    slot_id = result.slot_id
    # A read after the commit is safe here: rebooking the same slot is idempotent ("unchanged").
    stmt = select(DeliverySlot.starts_at).where(DeliverySlot.id == slot_id)
    starts_at: datetime = await run_in_transaction(ctx.session_factory, lambda s: _scalar(s, stmt))
    data = {"status": result.reason, "slot_id": slot_id, "starts_at": starts_at.isoformat()}
    return _Outcome(data, f"order {order_id} slot {slot_id} {result.reason}")


_HANDLERS: dict[str, Handler] = {
    "lookup_order": _lookup_order,
    "evaluate_refund": _evaluate_refund,
    "request_refund": _request_refund,
    "list_free_slots": _list_free_slots,
    "reschedule_delivery_slot": _reschedule,
}
