"""Task 4 (domain part): single-use approval tokens. Real Postgres; concurrent redeems use one session each."""

import asyncio
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.db.models import ApprovalToken, AuditLog, RefundLedger
from support_v2.domain.approval_tokens import TOKEN_TTL, hash_token, issue_token, redeem_token

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


async def _pending_refund_with_token(factory: async_sessionmaker[AsyncSession], make_order) -> tuple[int, str]:  # type: ignore[no-untyped-def]
    await make_order("o-100", amount_cents=8900)
    async with factory() as s, s.begin():
        row = RefundLedger(order_id="o-100", idempotency_key="k1", amount_cents=8900, status="pending_approval")
        s.add(row)
        await s.flush()
        token = await issue_token(s, row.id, NOW)
    return row.id, token


async def _ledger_status(factory: async_sessionmaker[AsyncSession], refund_id: int) -> str:
    async with factory() as s:
        return (await s.get_one(RefundLedger, refund_id)).status


async def test_redeem_once_then_used(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, token = await _pending_refund_with_token(domain_factory, make_order)
    first = await redeem_token(domain_factory, token, NOW + timedelta(minutes=1))
    second = await redeem_token(domain_factory, token, NOW + timedelta(minutes=2))
    assert (first.status, first.refund_id) == ("approved", refund_id)
    assert (second.status, second.refund_id) == ("used", refund_id)
    assert await _ledger_status(domain_factory, refund_id) == "approved"


async def test_expired_after_16_minutes(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, token = await _pending_refund_with_token(domain_factory, make_order)
    result = await redeem_token(domain_factory, token, NOW + timedelta(minutes=16))
    assert result.status == "expired"
    assert await _ledger_status(domain_factory, refund_id) == "pending_approval"


async def test_boundary_exactly_15_minutes_is_expired(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    _, token = await _pending_refund_with_token(domain_factory, make_order)
    assert TOKEN_TTL == timedelta(minutes=15)
    assert (await redeem_token(domain_factory, token, NOW + TOKEN_TTL)).status == "expired"


async def test_unknown_token(domain_factory) -> None:  # type: ignore[no-untyped-def]
    result = await redeem_token(domain_factory, "not-a-real-token", NOW)
    assert (result.status, result.refund_id) == ("unknown", None)


async def test_redeem_does_not_reapprove_rejected_refund(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, token = await _pending_refund_with_token(domain_factory, make_order)
    async with domain_factory() as s, s.begin():
        (await s.get_one(RefundLedger, refund_id)).status = "rejected"
    result = await redeem_token(domain_factory, token, NOW + timedelta(minutes=1))
    assert result.status == "used"  # nothing approved: the refund was already decided
    assert await _ledger_status(domain_factory, refund_id) == "rejected"


async def test_concurrency_ten_redeems_exactly_one_approved(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    refund_id, token = await _pending_refund_with_token(domain_factory, make_order)
    results = await asyncio.gather(
        *(redeem_token(domain_factory, token, NOW + timedelta(minutes=1)) for _ in range(10))
    )
    statuses = sorted(r.status for r in results)
    assert statuses == ["approved"] + ["used"] * 9
    assert await _ledger_status(domain_factory, refund_id) == "approved"


async def test_only_sha256_hash_is_stored(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    _, token = await _pending_refund_with_token(domain_factory, make_order)
    await redeem_token(domain_factory, token, NOW + timedelta(minutes=1))
    async with domain_factory() as s:
        rows = (await s.execute(select(ApprovalToken))).scalars().all()
        audit = (await s.execute(select(AuditLog))).scalars().all()
    assert len(rows) == 1
    assert re.fullmatch(r"[0-9a-f]{64}", rows[0].token_hash)
    assert rows[0].token_hash == hash_token(token) != token
    assert rows[0].expires_at == NOW + timedelta(minutes=15)
    assert len(token) >= 43  # 32 random bytes, urlsafe base64
    assert audit and all(token not in str(a.detail) for a in audit)
