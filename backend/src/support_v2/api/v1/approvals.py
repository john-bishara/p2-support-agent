"""Approvals API: a human (admin bearer) redeems a single-use token to approve a pending refund.

`POST /api/v1/approvals/redeem {"token": "..."}`: the token travels in the body, never in a URL, so no access or
error log (uvicorn, nginx, a proxy) can record it. Fails closed: with no P2V2_ADMIN_TOKEN configured every endpoint
answers 503. Brute force is throttled (core/auth_throttle.py): a wrong bearer and an unknown or malformed token count
as failures, per client address, per bearer and across the whole admin class; too many -> 429 with Retry-After.
The token is never logged or echoed. The pending list shows each refund's earlier rejections on the same order.
"""

import hmac
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Row, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.api.deps import get_session_factory, get_settings
from support_v2.core.auth_throttle import ADMIN, AuthThrottle, client_address, get_throttle
from support_v2.core.config import Settings
from support_v2.db.models import ApprovalToken, RefundLedger
from support_v2.domain.approval_tokens import redeem_token
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError, SessionFactory, run_in_transaction

router = APIRouter(prefix="/api/v1/approvals", tags=["approvals"])

TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_-]{43}")  # 32 random bytes, urlsafe base64 without padding
_HTTP_FOR_STATUS = {"used": 409, "expired": 410, "unknown": 404}
_MESSAGE_FOR_STATUS = {"used": "token already used", "expired": "token expired", "unknown": "token not found"}


def _route(request: Request) -> str:
    route = request.scope.get("route")
    return str(getattr(route, "path", request.url.path))


async def require_admin(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    throttle: Annotated[AuthThrottle, Depends(get_throttle)],
    authorization: Annotated[str | None, Header()] = None,
) -> str:
    """Check the admin bearer (throttled). Returns the supplied bearer so a handler can count token failures on it."""
    if not settings.admin_token:
        raise HTTPException(503, "admin endpoints disabled: set P2V2_ADMIN_TOKEN")
    scheme, _, supplied = (authorization or "").partition(" ")
    address, route = client_address(request), _route(request)
    await throttle.check(ADMIN, route, address, supplied)
    if scheme.lower() != "bearer" or not hmac.compare_digest(supplied.encode(), settings.admin_token.encode()):
        await throttle.failed(ADMIN, route, address, supplied, "bad_bearer")
        raise HTTPException(401, "admin bearer token required", headers={"WWW-Authenticate": "Bearer"})
    return supplied


class Redeem(BaseModel):
    token: str = Field(max_length=64)


@router.post("/redeem")
async def redeem(
    body: Redeem,
    request: Request,
    bearer: Annotated[str, Depends(require_admin)],
    throttle: Annotated[AuthThrottle, Depends(get_throttle)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> dict[str, object]:
    token = body.token
    if not TOKEN_SHAPE.fullmatch(token):  # junk never reaches Postgres, but it is a guess: counted
        await throttle.failed(ADMIN, _route(request), client_address(request), bearer, "malformed_token")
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
    if result.status == "unknown":
        await throttle.failed(ADMIN, _route(request), client_address(request), bearer, "unknown_token")
    raise HTTPException(_HTTP_FOR_STATUS[result.status], _MESSAGE_FOR_STATUS[result.status])


@router.get("", dependencies=[Depends(require_admin)])
async def list_pending(factory: Annotated[SessionFactory, Depends(get_session_factory)]) -> list[dict[str, object]]:
    try:
        rows, rejected = await run_in_transaction(factory, _pending_with_rejections)
    except (OutcomeUnknownError, DatabaseBusyError):
        raise HTTPException(503, "database unavailable: retry in a moment", headers={"Retry-After": "2"}) from None
    return [
        {"id": r.id, "order_id": r.order_id, "amount_cents": r.amount_cents,
         "created_at": r.created_at.isoformat(), "expires_at": r.expires_at.isoformat() if r.expires_at else None,
         "prior_rejected_refund_ids": rejected.get(r.order_id, [])}
        for r in rows
    ]  # fmt: skip


async def _pending_with_rejections(
    session: AsyncSession,
) -> tuple[Sequence[Row[int, str, int, datetime, datetime]], dict[str, list[int]]]:
    """Pending refunds, and per order the refunds an admin rejected before (the reviewer must see them)."""
    rows = await _pending_rows(session)
    orders = {r.order_id for r in rows}
    rejected: dict[str, list[int]] = {}
    if orders:
        stmt = (
            select(RefundLedger.order_id, RefundLedger.id)
            .where(RefundLedger.order_id.in_(orders), RefundLedger.status == "rejected")
            .order_by(RefundLedger.id)
        )
        for order_id, refund_id in (await session.execute(stmt)).all():
            rejected.setdefault(order_id, []).append(refund_id)
    return rows, rejected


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
