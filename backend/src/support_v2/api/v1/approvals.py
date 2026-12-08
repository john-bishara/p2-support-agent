"""Approvals API: a human (admin bearer) redeems a single-use token to approve a pending refund.

Fails closed: with no P2V2_ADMIN_TOKEN configured both endpoints answer 503. The token is never logged or echoed.
"""

import hmac
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import Row, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.api.deps import get_session_factory, get_settings
from support_v2.core.config import Settings
from support_v2.db.models import ApprovalToken, RefundLedger
from support_v2.domain.approval_tokens import redeem_token
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError, SessionFactory, run_in_transaction

router = APIRouter(prefix="/api/v1/approvals", tags=["approvals"])

TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_-]{43}")  # 32 random bytes, urlsafe base64 without padding
_HTTP_FOR_STATUS = {"used": 409, "expired": 410, "unknown": 404}
_MESSAGE_FOR_STATUS = {"used": "token already used", "expired": "token expired", "unknown": "token not found"}


def require_admin(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    if not settings.admin_token:
        raise HTTPException(503, "approvals disabled: set P2V2_ADMIN_TOKEN")
    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(supplied.encode(), settings.admin_token.encode()):
        raise HTTPException(401, "admin bearer token required", headers={"WWW-Authenticate": "Bearer"})


@router.post("/{token}", dependencies=[Depends(require_admin)])
async def redeem(token: str, factory: Annotated[SessionFactory, Depends(get_session_factory)]) -> dict[str, object]:
    if not TOKEN_SHAPE.fullmatch(token):
        raise HTTPException(404, _MESSAGE_FOR_STATUS["unknown"])
    try:
        # Real UTC time, as at issue: token lifetimes never use the business clock (P2V2_REFERENCE_DATE).
        result = await redeem_token(factory, token, datetime.now(UTC))
    except OutcomeUnknownError:
        raise HTTPException(503, "outcome unknown: check the refund state before retrying") from None
    except DatabaseBusyError:
        raise HTTPException(503, "database busy: retry in a moment", headers={"Retry-After": "2"}) from None
    if result.status == "approved":
        return {"status": "approved", "refund_id": result.refund_id}
    raise HTTPException(_HTTP_FOR_STATUS[result.status], _MESSAGE_FOR_STATUS[result.status])


@router.get("", dependencies=[Depends(require_admin)])
async def list_pending(factory: Annotated[SessionFactory, Depends(get_session_factory)]) -> list[dict[str, object]]:
    try:
        rows = await run_in_transaction(factory, _pending_rows)
    except (OutcomeUnknownError, DatabaseBusyError):
        raise HTTPException(503, "database unavailable: retry in a moment", headers={"Retry-After": "2"}) from None
    return [
        {"id": r.id, "order_id": r.order_id, "amount_cents": r.amount_cents,
         "created_at": r.created_at.isoformat(), "expires_at": r.expires_at.isoformat() if r.expires_at else None}
        for r in rows
    ]  # fmt: skip


async def _pending_rows(session: AsyncSession) -> Sequence[Row[int, str, int, datetime, datetime]]:
    stmt = (
        select(
            RefundLedger.id,
            RefundLedger.order_id,
            RefundLedger.amount_cents,
            RefundLedger.created_at,
            func.max(ApprovalToken.expires_at).label("expires_at"),
        )
        .outerjoin(ApprovalToken, (ApprovalToken.refund_id == RefundLedger.id) & ApprovalToken.used_at.is_(None))
        .where(RefundLedger.status == "pending_approval")
        .group_by(RefundLedger.id)
        .order_by(RefundLedger.created_at, RefundLedger.id)
    )
    return (await session.execute(stmt)).all()
