"""Delivery-slot (re)booking with row locks: two customers can never get the same slot.

Lock order (always the same, so concurrent reschedules cannot deadlock):
order row -> target slot -> the order's previously booked slot(s) by id.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.db.models import DeliverySlot, Order
from support_v2.domain.audit import record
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
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware (UTC)")
    return await run_in_transaction(factory, lambda s: _reschedule(s, customer_id, order_id, slot_id, now))


async def _reschedule(
    session: AsyncSession, customer_id: str, order_id: str, slot_id: int, now: datetime
) -> BookingResult:
    result = await _try_book(session, customer_id, order_id, slot_id, now)
    record(session, "slot.reschedule", order_id=order_id, slot_id=slot_id, result=result.reason)
    return result


async def _try_book(
    session: AsyncSession, customer_id: str, order_id: str, slot_id: int, now: datetime
) -> BookingResult:
    # Missing and foreign orders get the same answer, and a foreign caller never locks someone else's row.
    owned = select(Order.status).where(Order.id == order_id, Order.customer_id == customer_id).with_for_update()
    status = (await session.execute(owned)).scalar_one_or_none()
    if status is None:
        return BookingResult(False, "not_found", None)
    if status not in RESCHEDULABLE_STATUSES:
        return BookingResult(False, "not_reschedulable", None)
    slot = await _locked_slots(session, (DeliverySlot.id == slot_id) & (DeliverySlot.starts_at > now))
    if not slot:
        return BookingResult(False, "slot_not_found", None)
    target = slot[0]
    if target.order_id == order_id:
        return BookingResult(True, "unchanged", slot_id)
    if target.is_booked:  # decided only from the row returned by the locking SELECT
        return BookingResult(False, "already_booked", None)
    for previous in await _locked_slots(session, DeliverySlot.order_id == order_id):
        previous.is_booked, previous.order_id = False, None
    target.is_booked, target.order_id = True, order_id
    return BookingResult(True, "booked", slot_id)


async def _locked_slots(session: AsyncSession, condition: object) -> list[DeliverySlot]:
    stmt = select(DeliverySlot).where(condition).order_by(DeliverySlot.id).with_for_update()  # type: ignore[arg-type]
    return list((await session.execute(stmt.execution_options(populate_existing=True))).scalars().all())
