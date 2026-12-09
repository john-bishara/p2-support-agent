"""Approvals API: a NAMED human approver redeems a single-use token to approve a pending refund.

Every approvals and admin call carries an approver token (core/approver_auth.py, SA-03): its subject is the approver
id, which is recorded on the refund (decided_by) and in the audit row. The shared ops bearer (P2V2_ADMIN_TOKEN) only
reads metrics (`require_admin`). Fails closed: with no P2V2_APPROVER_SIGNING_KEY every approver endpoint answers 503.

`POST /api/v1/approvals/redeem {"token": "..."}`: the token travels in the body, never in a URL, so no access or
error log (uvicorn, nginx, a proxy) can record it. Brute force is throttled (core/auth_throttle.py): the credential is
verified first for an approver token, so a valid one is never locked out (SA-21); the ops bearer meets the throttle
before it is compared (review #5); a wrong credential and an unknown or malformed approval
token count as failures; too many -> 429 with Retry-After. The token is never logged or echoed. The pending list shows
each refund's earlier rejections on the same order.
"""

import hmac
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, NoReturn

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Row, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.api.deps import get_session_factory, get_settings
from support_v2.channels.push import publish_decision
from support_v2.core.approver_auth import ApproverAuthError, verify_approver_token
from support_v2.core.auth_throttle import ADMIN, OPS, AuthThrottle, client_address, get_throttle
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


@dataclass(frozen=True)
class Approver:
    approver_id: str
    credential: str = field(repr=False)  # the supplied token: keys this approver's own guess window, never logged


async def _refuse(request: Request, throttle: AuthThrottle, supplied: str, message: str) -> NoReturn:
    """A failing credential: 429 if a window is full (checked before anything is revealed), else counted, 401."""
    address, route = client_address(request), _route(request)
    await throttle.check(ADMIN, route, address, supplied)
    await throttle.failed(ADMIN, route, address, supplied, "bad_bearer")
    raise HTTPException(401, message, headers={"WWW-Authenticate": "Bearer"})


async def require_admin(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    throttle: Annotated[AuthThrottle, Depends(get_throttle)],
    authorization: Annotated[str | None, Header()] = None,
) -> str:
    """The ops bearer (metrics only). Unlike an approver token it meets the throttle BEFORE the constant-time compare
    (review #5): with full windows the right bearer gets 429 too, so a guess past the cap reveals nothing. The cost
    is that a flood of bad guesses at metrics can hold metrics back for one window (its own windows: approver
    failures never do, re-review Minor 7), and that metrics need Redis; no approval depends on this bearer."""
    if not settings.admin_token:
        raise HTTPException(503, "admin endpoints disabled: set P2V2_ADMIN_TOKEN")
    scheme, _, supplied = (authorization or "").partition(" ")
    address, route = client_address(request), _route(request)
    await throttle.check(OPS, route, address, supplied)
    if scheme.lower() == "bearer" and hmac.compare_digest(supplied.encode(), settings.admin_token.encode()):
        return supplied
    await throttle.failed(OPS, route, address, supplied, "bad_bearer")
    raise HTTPException(401, "admin bearer token required", headers={"WWW-Authenticate": "Bearer"})


async def require_approver(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    throttle: Annotated[AuthThrottle, Depends(get_throttle)],
    authorization: Annotated[str | None, Header()] = None,
) -> Approver:
    """A named approver's token (SA-03). Verified first; only a failure meets the throttle (SA-21)."""
    if not settings.approver_signing_key:
        raise HTTPException(503, "approver endpoints disabled: set P2V2_APPROVER_SIGNING_KEY")
    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() == "bearer" and supplied:
        try:
            claims = verify_approver_token(supplied, settings.approver_signing_key, settings.approver_id_set())
        except ApproverAuthError:
            pass
        else:
            return Approver(claims.approver_id, supplied)
    await _refuse(request, throttle, supplied, "approver token required")


class Redeem(BaseModel):
    token: str = Field(max_length=64)


@router.post("/redeem")
async def redeem(
    body: Redeem,
    request: Request,
    approver: Annotated[Approver, Depends(require_approver)],
    throttle: Annotated[AuthThrottle, Depends(get_throttle)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> dict[str, object]:
    token, bearer, route = body.token, approver.credential, _route(request)
    # This approver's own guess window only: failures by others never block him (SA-21).
    await throttle.check(ADMIN, route, client_address(request), bearer, credential_only=True)
    if not TOKEN_SHAPE.fullmatch(token):  # junk never reaches Postgres, but it is a guess: counted
        await throttle.failed(ADMIN, route, client_address(request), bearer, "malformed_token")
        raise HTTPException(404, _MESSAGE_FOR_STATUS["unknown"])
    try:
        # Real UTC time, as at issue: token lifetimes never use the business clock (P2V2_REFERENCE_DATE).
        result = await redeem_token(factory, token, datetime.now(UTC), approver.approver_id)
    except OutcomeUnknownError:
        raise HTTPException(503, "outcome unknown: check the refund state before retrying") from None
    except DatabaseBusyError:
        raise HTTPException(503, "database busy: retry in a moment", headers={"Retry-After": "2"}) from None
    if result.status == "approved":
        await publish_decision(request, result.session_id, result.refund_id, result.order_id, "approved")
        return {"status": "approved", "refund_id": result.refund_id}
    if result.status == "unknown":
        await throttle.failed(ADMIN, route, client_address(request), bearer, "unknown_token")
    raise HTTPException(_HTTP_FOR_STATUS[result.status], _MESSAGE_FOR_STATUS[result.status])


@router.get("", dependencies=[Depends(require_approver)])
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
