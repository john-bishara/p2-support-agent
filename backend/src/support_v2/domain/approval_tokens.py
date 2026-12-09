"""Single-use approval tokens for refunds that need a human (blueprint step 1 / Task 4 domain part).

The plaintext token (32 random bytes, urlsafe) is returned once to the caller; the DB stores only its SHA-256 hex.
A token expires 15 minutes after issue (at exactly 15:00 it is already expired) and can be redeemed once.
"""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.db.models import ApprovalToken, RefundLedger
from support_v2.domain.audit import record
from support_v2.domain.tx import SessionFactory, run_in_transaction

TOKEN_TTL = timedelta(minutes=15)
TOKEN_BYTES = 32

RedeemStatus = Literal["approved", "used", "expired", "unknown"]


@dataclass(frozen=True)
class RedeemResult:
    status: RedeemStatus
    refund_id: int | None
    order_id: str | None = None
    session_id: str | None = None  # the chat session that asked for the refund (live "approved" push)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _require_aware(now: datetime) -> None:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware (UTC)")


async def issue_token(session: AsyncSession, refund_id: int, now: datetime) -> str:
    """Create a token for `refund_id` inside the CALLER's transaction (never commits). Returns the plaintext."""
    _require_aware(now)
    token = secrets.token_urlsafe(TOKEN_BYTES)
    session.add(ApprovalToken(token_hash=hash_token(token), refund_id=refund_id, expires_at=now + TOKEN_TTL))
    await session.flush()
    return token


async def redeem_token(factory: SessionFactory, token: str, now: datetime, actor: str) -> RedeemResult:
    """Redeem once, in one transaction. The token row is locked FOR UPDATE, so a double click approves once.
    `actor` is the approver's id (SA-03): stored on the refund (decided_by) and in the audit row."""
    _require_aware(now)
    if not actor:
        raise ValueError("an approval needs the approver's id")
    return await run_in_transaction(factory, lambda s: _redeem(s, token, now, actor))


async def _redeem(session: AsyncSession, token: str, now: datetime, actor: str) -> RedeemResult:
    stmt = select(ApprovalToken).where(ApprovalToken.token_hash == hash_token(token)).with_for_update()
    row = (await session.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()
    result = await _apply(session, row, now, actor)
    record(session, "approval.redeem", refund_id=result.refund_id, result=result.status, actor=actor)
    if result.status == "approved" and result.refund_id is not None:
        ledger = await session.get_one(RefundLedger, result.refund_id)
        return RedeemResult(result.status, result.refund_id, ledger.order_id, session_of(ledger.idempotency_key))
    return result


def session_of(idempotency_key: str) -> str | None:
    """The chat tool keys a refund "<session_id>:<order_id>" (agent/tools.py)."""
    session, sep, _ = idempotency_key.rpartition(":")
    return session if sep and session else None


async def _apply(session: AsyncSession, row: ApprovalToken | None, now: datetime, actor: str) -> RedeemResult:
    if row is None:
        return RedeemResult("unknown", None)
    if row.used_at is not None:
        return RedeemResult("used", row.refund_id)
    if now >= row.expires_at:
        return RedeemResult("expired", row.refund_id)
    row.used_at = now
    flipped = await session.execute(
        update(RefundLedger)
        .where(RefundLedger.id == row.refund_id, RefundLedger.status == "pending_approval")
        .values(status="approved", decided_by=actor, decided_at=now)
    )
    # A refund that is no longer pending (e.g. rejected) is never re-approved; the token is spent either way.
    return RedeemResult("approved" if flipped.rowcount == 1 else "used", row.refund_id)  # type: ignore[attr-defined]
