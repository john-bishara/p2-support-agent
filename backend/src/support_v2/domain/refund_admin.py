"""Admin actions on a pending refund: reject it, or reissue its approval token (lost-token recovery). On a refund the
rules approved on their own (SA-19): confirm it (`mark_reviewed`) or reverse it (`reverse_refund`).

Lock order (see DECISIONS "Cross-service lock order"): approval token rows FOR UPDATE first, then the ledger row,
the same order as `redeem_token`, so a concurrent redeem and reject cannot deadlock. Both actions spend every live
token of the refund; reissue then creates a new one. The plaintext token is returned to the caller (the API hands it
to the notifier only) and never logged or audited.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.db.models import ApprovalToken, RefundLedger
from support_v2.domain.approval_tokens import TOKEN_TTL, issue_token, session_of
from support_v2.domain.audit import record
from support_v2.domain.tx import SessionFactory, run_in_transaction

AdminStatus = Literal[
    "rejected", "reissued", "reviewed", "reversed", "not_found", "not_pending",
    "not_automatic", "already_reviewed", "already_reversed",
]  # fmt: skip


@dataclass(frozen=True)
class AdminResult:
    status: AdminStatus
    refund_id: int
    order_id: str | None = None
    amount_cents: int | None = None
    token: str | None = None  # only for "reissued"; hand it to a notifier, never to a response or a log
    expires_at: datetime | None = None
    session_id: str | None = None  # the chat session that asked (live "rejected" push)


async def reject_refund(factory: SessionFactory, refund_id: int, now: datetime, actor: str) -> AdminResult:
    return await run_in_transaction(factory, lambda s: _act(s, refund_id, now, "reject", actor))


async def reissue_token(factory: SessionFactory, refund_id: int, now: datetime, actor: str) -> AdminResult:
    return await run_in_transaction(factory, lambda s: _act(s, refund_id, now, "reissue", actor))


async def _act(session: AsyncSession, refund_id: int, now: datetime, action: str, actor: str) -> AdminResult:
    """`actor` = the approver's id (SA-03): in the audit row, and on the refund for a rejection."""
    if not actor:
        raise ValueError("an admin action needs the approver's id")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware (UTC)")
    tokens = select(ApprovalToken.token_hash).where(ApprovalToken.refund_id == refund_id).with_for_update()
    await session.execute(tokens)
    stmt = select(RefundLedger).where(RefundLedger.id == refund_id).with_for_update()
    row = (await session.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()
    result = await _apply(session, row, refund_id, now, action, actor)
    record(session, f"approval.{action}", refund_id=refund_id, result=result.status, actor=actor)
    return result


async def _apply(
    session: AsyncSession, row: RefundLedger | None, refund_id: int, now: datetime, action: str, actor: str
) -> AdminResult:
    if row is None:
        return AdminResult("not_found", refund_id)
    if row.status != "pending_approval":
        return AdminResult("not_pending", refund_id)
    await session.execute(
        update(ApprovalToken)
        .where(ApprovalToken.refund_id == refund_id, ApprovalToken.used_at.is_(None))
        .values(used_at=now)
    )
    if action == "reject":
        row.status, row.decided_by, row.decided_at = "rejected", actor, now
        return AdminResult(
            "rejected", refund_id, row.order_id, row.amount_cents, session_id=session_of(row.idempotency_key)
        )
    token = await issue_token(session, refund_id, now)
    return AdminResult("reissued", refund_id, row.order_id, row.amount_cents, token, now + TOKEN_TTL)


async def mark_reviewed(factory: SessionFactory, refund_id: int, now: datetime, actor: str) -> AdminResult:
    """SA-19: a human confirms a refund the rules approved on their own (`auto_approved`). Once only."""
    return await _review(factory, refund_id, now, actor, "review")


async def reverse_refund(factory: SessionFactory, refund_id: int, now: datetime, actor: str) -> AdminResult:
    """SA-19: a human reverses an auto-approved refund (also one already confirmed: a later look may find it wrong).
    Status -> 'reversed', with `reversed_by`/`reversed_at`; the reviewer stays recorded. The row keeps the order
    blocked, so asking again cannot auto-approve it anew. The payout is simulated: in production this is the hook
    that holds or claws it back (docs/v2/SIDE-EFFECTS.md). A repeat answers "already_reversed"."""
    return await _review(factory, refund_id, now, actor, "reverse")


async def _review(
    factory: SessionFactory, refund_id: int, now: datetime, actor: str, action: Literal["review", "reverse"]
) -> AdminResult:
    if not actor:
        raise ValueError("a review needs the approver's id")

    async def act(session: AsyncSession) -> AdminResult:
        stmt = select(RefundLedger).where(RefundLedger.id == refund_id).with_for_update()
        row = (await session.execute(stmt)).scalar_one_or_none()
        refusal = _review_refusal(row, action)
        if refusal is not None:
            result = AdminResult(refusal, refund_id)
        elif action == "review" and row is not None:
            row.reviewed_by, row.reviewed_at = actor, now
            result = AdminResult("reviewed", refund_id, row.order_id, row.amount_cents)
        elif row is not None:
            row.status, row.reversed_by, row.reversed_at = "reversed", actor, now
            result = AdminResult("reversed", refund_id, row.order_id, row.amount_cents)
        record(session, f"approval.{action}", refund_id=refund_id, result=result.status, actor=actor)
        return result

    return await run_in_transaction(factory, act)


def _review_refusal(row: RefundLedger | None, action: str) -> AdminStatus | None:
    """Why `action` may not happen on `row` (None: it may). Only `auto_approved` rows qualify (re-review Minor 10:
    an old row with no approver recorded may have been approved by a human)."""
    if row is None:
        return "not_found"
    if row.auto_approved is not True:
        return "not_automatic"
    if row.status == "reversed":
        return "already_reversed"
    if row.status != "approved":
        return "not_automatic"
    if action == "review" and row.reviewed_at is not None:
        return "already_reviewed"
    return None


async def review_queue(factory: SessionFactory, limit: int = 200) -> list[dict[str, object]]:
    """Auto-approved refunds no human has reviewed yet, oldest first (SA-19)."""

    async def query(session: AsyncSession) -> list[dict[str, object]]:
        stmt = (
            select(RefundLedger.id, RefundLedger.order_id, RefundLedger.amount_cents, RefundLedger.created_at)
            .where(RefundLedger.status == "approved", RefundLedger.auto_approved.is_(True),
                   RefundLedger.reviewed_at.is_(None))
            .order_by(RefundLedger.created_at, RefundLedger.id)
            .limit(limit)
        )  # fmt: skip
        return [
            {"id": r.id, "order_id": r.order_id, "amount_cents": r.amount_cents, "created_at": r.created_at.isoformat()}
            for r in (await session.execute(stmt)).all()
        ]

    return await run_in_transaction(factory, query)
