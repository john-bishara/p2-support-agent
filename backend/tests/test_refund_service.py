"""Task 3: refund service with an idempotent ledger. Real Postgres; each coroutine has its OWN session."""

import asyncio
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.db.models import ApprovalToken, AuditLog, Order, RefundLedger
from support_v2.domain.approval_tokens import hash_token, redeem_token
from support_v2.domain.refund_service import request_refund

TODAY = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


async def _count(factory: async_sessionmaker[AsyncSession], model: type) -> int:
    async with factory() as s:
        return (await s.execute(select(func.count()).select_from(model))).scalar_one()


async def test_standard_refund_is_approved_without_token(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1", amount_cents=4000, delivered_at=date(2026, 11, 20))
    out = await request_refund(domain_factory, "c-test-1", "o-1", "k1", TODAY, now=NOW)
    assert (out.status, out.approval_token) == ("approved", None)
    async with domain_factory() as s:
        row = await s.get_one(RefundLedger, out.ledger_id)
    assert (row.status, row.amount_cents, row.order_id) == ("approved", 4000, "o-1")
    assert await _count(domain_factory, ApprovalToken) == 0


async def test_large_refund_needs_approval_and_token_redeems(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1", amount_cents=8900, delivered_at=date(2026, 11, 25))
    out = await request_refund(domain_factory, "c-test-1", "o-1", "k1", TODAY, now=NOW)
    assert out.status == "pending_approval" and out.ledger_id is not None and out.approval_token
    async with domain_factory() as s:
        tok = (await s.execute(select(ApprovalToken))).scalar_one()
    assert tok.refund_id == out.ledger_id and tok.token_hash == hash_token(out.approval_token)
    redeemed = await redeem_token(domain_factory, out.approval_token, NOW, "alice")
    assert (redeemed.status, redeemed.refund_id) == ("approved", out.ledger_id)


async def test_same_key_twice_same_row_no_second_token(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1", amount_cents=8900, delivered_at=date(2026, 11, 25))
    first = await request_refund(domain_factory, "c-test-1", "o-1", "k1", TODAY, now=NOW)
    second = await request_refund(domain_factory, "c-test-1", "o-1", "k1", TODAY, now=NOW)
    assert second.ledger_id == first.ledger_id
    assert (second.status, second.approval_token) == ("pending_approval", None)
    assert await _count(domain_factory, RefundLedger) == 1
    assert await _count(domain_factory, ApprovalToken) == 1


async def test_not_delivered_is_refused_without_ledger_row(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1", status="shipped", delivered_at=None)
    out = await request_refund(domain_factory, "c-test-1", "o-1", "k1", TODAY, now=NOW)
    assert (out.status, out.ledger_id, out.approval_token) == ("refused", None, None)
    assert await _count(domain_factory, RefundLedger) == 0


async def test_foreign_customer_gets_not_found(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1", customer_id="c-owner")
    await make_order("o-2", customer_id="c-other")
    foreign = await request_refund(domain_factory, "c-other", "o-1", "k1", TODAY, now=NOW)
    missing = await request_refund(domain_factory, "c-other", "o-nope", "k1", TODAY, now=NOW)
    assert (foreign.status, foreign.ledger_id, foreign.approval_token) == ("not_found", None, None)
    assert (missing.status, missing.ledger_id) == (foreign.status, foreign.ledger_id)
    assert await _count(domain_factory, RefundLedger) == 0


async def test_concurrency_ten_requests_one_key_one_row(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1", amount_cents=8900, delivered_at=date(2026, 11, 25))
    results = await asyncio.gather(
        *(request_refund(domain_factory, "c-test-1", "o-1", "same-key", TODAY, now=NOW) for _ in range(10))
    )
    assert len({r.ledger_id for r in results}) == 1
    assert all(r.status == "pending_approval" for r in results)
    assert sum(r.approval_token is not None for r in results) == 1
    assert await _count(domain_factory, RefundLedger) == 1
    assert await _count(domain_factory, ApprovalToken) == 1


async def test_audit_rows_have_no_token(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1", amount_cents=8900, delivered_at=date(2026, 11, 25))
    out = await request_refund(domain_factory, "c-test-1", "o-1", "k1", TODAY, now=NOW)
    async with domain_factory() as s:
        rows = (await s.execute(select(AuditLog))).scalars().all()
    assert [(r.event, r.detail["result"]) for r in rows] == [("refund.request", "pending_approval")]
    assert rows[0].detail["ledger_id"] == out.ledger_id
    assert out.approval_token and out.approval_token not in str(rows[0].detail)


async def test_second_key_same_order_returns_existing_row(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1", amount_cents=8900, delivered_at=date(2026, 11, 25))
    first = await request_refund(domain_factory, "c-test-1", "o-1", "k1", TODAY, now=NOW)
    second = await request_refund(domain_factory, "c-test-1", "o-1", "k2", TODAY, now=NOW)
    assert first.approval_token is not None
    assert (second.status, second.ledger_id, second.approval_token) == ("pending_approval", first.ledger_id, None)
    assert second.reason == "refund already exists for order"
    assert await _count(domain_factory, RefundLedger) == 1
    assert await _count(domain_factory, ApprovalToken) == 1


async def test_a_request_after_a_rejection_goes_to_a_human_not_auto_approved(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    """Controller ruling (sweep fix round 1, review I3): after an admin rejected a refund, a new request on that order
    (new session, new key) is neither auto-approved nor blocked forever: it goes to the human-approval path, and the
    reviewer sees the earlier rejection. The order (4000 cents, delivered 11 days ago) would be "standard" on the
    rules alone, so this test fails if the rejection is ignored."""
    await make_order("o-1", amount_cents=4000, delivered_at=date(2026, 11, 20))
    first = await request_refund(domain_factory, "c-test-1", "o-1", "k1", TODAY, now=NOW)
    assert first.status == "approved"
    async with domain_factory() as s, s.begin():
        (await s.get_one(RefundLedger, first.ledger_id)).status = "rejected"
    again = await request_refund(domain_factory, "c-test-1", "o-1", "k2", TODAY, now=NOW)
    assert again.status == "pending_approval" and again.approval_token and again.ledger_id != first.ledger_id
    assert again.reason == f"an earlier refund for this order was rejected (refund {first.ledger_id}): a person decides"
    assert await _count(domain_factory, RefundLedger) == 2
    assert await _count(domain_factory, ApprovalToken) == 1
    repeat = await request_refund(domain_factory, "c-test-1", "o-1", "k3", TODAY, now=NOW)  # still one active row
    assert (repeat.status, repeat.ledger_id, repeat.approval_token) == ("pending_approval", again.ledger_id, None)
    async with domain_factory() as s:
        audits = [r.detail for r in (await s.execute(select(AuditLog).where(AuditLog.event == "refund.request")))
                  .scalars()]  # fmt: skip
    assert {"order_id": "o-1", "ledger_id": again.ledger_id, "result": "pending_approval",
            "prior_rejected": first.ledger_id} in audits  # fmt: skip


async def test_a_rule_refusal_still_wins_over_an_earlier_rejection(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    """Escalation never turns a refund the rules refuse (here: the order was returned since) into a pending one."""
    await make_order("o-1", amount_cents=4000, delivered_at=date(2026, 11, 20))
    first = await request_refund(domain_factory, "c-test-1", "o-1", "k1", TODAY, now=NOW)
    async with domain_factory() as s, s.begin():
        (await s.get_one(RefundLedger, first.ledger_id)).status = "rejected"
        (await s.get_one(Order, "o-1")).status = "returned"
    later = await request_refund(domain_factory, "c-test-1", "o-1", "k2", TODAY, now=NOW)
    assert later.status == "refused" and later.approval_token is None
    assert await _count(domain_factory, RefundLedger) == 1


async def test_a_rejection_on_one_order_does_not_block_another(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1", amount_cents=4000, delivered_at=date(2026, 11, 20))
    await make_order("o-2", amount_cents=4000, delivered_at=date(2026, 11, 20))
    first = await request_refund(domain_factory, "c-test-1", "o-1", "k1", TODAY, now=NOW)
    async with domain_factory() as s, s.begin():
        (await s.get_one(RefundLedger, first.ledger_id)).status = "rejected"
    other = await request_refund(domain_factory, "c-test-1", "o-2", "k1", TODAY, now=NOW)
    assert other.status == "approved"


async def test_concurrency_ten_keys_one_order_one_row(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1", amount_cents=8900, delivered_at=date(2026, 11, 25))
    results = await asyncio.gather(
        *(request_refund(domain_factory, "c-test-1", "o-1", f"key-{i}", TODAY, now=NOW) for i in range(10))
    )
    assert len({r.ledger_id for r in results}) == 1
    assert sum(r.approval_token is not None for r in results) == 1
    assert await _count(domain_factory, RefundLedger) == 1
    assert await _count(domain_factory, ApprovalToken) == 1


async def test_db_rejects_second_active_refund(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    await make_order("o-1")
    async with domain_factory() as s, s.begin():
        s.add(RefundLedger(order_id="o-1", idempotency_key="a", amount_cents=1, status="rejected"))
        s.add(RefundLedger(order_id="o-1", idempotency_key="b", amount_cents=1, status="approved"))
    with pytest.raises(IntegrityError):
        async with domain_factory() as s, s.begin():
            s.add(RefundLedger(order_id="o-1", idempotency_key="c", amount_cents=1, status="pending_approval"))


def test_token_is_not_in_repr() -> None:
    from support_v2.domain.refund_service import RefundOutcome

    assert "secret-token" not in repr(RefundOutcome("pending_approval", 1, "secret-token"))
