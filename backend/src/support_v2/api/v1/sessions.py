"""Session tokens: demo login for the SYNTHETIC customers (P2V2_DEMO_LOGIN=1 only; otherwise those routes answer
404) and a token refresh for any valid session.

`POST /api/v1/sessions/demo {customer_id}` -> `{session_id, jwt, expires_in}`: a fresh random session id per login, so a
session belongs to one customer from its first WebSocket connect. `GET /api/v1/sessions/demo/customers` lists the
synthetic customers for the UI's picker: ids, tier and order ids only (no e-mail, no phone).
`POST /api/v1/sessions/refresh` (`Authorization: Bearer <current, unexpired session JWT>`) -> a new JWT for the SAME
session and customer, so an open chat never dies at `exp`. A session lives at most a day from its first login
(`auth_time`); after that the refresh answers 401 and the user logs in again. Only bad tokens are throttled, in a window
of their own (core/auth_throttle.py, class REFRESH); a valid token is never refused. Every refresh is audited; if the
audit row cannot be written the refresh answers 503.
SA-15: a refresh rotates the session's current jti (core/session_store.py), so the token it replaced stops working;
`POST /api/v1/sessions/logout` (Bearer) revokes the session. Redis down -> 503 (fail closed).
"""

import logging
import secrets
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.api.deps import get_session_factory, get_settings, limit_demo_address
from support_v2.core import session_store
from support_v2.core.auth_throttle import REFRESH, AuthThrottle, client_address, get_throttle
from support_v2.core.config import Settings
from support_v2.core.jwt_auth import AuthError, SessionClaims, issue_session_jwt, verify_session_jwt
from support_v2.core.redis_guard import GuardrailUnavailable
from support_v2.db.models import Customer, Order
from support_v2.domain.audit import record
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError, SessionFactory, run_in_transaction

router = APIRouter(prefix="/api/v1/sessions", tags=["sessions (demo)"])
log = logging.getLogger("support_v2.sessions")

SESSION_TTL_S = 3600
MAX_DEMO_CUSTOMERS = 50


def _unavailable() -> HTTPException:
    return HTTPException(503, "service unavailable: retry in a moment", headers={"Retry-After": "5"})


async def _remember(request: Request, token: str, secret: str) -> None:
    """Store the new token's jti as the session's current one (the app's Redis; minimal test apps have none)."""
    channel = getattr(request.app.state, "channel", None)
    if channel is None:
        return
    try:
        await session_store.remember(channel.redis, channel.redis_prefix, verify_session_jwt(token, secret))
    except GuardrailUnavailable:
        raise _unavailable() from None


async def _rotate(request: Request, old: SessionClaims, token: str, secret: str) -> bool:
    """Compare-and-set the session's jti from `old` to the new token's (review I2): False if `old` was retired or the
    session was revoked meanwhile, so a refresh racing a logout cannot revive the session."""
    channel = getattr(request.app.state, "channel", None)
    if channel is None:
        return True
    try:
        new = verify_session_jwt(token, secret)
        return await session_store.rotate(channel.redis, channel.redis_prefix, old, new)
    except GuardrailUnavailable:
        raise _unavailable() from None


async def _rotate_back(request: Request, old: SessionClaims, new: SessionClaims) -> None:
    """Undo a rotation whose audit row could not be written: the client still holds `old` and may retry. A compare-
    and-set too, so a logout that landed meanwhile stays."""
    channel = getattr(request.app.state, "channel", None)
    if channel is None:
        return
    try:
        await session_store.rotate(channel.redis, channel.redis_prefix, new, old)
    except GuardrailUnavailable:
        log.error("session=%s refresh: rotation could not be undone (Redis): the client must log in", old.session_id)


async def _current(request: Request, claims: SessionClaims) -> bool:
    channel = getattr(request.app.state, "channel", None)
    if channel is None:
        return True
    try:
        return await session_store.is_current(channel.redis, channel.redis_prefix, claims)
    except GuardrailUnavailable:
        raise _unavailable() from None


def require_demo(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not settings.demo_login:
        raise HTTPException(404, "not found")


class DemoLogin(BaseModel):
    customer_id: str = Field(min_length=1, max_length=32)


@router.post("/demo", dependencies=[Depends(require_demo), Depends(limit_demo_address)])
async def demo_login(
    body: DemoLogin,
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> dict[str, Any]:
    session_id = secrets.token_urlsafe(16)

    async def exists_and_audit(session: AsyncSession) -> bool:
        if await session.get(Customer, body.customer_id) is None:
            return False
        record(session, "session.demo_login", customer_id=body.customer_id, session_id=session_id)  # SA-04
        return True

    if not await run_in_transaction(factory, exists_and_audit):
        raise HTTPException(404, "unknown demo customer")
    token = issue_session_jwt(body.customer_id, session_id, settings.jwt_secret, ttl_s=SESSION_TTL_S)
    await _remember(request, token, settings.jwt_secret)
    return {"session_id": session_id, "jwt": token, "expires_in": SESSION_TTL_S}


@router.get("/demo/customers", dependencies=[Depends(require_demo)])
async def demo_customers(factory: Annotated[SessionFactory, Depends(get_session_factory)]) -> list[dict[str, Any]]:
    async def query(session: AsyncSession) -> list[dict[str, Any]]:
        customers = (
            await session.execute(select(Customer.id, Customer.tier).order_by(Customer.id).limit(MAX_DEMO_CUSTOMERS))
        ).all()
        orders = (await session.execute(select(Order.customer_id, Order.id).order_by(Order.id))).all()
        by_customer: dict[str, list[str]] = {}
        for customer_id, order_id in orders:
            by_customer.setdefault(customer_id, []).append(order_id)
        return [{"customer_id": c.id, "tier": c.tier, "order_ids": by_customer.get(c.id, [])} for c in customers]

    return await run_in_transaction(factory, query)


@router.post("/refresh")
async def refresh(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    throttle: Annotated[AuthThrottle, Depends(get_throttle)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    scheme, _, supplied = (authorization or "").partition(" ")
    try:
        if scheme.lower() != "bearer":
            raise AuthError("no bearer")
        claims = verify_session_jwt(supplied, settings.jwt_secret)
        if not await _current(request, claims):
            raise AuthError("retired or revoked session token")
        token = issue_session_jwt(
            claims.customer_id, claims.session_id, settings.jwt_secret, ttl_s=SESSION_TTL_S, auth_time=claims.auth_time
        )
    except (AuthError, ValueError):  # invalid/expired, or the session is a day old: log in again
        # Only a FAILING refresh is throttled: a signed token cannot be guessed, so a valid one is never refused
        # because someone else behind the same address sent garbage.
        route, address = "/api/v1/sessions/refresh", client_address(request)
        await throttle.check(REFRESH, route, address, supplied)
        await throttle.failed(REFRESH, route, address, supplied, "bad_session_token")
        detail = "session token invalid or expired: log in again"
        raise HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"}) from None

    # Rotate first, then audit what happened (re-review Minor 6): the row says "rotated" only for a real rotation.
    renewed = verify_session_jwt(token, settings.jwt_secret)
    rotated = await _rotate(request, claims, token, settings.jwt_secret)

    async def audit(session: AsyncSession) -> None:
        result = "rotated" if rotated else "refused"
        record(session, "session.refresh", customer_id=claims.customer_id, session_id=claims.session_id, result=result)

    try:
        await run_in_transaction(factory, audit)
    except (OutcomeUnknownError, DatabaseBusyError):  # an unaudited refresh is refused: the rotation is undone
        if rotated:
            await _rotate_back(request, claims, renewed)
        raise HTTPException(503, "database unavailable: retry in a moment", headers={"Retry-After": "2"}) from None
    if not rotated:  # retired, or a logout landed between the check and the rotation
        raise HTTPException(
            401, "session token invalid or expired: log in again", headers={"WWW-Authenticate": "Bearer"}
        )
    return {"session_id": claims.session_id, "jwt": token, "expires_in": renewed.expires_at - int(time.time())}


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    throttle: Annotated[AuthThrottle, Depends(get_throttle)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
    authorization: Annotated[str | None, Header()] = None,
) -> Response:
    """Revoke the bearer's session: every token of it stops working (SA-15). Failures are throttled like refresh."""
    scheme, _, supplied = (authorization or "").partition(" ")
    try:
        if scheme.lower() != "bearer":
            raise AuthError("no bearer")
        claims = verify_session_jwt(supplied, settings.jwt_secret)
    except AuthError:
        route, address = "/api/v1/sessions/logout", client_address(request)
        await throttle.check(REFRESH, route, address, supplied)
        await throttle.failed(REFRESH, route, address, supplied, "bad_session_token")
        raise HTTPException(401, "session token invalid or expired", headers={"WWW-Authenticate": "Bearer"}) from None
    channel = getattr(request.app.state, "channel", None)
    if channel is not None:
        try:
            await session_store.revoke(channel.redis, channel.redis_prefix, claims.session_id)
        except GuardrailUnavailable:
            raise _unavailable() from None

    async def audit(session: AsyncSession) -> None:
        record(session, "session.logout", customer_id=claims.customer_id, session_id=claims.session_id)

    try:
        await run_in_transaction(factory, audit)
    except (OutcomeUnknownError, DatabaseBusyError):  # the revocation stands; only the audit row is missing
        raise HTTPException(503, "database unavailable: retry in a moment", headers={"Retry-After": "2"}) from None
    return Response(status_code=204)
