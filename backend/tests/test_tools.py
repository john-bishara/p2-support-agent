"""Task 7: agent tools, happy paths, argument validation, DB error mapping and the simulated approval outbox."""

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.agent import notifier as notifier_mod
from support_v2.agent import tools
from support_v2.agent.notifier import MemoryApprovalNotifier, OutboxApprovalNotifier
from support_v2.agent.tools import ToolContext, ToolResult, run_tool
from support_v2.db.models import DeliverySlot
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError

TODAY = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
A = "c-alice"


def ctx_for(factory: async_sessionmaker[AsyncSession], session: str = "s-1", notifier: Any = None) -> ToolContext:
    return ToolContext(A, session, factory, TODAY, NOW, notifier or MemoryApprovalNotifier())


async def test_lookup_order_returns_status_amount_and_booked_slot(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None, amount_cents=4250)
    await make_slots(3)
    ctx = ctx_for(domain_factory)
    before = await run_tool("lookup_order", {"order_id": "1001"}, ctx)
    assert before.ok and before.data == {
        "order_id": "1001",
        "status": "shipped",
        "amount": "EUR 42.50",
        "delivered_at": None,
        "delivery_slot": None,
    }
    await run_tool("reschedule_delivery_slot", {"order_id": "1001", "slot_id": 2}, ctx)
    after = await run_tool("lookup_order", {"order_id": "1001"}, ctx)
    assert after.data["delivery_slot"] == {"slot_id": 2, "starts_at": "2026-12-02T10:00:00+00:00"}
    assert after.event == {"tool": "lookup_order", "ok": True, "needs_human": False, "summary": after.event["summary"]}


async def test_lookup_delivered_order_shows_date(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, amount_cents=4000, delivered_at=date(2026, 11, 20))
    r = await run_tool("lookup_order", {"order_id": "1001"}, ctx_for(domain_factory))
    assert (r.data["status"], r.data["delivered_at"], r.data["amount"]) == ("delivered", "2026-11-20", "EUR 40.00")


@pytest.mark.parametrize(
    ("amount", "delivered", "status", "kind"),
    [
        (4000, date(2026, 11, 20), "delivered", "standard"),
        (8900, date(2026, 11, 25), "delivered", "needs_approval"),
        (4000, None, "shipped", "refused"),
    ],
)
async def test_evaluate_refund_is_read_only(domain_factory, make_order, amount, delivered, status, kind) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, amount_cents=amount, delivered_at=delivered, status=status)
    r = await run_tool("evaluate_refund", {"order_id": "1001"}, ctx_for(domain_factory))
    assert r.ok and r.data["kind"] == kind and r.data["amount"] == f"EUR {amount / 100:.2f}"
    assert r.data["reason"]
    again = await run_tool("request_refund", {"order_id": "1001"}, ctx_for(domain_factory))
    assert again.data.get("status") != "already_exists"  # evaluate wrote nothing


async def test_request_refund_pending_notifies_with_token(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, amount_cents=8900, delivered_at=date(2026, 11, 25))
    notifier = MemoryApprovalNotifier()
    r = await run_tool("request_refund", {"order_id": "1001"}, ctx_for(domain_factory, notifier=notifier))
    assert r.ok and r.data["status"] == "pending_approval" and r.data["new_refund_created"] is True
    assert r.data["amount"] == "EUR 89.00"
    [sent] = notifier.sent
    assert (sent.ledger_id, sent.order_id, sent.amount_cents) == (r.data["refund_id"], "1001", 8900)


async def test_request_refund_refused_creates_nothing(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None)
    r = await run_tool("request_refund", {"order_id": "1001"}, ctx_for(domain_factory))
    assert r.ok and r.data["status"] == "refused" and r.data["new_refund_created"] is False


async def test_notifier_failure_flags_a_human(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    class Broken:
        async def notify(self, ledger_id: int, order_id: str, amount_cents: int, token: str) -> None:
            raise OSError("disk full")

    await make_order("1001", customer_id=A, amount_cents=8900, delivered_at=date(2026, 11, 25))
    r = await run_tool("request_refund", {"order_id": "1001"}, ctx_for(domain_factory, notifier=Broken()))
    assert r.data["status"] == "pending_approval" and r.event["needs_human"] is True
    assert "person" in r.data["message"]


async def test_list_free_slots_only_future_unbooked_max_ten(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None)
    await make_slots(13)
    async with domain_factory() as s, s.begin():
        s.add(DeliverySlot(id=99, starts_at=NOW - timedelta(hours=1)))  # in the past
    ctx = ctx_for(domain_factory)
    await run_tool("reschedule_delivery_slot", {"order_id": "1001", "slot_id": 1}, ctx)
    r = await run_tool("list_free_slots", {}, ctx)
    assert r.ok and [s["slot_id"] for s in r.data["slots"]] == list(range(2, 12))
    assert r.data["slots"][0]["starts_at"] == "2026-12-02T10:00:00+00:00"


async def test_reschedule_outcomes(domain_factory, make_order, make_slots) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None)
    await make_order("1002", customer_id=A)  # delivered
    await make_order("2001", customer_id="c-bob", status="shipped", delivered_at=None)
    await make_slots(3)
    ctx = ctx_for(domain_factory)
    bob = ToolContext("c-bob", "s-b", domain_factory, TODAY, NOW, MemoryApprovalNotifier())
    await run_tool("reschedule_delivery_slot", {"order_id": "2001", "slot_id": 3}, bob)

    async def go(order: str, slot: int) -> ToolResult:
        return await run_tool("reschedule_delivery_slot", {"order_id": order, "slot_id": slot}, ctx)

    booked = await go("1001", 1)
    assert (booked.ok, booked.data) == (
        True,
        {"status": "booked", "slot_id": 1, "starts_at": "2026-12-02T09:00:00+00:00"},
    )
    assert (await go("1001", 1)).data["status"] == "unchanged"
    assert (await go("1002", 2)).data == {
        "status": "not_reschedulable",
        "error": "this order can no longer be rescheduled",
    }
    taken, missing = await go("1001", 3), await go("1001", 77)
    assert taken == missing  # a caller cannot tell a slot someone else booked from one that does not exist
    assert taken.data == {
        "status": "slot_unavailable",
        "error": "that slot is not available; book the one of free_slots the customer asked for, "
        "or call list_free_slots to offer",
        # rtd-058 class: a miss re-offers the real free slots, so the model can correct itself in the same turn
        "free_slots": [{"slot_id": 2, "starts_at": "2026-12-02T10:00:00+00:00"}],
    }


async def test_a_starts_at_that_is_no_free_slot_re_offers_the_real_ones(  # type: ignore[no-untyped-def]
    domain_factory, make_order, make_slots
) -> None:
    """Dev recheck rtd-058: the customer asked for 2 December 16:00 (listed); the model sent 16 December. The miss
    must answer with the free slots, not only "slot_unavailable", so the next call can book the listed one."""
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None)
    await make_slots(3)
    ctx = ctx_for(domain_factory)
    wrong = await run_tool("reschedule_delivery_slot", {"order_id": "1001", "starts_at": "2026-12-16T16:00Z"}, ctx)
    listed = await run_tool("list_free_slots", {}, ctx)
    assert (wrong.ok, wrong.data["status"]) == (False, "slot_unavailable")
    assert wrong.data["free_slots"] == listed.data["slots"]
    right = wrong.data["free_slots"][0]["starts_at"]
    booked = await run_tool("reschedule_delivery_slot", {"order_id": "1001", "starts_at": right}, ctx)
    assert booked.ok and booked.data["status"] == "booked"


async def test_reschedule_to_past_slot_fails_and_slot_untouched(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None)
    async with domain_factory() as s, s.begin():
        s.add(DeliverySlot(id=5, starts_at=NOW - timedelta(minutes=30)))
    r = await run_tool("reschedule_delivery_slot", {"order_id": "1001", "slot_id": 5}, ctx_for(domain_factory))
    assert (r.ok, r.data["status"]) == (False, "slot_unavailable")
    async with domain_factory() as s:
        slot = await s.get_one(DeliverySlot, 5)
    assert (slot.is_booked, slot.order_id) == (False, None)


@pytest.mark.parametrize(
    ("name", "args", "error"),
    [
        ("delete_everything", {}, "unknown tool"),
        ("lookup_order", {}, "missing argument: order_id"),
        ("lookup_order", {"order_id": 1001}, "wrong type for order_id: expected string"),
        ("lookup_order", {"order_id": "10011"}, "order_id must be a 4-digit order number"),
        ("lookup_order", {"order_id": "1001\n"}, "order_id must be a 4-digit order number"),
        ("lookup_order", {"order_id": "١٠٠١"}, "order_id must be a 4-digit order number"),  # Arabic-Indic digits
        ("lookup_order", {"order_id": "1001", "verbose": True}, "unexpected argument"),
        ("reschedule_delivery_slot", {"order_id": "1001", "slot_id": "3"}, "wrong type for slot_id: expected integer"),
        ("reschedule_delivery_slot", {"order_id": "1001", "slot_id": True}, "wrong type for slot_id: expected integer"),
        ("reschedule_delivery_slot", {"order_id": "1001", "slot_id": 2**40}, "slot_id is out of range"),
        ("reschedule_delivery_slot", {"order_id": "1001", "slot_id": 0}, "slot_id is out of range"),
        ("list_free_slots", None, "arguments must be an object"),
    ],
)
async def test_bad_arguments_never_raise(domain_factory, name, args, error) -> None:  # type: ignore[no-untyped-def]
    r = await run_tool(name, args, ctx_for(domain_factory))
    assert (r.ok, r.data) == (False, {"error": error})
    assert r.event["ok"] is False and r.event["tool"] == (name if name in tools.TOOL_NAMES else "unknown")


async def test_unhashable_tool_name_does_not_raise(domain_factory) -> None:  # type: ignore[no-untyped-def]
    r = await run_tool(["lookup_order"], {}, ctx_for(domain_factory))  # type: ignore[arg-type]
    assert r.data == {"error": "unknown tool"} and r.event["tool"] == "unknown"


async def test_long_unknown_argument_name_is_truncated(domain_factory) -> None:  # type: ignore[no-untyped-def]
    r = await run_tool("list_free_slots", {"x" * 500: 1}, ctx_for(domain_factory))
    assert len(r.data["error"]) < 80


@pytest.mark.parametrize(
    ("exc", "error", "needs_human"),
    [
        (DatabaseBusyError("busy"), "busy, try again", False),
        (OutcomeUnknownError("lost"), "outcome unknown: a person will check", True),
    ],
)
async def test_db_errors_map_to_tool_errors(domain_factory, monkeypatch, exc, error, needs_human) -> None:  # type: ignore[no-untyped-def]
    calls = 0

    async def boom(*_: Any, **__: Any) -> Any:
        nonlocal calls
        calls += 1
        raise exc

    monkeypatch.setattr(tools.refund_service, "request_refund", boom)
    monkeypatch.setattr(tools, "_owned_amount", lambda *_: _const(100))
    r = await run_tool("request_refund", {"order_id": "1001"}, ctx_for(domain_factory))
    assert (r.ok, r.data, r.event["needs_human"]) == (False, {"error": error}, needs_human)
    assert calls == 1  # never retried inside the tool


@pytest.mark.parametrize(
    "exc",
    [
        OperationalError("SELECT 1", {}, Exception("password=hunter2 host=db")),
        DBAPIError("SELECT 1", {}, Exception("secret detail")),
        OSError("connection refused: secret detail"),
    ],
)
async def test_other_db_errors_are_temporarily_unavailable(domain_factory, monkeypatch, caplog, exc) -> None:  # type: ignore[no-untyped-def]
    async def boom(*_: Any, **__: Any) -> Any:
        raise exc

    monkeypatch.setattr(tools, "_owned_order", boom)
    r = await run_tool("lookup_order", {"order_id": "1001"}, ctx_for(domain_factory))
    assert (r.ok, r.data, r.event["needs_human"]) == (False, {"error": "temporarily unavailable"}, True)
    blob = json.dumps([r.data, r.event]) + caplog.text
    assert "secret" not in blob and "hunter2" not in blob


async def _const(value: int) -> int:
    return value


def test_context_requires_aware_now(domain_factory) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError, match="timezone-aware"):
        ToolContext(A, "s-1", domain_factory, TODAY, datetime(2026, 12, 1), MemoryApprovalNotifier())
    with pytest.raises(ValueError, match="session_id"):
        ToolContext(A, "s" * 200, domain_factory, TODAY, NOW, MemoryApprovalNotifier())


async def test_outbox_notifier_writes_simulated_mail(tmp_path: Path) -> None:
    """SA-03: the outbox (served to the admin API) holds only the token's hash; the plaintext token goes to the
    approver's mailbox, which no endpoint serves."""
    outbox = OutboxApprovalNotifier(tmp_path / "outbox", tmp_path / "mailbox")
    await outbox.notify(7, "1001", 8900, "tok-abc")
    body = json.loads((tmp_path / "outbox" / "7.json").read_text(encoding="utf-8"))
    assert "token" not in body and "tok-abc" not in json.dumps(body)
    assert body["token_sha256"] == hashlib.sha256(b"tok-abc").hexdigest()
    assert body["order_id"] == "1001" and body["amount"] == "EUR 89.00"
    assert body["simulated"] is True and body["created_at"]
    assert [p.name for p in (tmp_path / "outbox").iterdir()] == ["7.json"]
    mail = json.loads((tmp_path / "mailbox" / "7.json").read_text(encoding="utf-8"))
    assert mail["token"] == "tok-abc" and mail["ledger_id"] == 7 and mail["amount"] == "EUR 89.00"


async def test_outbox_notifier_defaults_the_mailbox_next_to_the_outbox(tmp_path: Path) -> None:
    await OutboxApprovalNotifier(tmp_path / "outbox").notify(3, "1001", 100, "tok-x")
    assert "tok-x" not in (tmp_path / "outbox" / "3.json").read_text(encoding="utf-8")
    assert json.loads((tmp_path / "outbox" / "mailbox" / "3.json").read_text(encoding="utf-8"))["token"] == "tok-x"


async def test_outbox_file_is_owner_only(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    modes: list[int] = []
    real_open = notifier_mod.os.open

    def spy(path: Any, flags: int, mode: int = 0o777) -> int:
        modes.append(mode)
        return real_open(path, flags, mode)

    monkeypatch.setattr(notifier_mod.os, "open", spy)
    await OutboxApprovalNotifier(tmp_path).notify(1, "1001", 100, "tok")
    assert modes == [0o600, 0o600]  # the outbox notice and the mailbox letter


async def test_outbox_failed_write_leaves_no_tmp_file(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    def fail(*_: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(notifier_mod.os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        await OutboxApprovalNotifier(tmp_path).notify(1, "1001", 100, "tok")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("amount", "existing", "says"),
    [
        (8900, "pending_approval", "is waiting for approval by a team member"),
        (4000, "approved", "was already recorded"),
    ],
)
async def test_already_exists_message_states_the_existing_refunds_status(  # type: ignore[no-untyped-def]
    domain_factory, make_order, amount, existing, says
) -> None:
    """Final-fixes D: the model-facing message of a repeat request names the existing row's status (from the DB)."""
    await make_order("1001", customer_id=A, amount_cents=amount, delivered_at=date(2026, 11, 25))
    first = await run_tool("request_refund", {"order_id": "1001"}, ctx_for(domain_factory))
    again = await run_tool("request_refund", {"order_id": "1001"}, ctx_for(domain_factory))
    assert first.data["status"] == existing
    assert again.data["status"] == "already_exists" and again.data["existing_refund_status"] == existing
    assert says in again.data["message"] and "No new refund was created." in again.data["message"]
