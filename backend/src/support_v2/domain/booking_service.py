"""Delivery-slot (re)booking with row locks: two customers can never get the same slot.

Lock order (always the same, so concurrent reschedules cannot deadlock):
order row -> target slot -> the order's previously booked slot(s) by id.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.db.models import DeliverySlot, Order
from support_v2.domain.audit import AuditValue, record
from support_v2.domain.tx import SessionFactory, run_in_transaction

# Only orders that are still on their way can get a (new) delivery slot. Fixture statuses: processing, shipped
# (allowed); delivered, returned, cancelled (refused with not_reschedulable).
RESCHEDULABLE_STATUSES = frozenset({"processing", "shipped"})


@dataclass(frozen=True)
class BookingResult:
    ok: bool
    reason: str  # booked | unchanged | not_found | not_reschedulable | slot_not_found | already_booked
    slot_id: int | None


async def reschedule_delivery_slot(
    factory: SessionFactory, customer_id: str, order_id: str, slot_id: int, *, now: datetime
) -> BookingResult:
    """Book `slot_id` for the customer's order in one transaction; free the order's previous slot.

    A slot that starts at or before `now` (timezone-aware) is unavailable and answers slot_not_found.
    """
    return await _run(factory, customer_id, order_id, DeliverySlot.id == slot_id, now, {"slot_id": slot_id})


async def reschedule_to_start(
    factory: SessionFactory, customer_id: str, order_id: str, starts_at: datetime, *, now: datetime
) -> BookingResult:
    """Book the slot that starts at `starts_at` (aware, UTC), like reschedule_delivery_slot: the slot is found inside
    the same locked transaction, so a taken, missing or past start answers exactly like a taken, missing or past id."""
    if starts_at.tzinfo is None:
        raise ValueError("starts_at must be timezone-aware (UTC)")
    asked: dict[str, AuditValue] = {"starts_at": starts_at.isoformat()}
    return await _run(factory, customer_id, order_id, DeliverySlot.starts_at == starts_at, now, asked)


async def _run(
    factory: SessionFactory,
    customer_id: str,
    order_id: str,
    target: ColumnElement[bool],
    now: datetime,
    asked: dict[str, AuditValue],
) -> BookingResult:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware (UTC)")
    return await run_in_transaction(factory, lambda s: _reschedule(s, customer_id, order_id, target, now, asked))


async def _reschedule(
    session: AsyncSession,
    customer_id: str,
    order_id: str,
    target: ColumnElement[bool],
    now: datetime,
    asked: dict[str, AuditValue],
) -> BookingResult:
    result = await _try_book(session, customer_id, order_id, target, now)
    detail: dict[str, AuditValue] = {"slot_id": result.slot_id, **asked}  # the asked id wins: logged as before
    record(session, "slot.reschedule", order_id=order_id, result=result.reason, **detail)
    return result


async def _try_book(
    session: AsyncSession, customer_id: str, order_id: str, target_condition: ColumnElement[bool], now: datetime
) -> BookingResult:
    # Missing and foreign orders get the same answer, and a foreign caller never locks someone else's row.
    owned = select(Order.status).where(Order.id == order_id, Order.customer_id == customer_id).with_for_update()
    status = (await session.execute(owned)).scalar_one_or_none()
    if status is None:
        return BookingResult(False, "not_found", None)
    if status not in RESCHEDULABLE_STATUSES:
        return BookingResult(False, "not_reschedulable", None)
    slot = await _locked_slots(session, target_condition & (DeliverySlot.starts_at > now))
    if not slot:
        return BookingResult(False, "slot_not_found", None)
    target = slot[0]
    if target.order_id == order_id:
        return BookingResult(True, "unchanged", target.id)
    if target.is_booked:  # decided only from the row returned by the locking SELECT
        return BookingResult(False, "already_booked", None)
    for previous in await _locked_slots(session, DeliverySlot.order_id == order_id):
        previous.is_booked, previous.order_id = False, None
    target.is_booked, target.order_id = True, order_id
    return BookingResult(True, "booked", target.id)


async def _locked_slots(session: AsyncSession, condition: object) -> list[DeliverySlot]:
    stmt = select(DeliverySlot).where(condition).order_by(DeliverySlot.id).with_for_update()  # type: ignore[arg-type]
    return list((await session.execute(stmt.execution_options(populate_existing=True))).scalars().all())
