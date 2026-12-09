"""Final-review T-6: races on the human-approval gate, against the real test DB (one session per coroutine).

Whatever the interleaving, exactly one terminal decision is applied, the refund row says the same, and the audit log
holds one decision that took effect. Each race runs several rounds with a fresh refund, so both orders get a chance
(no sleeps: `asyncio.gather` starts both transactions at once and Postgres row locks decide the order).
"""

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.db.models import ApprovalToken, AuditLog, RefundLedger
from support_v2.domain.approval_tokens import issue_token, redeem_token
from support_v2.domain.refund_admin import mark_reviewed, reissue_token, reject_refund, reverse_refund

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
LATER = NOW + timedelta(minutes=1)
ROUNDS = 6


async def _pending(factory: async_sessionmaker[AsyncSession], make_order, n: int) -> tuple[int, str]:  # type: ignore[no-untyped-def]
    await make_order(f"o-{n}", amount_cents=8900)
    async with factory() as s, s.begin():
        row = RefundLedger(
            order_id=f"o-{n}", idempotency_key=f"s-1:o-{n}", amount_cents=8900, status="pending_approval"
        )
        s.add(row)
        await s.flush()
        token = await issue_token(s, row.id, NOW)
    return row.id, token


async def _auto_approved(factory: async_sessionmaker[AsyncSession], make_order, n: int) -> int:  # type: ignore[no-untyped-def]
    await make_order(f"o-{n}", amount_cents=4000)
    async with factory() as s, s.begin():
        row = RefundLedger(
            order_id=f"o-{n}", idempotency_key=f"s-1:o-{n}", amount_cents=4000, status="approved", auto_approved=True
        )
        s.add(row)
        await s.flush()
    return row.id


async def _ledger(factory: async_sessionmaker[AsyncSession], refund_id: int) -> RefundLedger:
    async with factory() as s:
        return await s.get_one(RefundLedger, refund_id)


async def _tokens(factory: async_sessionmaker[AsyncSession], refund_id: int) -> list[ApprovalToken]:
    async with factory() as s:
        rows = await s.execute(select(ApprovalToken).where(ApprovalToken.refund_id == refund_id))
        return list(rows.scalars())


async def _audit(factory: async_sessionmaker[AsyncSession], refund_id: int) -> list[tuple[str, str]]:
    async with factory() as s:
        rows = (await s.execute(select(AuditLog).order_by(AuditLog.id))).scalars()
        return [(r.event, r.detail["result"]) for r in rows if r.detail.get("refund_id") == refund_id]


async def test_redeem_racing_reject_exactly_one_wins_and_the_refund_agrees(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    winners = set()
    for n in range(ROUNDS):
        refund_id, token = await _pending(domain_factory, make_order, n)
        redeemed, rejected = await asyncio.gather(
            redeem_token(domain_factory, token, LATER, "alice"),
            reject_refund(domain_factory, refund_id, LATER, "bob"),
        )
        row = await _ledger(domain_factory, refund_id)
        if redeemed.status == "approved":
            winners.add("redeem")
            assert rejected.status == "not_pending"
            assert (row.status, row.decided_by) == ("approved", "alice")
        else:
            winners.add("reject")
            assert (redeemed.status, rejected.status) == ("used", "rejected")  # the token is spent, nothing approved
            assert (row.status, row.decided_by) == ("rejected", "bob")
        assert all(t.used_at is not None for t in await _tokens(domain_factory, refund_id))  # no live token is left
        audit = await _audit(domain_factory, refund_id)
        assert sorted(audit) == sorted(
            [("approval.redeem", redeemed.status), ("approval.reject", rejected.status)]
        )  # both attempts are logged, with the result each really had
        effective = [e for e in audit if e[1] in {"approved", "rejected"}]
        assert len(effective) == 1  # exactly one decision took effect
    assert winners  # at least one outcome seen; which side wins is up to the lock order


async def test_reject_racing_reissue_leaves_no_live_token_on_a_rejected_refund(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    for n in range(ROUNDS):
        refund_id, _ = await _pending(domain_factory, make_order, n)
        rejected, reissued = await asyncio.gather(
            reject_refund(domain_factory, refund_id, LATER, "alice"),
            reissue_token(domain_factory, refund_id, LATER, "bob"),
        )
        row = await _ledger(domain_factory, refund_id)
        # reject always lands: reissue keeps it pending
        assert rejected.status == "rejected" and row.status == "rejected"
        live = [t for t in await _tokens(domain_factory, refund_id) if t.used_at is None]
        assert live == []  # a reissue that ran first was spent by the reject; one that ran after found nothing pending
        assert reissued.status in {"reissued", "not_pending"}
        assert (reissued.token is not None) == (reissued.status == "reissued")


async def test_two_concurrent_reviews_of_one_refund_apply_once(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    for n in range(ROUNDS):
        refund_id = await _auto_approved(domain_factory, make_order, n)
        results = await asyncio.gather(
            mark_reviewed(domain_factory, refund_id, LATER, "alice"),
            mark_reviewed(domain_factory, refund_id, LATER, "bob"),
        )
        assert sorted(r.status for r in results) == ["already_reviewed", "reviewed"]
        row = await _ledger(domain_factory, refund_id)
        assert row.reviewed_by in {"alice", "bob"} and row.status == "approved"
        assert sorted(r for _, r in await _audit(domain_factory, refund_id)) == ["already_reviewed", "reviewed"]


async def test_two_concurrent_reversals_of_one_refund_apply_once(domain_factory, make_order) -> None:  # type: ignore[no-untyped-def]
    for n in range(ROUNDS):
        refund_id = await _auto_approved(domain_factory, make_order, n)
        results = await asyncio.gather(
            reverse_refund(domain_factory, refund_id, LATER, "alice"),
            reverse_refund(domain_factory, refund_id, LATER, "bob"),
        )
        assert sorted(r.status for r in results) == ["already_reversed", "reversed"]
        row = await _ledger(domain_factory, refund_id)
        assert row.status == "reversed" and row.reversed_by in {"alice", "bob"}
        assert sorted(r for _, r in await _audit(domain_factory, refund_id)) == ["already_reversed", "reversed"]


async def test_review_racing_reversal_leaves_a_reversed_refund_and_one_effective_decision(  # type: ignore[no-untyped-def]
    domain_factory, make_order
) -> None:
    for n in range(ROUNDS):
        refund_id = await _auto_approved(domain_factory, make_order, n)
        reviewed, reversed_ = await asyncio.gather(
            mark_reviewed(domain_factory, refund_id, LATER, "alice"),
            reverse_refund(domain_factory, refund_id, LATER, "bob"),
        )
        row = await _ledger(domain_factory, refund_id)
        # a reversal always lands, even after a review
        assert reversed_.status == "reversed" and row.status == "reversed"
        assert reviewed.status in {"reviewed", "already_reversed"}
        assert (row.reviewed_by == "alice") == (reviewed.status == "reviewed")
