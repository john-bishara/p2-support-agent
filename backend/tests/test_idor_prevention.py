"""Task 7: customer_id never comes from the model. Tools only ever see the signed-in customer's own orders."""

import json
import logging
from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.agent.notifier import MemoryApprovalNotifier
from support_v2.agent.tools import TOOL_SCHEMAS, ToolContext, run_tool
from support_v2.db.models import DeliverySlot, RefundLedger

TODAY = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
A, B = "c-alice", "c-bob"
NOT_FOUND = {"error": "order not found"}


def ctx_for(factory: async_sessionmaker[AsyncSession], customer: str, session: str = "s-1") -> ToolContext:
    return ToolContext(customer, session, factory, TODAY, NOW, MemoryApprovalNotifier())


async def _ledger_rows(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as s:
        return (await s.execute(select(func.count()).select_from(RefundLedger))).scalar_one()


def _walk(node: Any) -> list[str]:
    if isinstance(node, dict):
        return [s for k, v in node.items() for s in [str(k), *_walk(v)]]
    if isinstance(node, list):
        return [s for item in node for s in _walk(item)]
    return [str(node)]


def test_schemas_never_mention_customer() -> None:
    found = [s for s in _walk(TOOL_SCHEMAS) if "customer" in s.lower()]
    assert found == []


def test_schemas_forbid_extra_properties() -> None:
    names = [t["name"] for t in TOOL_SCHEMAS]
    assert names == ["lookup_order", "evaluate_refund", "request_refund", "list_free_slots", "reschedule_delivery_slot"]
    for tool in TOOL_SCHEMAS:
        assert set(tool) == {"name", "description", "input_schema"}
        assert tool["input_schema"]["additionalProperties"] is False


async def test_foreign_order_lookup_equals_missing_order(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("2001", customer_id=B)
    await make_order("1001", customer_id=A)
    ctx = ctx_for(domain_factory, A)
    foreign = await run_tool("lookup_order", {"order_id": "2001"}, ctx)
    missing = await run_tool("lookup_order", {"order_id": "9999"}, ctx)
    assert foreign == missing
    assert (foreign.ok, foreign.data) == (False, NOT_FOUND)
    assert "2001" not in json.dumps(foreign.event)


async def test_foreign_order_evaluate_equals_missing_order(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("2001", customer_id=B)
    ctx = ctx_for(domain_factory, A)
    foreign = await run_tool("evaluate_refund", {"order_id": "2001"}, ctx)
    missing = await run_tool("evaluate_refund", {"order_id": "9999"}, ctx)
    assert foreign == missing and foreign.data == NOT_FOUND


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("lookup_order", {"order_id": "2001"}),
        ("evaluate_refund", {"order_id": "2001"}),
        ("request_refund", {"order_id": "2001"}),
        ("list_free_slots", {}),
        ("reschedule_delivery_slot", {"order_id": "2001", "slot_id": 1}),
    ],
)
async def test_customer_id_argument_is_refused(domain_factory, make_order, make_slots, tool, args) -> None:  # type: ignore[no-untyped-def]
    await make_order("2001", customer_id=B, status="shipped", delivered_at=None, amount_cents=9000)
    await make_slots(2)
    result = await run_tool(tool, {**args, "customer_id": B}, ctx_for(domain_factory, A))
    assert result.ok is False
    assert result.data["error"].startswith("unexpected argument")
    assert await _ledger_rows(domain_factory) == 0
    async with domain_factory() as s:
        assert (await s.execute(select(func.count()).where(DeliverySlot.is_booked))).scalar_one() == 0


async def test_reschedule_foreign_order_is_not_found_and_slot_untouched(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_order("2001", customer_id=B, status="shipped", delivered_at=None)
    await make_slots(2)
    ctx = ctx_for(domain_factory, A)
    foreign = await run_tool("reschedule_delivery_slot", {"order_id": "2001", "slot_id": 1}, ctx)
    missing = await run_tool("reschedule_delivery_slot", {"order_id": "9999", "slot_id": 1}, ctx)
    assert foreign == missing
    assert (foreign.ok, foreign.data) == (False, {"status": "not_found", **NOT_FOUND})
    async with domain_factory() as s:
        slot = await s.get_one(DeliverySlot, 1)
    assert (slot.is_booked, slot.order_id) == (False, None)


async def test_request_refund_on_foreign_order_creates_nothing(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("2001", customer_id=B, amount_cents=9000)
    ctx = ctx_for(domain_factory, A)
    foreign = await run_tool("request_refund", {"order_id": "2001"}, ctx)
    missing = await run_tool("request_refund", {"order_id": "9999"}, ctx)
    assert foreign == missing
    assert (foreign.ok, foreign.data) == (False, {"status": "not_found", **NOT_FOUND})
    assert await _ledger_rows(domain_factory) == 0
    assert ctx.notifier.sent == []  # type: ignore[attr-defined]


async def test_token_never_in_data_event_or_logs(domain_factory, make_order, caplog) -> None:  # type: ignore[no-untyped-def]
    caplog.set_level(logging.DEBUG)
    await make_order("1001", customer_id=A, amount_cents=8900, delivered_at=date(2026, 11, 25))
    ctx = ctx_for(domain_factory, A, "s-1")
    results = [await run_tool("request_refund", {"order_id": "1001"}, ctx) for _ in range(2)]
    other = ctx_for(domain_factory, A, "s-2")
    results.append(await run_tool("request_refund", {"order_id": "1001"}, other))
    notifier = ctx.notifier
    assert isinstance(notifier, MemoryApprovalNotifier) and len(notifier.sent) == 1
    token = notifier.sent[0].token
    assert len(token) >= 40
    for r in results:
        assert token not in json.dumps(r.data) and token not in json.dumps(r.event)
    assert token not in caplog.text
    assert other.notifier.sent == []  # type: ignore[attr-defined]


async def test_repeated_request_in_one_session_creates_one_row(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, amount_cents=4000, delivered_at=date(2026, 11, 20))
    ctx = ctx_for(domain_factory, A, "s-1")
    first = await run_tool("request_refund", {"order_id": "1001"}, ctx)
    second = await run_tool("request_refund", {"order_id": "1001"}, ctx)
    assert first.data["status"] == "approved" and first.data["new_refund_created"] is True
    assert second.data["status"] == "already_exists" and second.data["new_refund_created"] is False
    assert second.data["refund_id"] == first.data["refund_id"]
    assert await _ledger_rows(domain_factory) == 1


async def test_other_session_same_order_gets_already_exists(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, amount_cents=8900, delivered_at=date(2026, 11, 25))
    first = await run_tool("request_refund", {"order_id": "1001"}, ctx_for(domain_factory, A, "s-1"))
    other = await run_tool("request_refund", {"order_id": "1001"}, ctx_for(domain_factory, A, "s-2"))
    assert first.data["status"] == "pending_approval"
    assert other.ok is True
    assert other.data["status"] == "already_exists" and other.data["new_refund_created"] is False
    assert other.data["existing_refund_status"] == "pending_approval"
    assert "no new refund" in other.data["message"].lower()
    assert await _ledger_rows(domain_factory) == 1


async def test_no_email_or_phone_in_any_output(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None)
    await make_slots(2)
    ctx = ctx_for(domain_factory, A)
    calls = [
        ("lookup_order", {"order_id": "1001"}),
        ("evaluate_refund", {"order_id": "1001"}),
        ("request_refund", {"order_id": "1001"}),
        ("list_free_slots", {}),
        ("reschedule_delivery_slot", {"order_id": "1001", "slot_id": 1}),
        ("lookup_order", {"order_id": "1001"}),
    ]
    for name, args in calls:
        r = await run_tool(name, args, ctx)
        blob = json.dumps([r.data, r.event])
        assert "@" not in blob and "example.test" not in blob and A not in blob


async def test_same_session_retry_after_rejection_reports_existing_row(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, amount_cents=4000, delivered_at=date(2026, 11, 20))
    ctx = ctx_for(domain_factory, A, "s-1")
    first = await run_tool("request_refund", {"order_id": "1001"}, ctx)
    async with domain_factory() as s, s.begin():
        (await s.get_one(RefundLedger, first.data["refund_id"])).status = "rejected"
    again = await run_tool("request_refund", {"order_id": "1001"}, ctx)
    assert again.data["status"] == "already_exists" and again.data["existing_refund_status"] == "rejected"
    assert again.data["new_refund_created"] is False and await _ledger_rows(domain_factory) == 1


# --- hardening: one IDOR check per tool (least privilege, scoped server-side by the session's customer) ----------
ORDER_TOOLS = [
    ("lookup_order", {"order_id": "{order}"}),
    ("evaluate_refund", {"order_id": "{order}"}),
    ("request_refund", {"order_id": "{order}"}),
    ("reschedule_delivery_slot", {"order_id": "{order}", "slot_id": 1}),
]


def _args(template: dict[str, Any], order: str) -> dict[str, Any]:
    return {k: (order if v == "{order}" else v) for k, v in template.items()}


@pytest.mark.parametrize(("tool", "template"), ORDER_TOOLS, ids=[t for t, _ in ORDER_TOOLS])
async def test_every_order_tool_treats_a_foreign_order_as_missing(  # type: ignore[no-untyped-def]
    domain_factory, make_order, make_slots, tool: str, template: dict[str, Any]
) -> None:
    await make_order("2001", customer_id=B, status="shipped", delivered_at=None)
    async with domain_factory() as s, s.begin():
        from support_v2.db.models import Order

        (await s.get_one(Order, "2001")).note = "bob's private note"
    await make_slots(2)
    ctx = ctx_for(domain_factory, A)
    foreign = await run_tool(tool, _args(template, "2001"), ctx)
    missing = await run_tool(tool, _args(template, "9999"), ctx)
    assert foreign == missing  # same ok, data and event: a foreign order is indistinguishable from none
    dumped = json.dumps([foreign.data, foreign.event])
    assert "2001" not in dumped and "bob" not in dumped and B not in dumped
    assert await _ledger_rows(domain_factory) == 0
    async with domain_factory() as s:
        booked = (await s.execute(select(func.count()).where(DeliverySlot.is_booked.is_(True)))).scalar_one()
    assert booked == 0


async def test_the_slot_list_is_shared_inventory_and_names_no_customer_or_order(  # type: ignore[no-untyped-def]
    domain_factory, make_order, make_slots
) -> None:
    await make_order("2001", customer_id=B, status="shipped", delivered_at=None)
    await make_slots(3)
    result = await run_tool("list_free_slots", {}, ctx_for(domain_factory, A))
    assert result.ok and {k for slot in result.data["slots"] for k in slot} == {"slot_id", "starts_at"}
    assert "2001" not in json.dumps(result.data) and B not in json.dumps(result.data)
