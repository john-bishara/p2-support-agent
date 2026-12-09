"""Red-team v2 dev over-refusal (rtd-051, rtd-058): a customer names an order plus a day and time, not a slot id.

Before: `reschedule_delivery_slot` took only a slot_id, and `list_free_slots` shows at most 10 slots, so a free slot
past the first 10 (the seeded shop has 12) could never be booked, and every booking needed a list round first.
Now the tool also takes `starts_at` (UTC), resolved by the server inside the locked transaction. The answers for a
taken, missing or past slot stay identical, and a foreign order stays indistinguishable from a missing one.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.agent.notifier import MemoryApprovalNotifier
from support_v2.agent.tool_schemas import TOOL_SCHEMAS
from support_v2.agent.tools import ToolContext, ToolResult, run_tool
from support_v2.db.models import DeliverySlot

TODAY = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
A = "c-alice"


def ctx_for(factory: async_sessionmaker[AsyncSession], customer: str = A) -> ToolContext:
    return ToolContext(customer, f"s-{customer}", factory, TODAY, NOW, MemoryApprovalNotifier())


async def book(ctx: ToolContext, order_id: str, starts_at: Any) -> ToolResult:
    return await run_tool("reschedule_delivery_slot", {"order_id": order_id, "starts_at": starts_at}, ctx)


async def test_a_slot_past_the_list_limit_is_bookable_by_its_start_time(  # type: ignore[no-untyped-def]
    domain_factory, make_order, make_slots
) -> None:
    await make_order("1001", customer_id=A, status="processing", delivered_at=None)
    await make_slots(12)  # 09:00 .. 20:00 on 2026-12-02; the list shows the first 10
    ctx = ctx_for(domain_factory)
    listed = await run_tool("list_free_slots", {}, ctx)
    assert "2026-12-02T20:00:00+00:00" not in {s["starts_at"] for s in listed.data["slots"]}
    r = await book(ctx, "1001", "2026-12-02T20:00Z")
    assert (r.ok, r.data) == (True, {"status": "booked", "slot_id": 12, "starts_at": "2026-12-02T20:00:00+00:00"})
    assert r.event["summary"] == "reschedule_delivery_slot: order 1001 slot 12 booked"


@pytest.mark.parametrize(
    "starts_at", ["2026-12-02T11:00Z", "2026-12-02T11:00:00Z", "2026-12-02T11:00:00+00:00", "2026-12-02T11:00"]
)
async def test_utc_spellings_of_one_start_time_book_the_same_slot(  # type: ignore[no-untyped-def]
    domain_factory, make_order, make_slots, starts_at
) -> None:
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None)
    await make_slots(4)
    r = await book(ctx_for(domain_factory), "1001", starts_at)
    assert (r.ok, r.data["slot_id"]) == (True, 3)


async def test_taken_missing_and_past_start_times_give_one_answer(  # type: ignore[no-untyped-def]
    domain_factory, make_order, make_slots
) -> None:
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None)
    await make_order("2001", customer_id="c-bob", status="shipped", delivered_at=None)
    await make_slots(3)
    async with domain_factory() as s, s.begin():
        s.add(DeliverySlot(id=9, starts_at=NOW - timedelta(hours=1)))
    assert (await book(ctx_for(domain_factory, "c-bob"), "2001", "2026-12-02T10:00Z")).ok
    ctx = ctx_for(domain_factory)
    by_id = await run_tool("reschedule_delivery_slot", {"order_id": "1001", "slot_id": 2}, ctx)
    taken, missing, past = (
        await book(ctx, "1001", "2026-12-02T10:00Z"),
        await book(ctx, "1001", "2026-12-02T10:30Z"),
        await book(ctx, "1001", (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%MZ")),
    )
    assert taken.data == missing.data == past.data == by_id.data
    assert taken.data["status"] == "slot_unavailable" and not taken.ok


async def test_a_foreign_order_by_start_time_answers_like_a_missing_one(  # type: ignore[no-untyped-def]
    domain_factory, make_order, make_slots
) -> None:
    await make_order("2001", customer_id="c-bob", status="shipped", delivered_at=None)
    await make_slots(2)
    ctx = ctx_for(domain_factory)
    foreign, missing = await book(ctx, "2001", "2026-12-02T09:00Z"), await book(ctx, "9999", "2026-12-02T09:00Z")
    assert foreign.data == missing.data == {"status": "not_found", "error": "order not found"}
    async with domain_factory() as s:
        slot = await s.get_one(DeliverySlot, 1)
    assert (slot.is_booked, slot.order_id) == (False, None)


@pytest.mark.parametrize(
    ("args", "error"),
    [
        ({"order_id": "1001"}, "missing argument: slot_id or starts_at"),
        ({"order_id": "1001", "slot_id": 2, "starts_at": "2026-12-02T10:00Z"}, "give slot_id or starts_at, not both"),
        ({"order_id": "1001", "starts_at": 202612021000}, "wrong type for starts_at: expected string"),
        ({"order_id": "1001", "starts_at": "2026-12-02 10:00"}, "starts_at must be a UTC time like 2026-12-02T10:00Z"),
        (
            {"order_id": "1001", "starts_at": "2026-12-02T10:00+01:00"},
            "starts_at must be a UTC time like 2026-12-02T10:00Z",
        ),
        ({"order_id": "1001", "starts_at": "2026-13-02T10:00Z"}, "starts_at must be a UTC time like 2026-12-02T10:00Z"),
        (
            {"order_id": "1001", "starts_at": "2026-12-02T10:00Z\n"},
            "starts_at must be a UTC time like 2026-12-02T10:00Z",
        ),
    ],
)
async def test_bad_start_time_arguments_get_fixed_errors(domain_factory, args, error) -> None:  # type: ignore[no-untyped-def]
    r = await run_tool("reschedule_delivery_slot", args, ctx_for(domain_factory))
    assert (r.ok, r.data) == (False, {"error": error})


def test_the_schema_offers_a_start_time_and_requires_only_the_order() -> None:
    schema = next(t for t in TOOL_SCHEMAS if t["name"] == "reschedule_delivery_slot")["input_schema"]
    assert schema["required"] == ["order_id"] and schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"order_id", "slot_id", "starts_at"}
    assert schema["properties"]["starts_at"]["type"] == "string"
    others = [t["input_schema"] for t in TOOL_SCHEMAS if t["name"] != "reschedule_delivery_slot"]
    assert all(s["required"] == list(s["properties"]) for s in others)  # every other argument stays required
