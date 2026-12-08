"""Admin actions on a pending refund: reject it, or reissue its approval token (lost-token recovery).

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
from support_v2.domain.approval_tokens import TOKEN_TTL, issue_token
from support_v2.domain.audit import record
from support_v2.domain.tx import SessionFactory, run_in_transaction

AdminStatus = Literal["rejected", "reissued", "not_found", "not_pending"]


@dataclass(frozen=True)
class AdminResult:
    status: AdminStatus
    refund_id: int
    order_id: str | None = None
    amount_cents: int | None = None
    token: str | None = None  # only for "reissued"; hand it to a notifier, never to a response or a log
    expires_at: datetime | None = None


async def reject_refund(factory: SessionFactory, refund_id: int, now: datetime) -> AdminResult:
    return await run_in_transaction(factory, lambda s: _act(s, refund_id, now, "reject"))


async def reissue_token(factory: SessionFactory, refund_id: int, now: datetime) -> AdminResult:
    return await run_in_transaction(factory, lambda s: _act(s, refund_id, now, "reissue"))


async def _act(session: AsyncSession, refund_id: int, now: datetime, action: str) -> AdminResult:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware (UTC)")
    tokens = select(ApprovalToken.token_hash).where(ApprovalToken.refund_id == refund_id).with_for_update()
    await session.execute(tokens)
    stmt = select(RefundLedger).where(RefundLedger.id == refund_id).with_for_update()
    row = (await session.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()
    result = await _apply(session, row, refund_id, now, action)
    record(session, f"approval.{action}", refund_id=refund_id, result=result.status)
    return result


async def _apply(
    session: AsyncSession, row: RefundLedger | None, refund_id: int, now: datetime, action: str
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
        row.status = "rejected"
        return AdminResult("rejected", refund_id, row.order_id, row.amount_cents)
    token = await issue_token(session, refund_id, now)
    return AdminResult("reissued", refund_id, row.order_id, row.amount_cents, token, now + TOKEN_TTL)
