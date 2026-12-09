"""Task 3: slot booking with SELECT ... FOR UPDATE. Real Postgres; each coroutine has its OWN session."""

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.db.models import AuditLog, DeliverySlot
from support_v2.domain.booking_service import reschedule_delivery_slot

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)  # before the synthetic slots (from 2026-12-02 09:00 UTC)


async def _slots(factory: async_sessionmaker[AsyncSession]) -> dict[int, tuple[bool, str | None]]:
    async with factory() as s:
        rows = (await s.execute(select(DeliverySlot))).scalars().all()
    return {r.id: (r.is_booked, r.order_id) for r in rows}


async def test_concurrency_ten_orders_one_slot(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_slots(1)
    orders = [f"o-{i}" for i in range(10)]
    for i, oid in enumerate(orders):
        await make_order(oid, customer_id=f"c-{i}", status="shipped", delivered_at=None)
    results = await asyncio.gather(
        *(reschedule_delivery_slot(domain_factory, f"c-{i}", oid, 1, now=NOW) for i, oid in enumerate(orders))
    )
    assert sum(r.ok for r in results) == 1
    assert sorted(r.reason for r in results if not r.ok) == ["already_booked"] * 9
    winner = orders[next(i for i, r in enumerate(results) if r.ok)]
    assert await _slots(domain_factory) == {1: (True, winner)}


async def test_reschedule_frees_previous_slot(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_slots(3)
    await make_order("o-1", status="shipped", delivered_at=None)
    assert (await reschedule_delivery_slot(domain_factory, "c-test-1", "o-1", 1, now=NOW)).ok
    result = await reschedule_delivery_slot(domain_factory, "c-test-1", "o-1", 3, now=NOW)
    assert (result.ok, result.reason, result.slot_id) == (True, "booked", 3)
    assert await _slots(domain_factory) == {1: (False, None), 2: (False, None), 3: (True, "o-1")}


async def test_refused_reschedule_keeps_old_slot(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_slots(2)
    await make_order("o-1", status="shipped", delivered_at=None)
    await make_order("o-2", customer_id="c-test-2", status="shipped", delivered_at=None)
    assert (await reschedule_delivery_slot(domain_factory, "c-test-1", "o-1", 1, now=NOW)).ok
    assert (await reschedule_delivery_slot(domain_factory, "c-test-2", "o-2", 2, now=NOW)).ok
    result = await reschedule_delivery_slot(domain_factory, "c-test-1", "o-1", 2, now=NOW)
    assert (result.ok, result.reason, result.slot_id) == (False, "already_booked", None)
    assert await _slots(domain_factory) == {1: (True, "o-1"), 2: (True, "o-2")}


async def test_foreign_customer_gets_not_found(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_slots(1)
    await make_order("o-1", customer_id="c-owner", status="shipped", delivered_at=None)
    await make_order("o-2", customer_id="c-other", status="shipped", delivered_at=None)
    foreign = await reschedule_delivery_slot(domain_factory, "c-other", "o-1", 1, now=NOW)
    missing = await reschedule_delivery_slot(domain_factory, "c-other", "o-does-not-exist", 1, now=NOW)
    assert (foreign.ok, foreign.reason, foreign.slot_id) == (False, "not_found", None)
    assert (missing.ok, missing.reason, missing.slot_id) == (foreign.ok, foreign.reason, foreign.slot_id)
    assert await _slots(domain_factory) == {1: (False, None)}


async def test_unknown_slot(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_slots(1)
    await make_order("o-1", status="shipped", delivered_at=None)
    result = await reschedule_delivery_slot(domain_factory, "c-test-1", "o-1", 99, now=NOW)
    assert (result.ok, result.reason) == (False, "slot_not_found")


async def test_every_attempt_is_audited(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_slots(1)
    await make_order("o-1", status="shipped", delivered_at=None)
    await reschedule_delivery_slot(domain_factory, "c-test-1", "o-1", 1, now=NOW)
    await reschedule_delivery_slot(domain_factory, "c-x", "o-1", 1, now=NOW)
    async with domain_factory() as s:
        rows = (await s.execute(select(AuditLog).order_by(AuditLog.id))).scalars().all()
    assert [(r.event, r.detail["result"]) for r in rows] == [
        ("slot.reschedule", "booked"),
        ("slot.reschedule", "not_found"),
    ]
    assert rows[0].detail["order_id"] == "o-1" and rows[0].detail["slot_id"] == 1


async def test_only_undelivered_orders_can_be_rescheduled(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_slots(1)
    for oid, status in [("o-del", "delivered"), ("o-can", "cancelled"), ("o-ret", "returned"), ("o-pro", "processing")]:
        await make_order(oid, status=status, delivered_at=None)
    for oid in ("o-del", "o-can", "o-ret"):
        result = await reschedule_delivery_slot(domain_factory, "c-test-1", oid, 1, now=NOW)
        assert (result.ok, result.reason, result.slot_id) == (False, "not_reschedulable", None)
    assert (await reschedule_delivery_slot(domain_factory, "c-test-1", "o-pro", 1, now=NOW)).ok


async def test_past_slot_is_unavailable_and_untouched(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1", status="shipped", delivered_at=None)
    async with domain_factory() as s, s.begin():
        s.add(DeliverySlot(id=1, starts_at=NOW - timedelta(hours=1)))
        s.add(DeliverySlot(id=2, starts_at=NOW))  # starts exactly now: also unavailable
    for slot_id in (1, 2):
        result = await reschedule_delivery_slot(domain_factory, "c-test-1", "o-1", slot_id, now=NOW)
        assert (result.ok, result.reason) == (False, "slot_not_found")
    assert await _slots(domain_factory) == {1: (False, None), 2: (False, None)}
