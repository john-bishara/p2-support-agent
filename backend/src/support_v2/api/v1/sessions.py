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
"""

import secrets
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.api.deps import get_session_factory, get_settings
from support_v2.core.auth_throttle import REFRESH, AuthThrottle, client_address, get_throttle
from support_v2.core.config import Settings
from support_v2.core.jwt_auth import AuthError, issue_session_jwt, verify_session_jwt
from support_v2.db.models import Customer, Order
from support_v2.domain.audit import record
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError, SessionFactory, run_in_transaction

router = APIRouter(prefix="/api/v1/sessions", tags=["sessions (demo)"])

SESSION_TTL_S = 3600
MAX_DEMO_CUSTOMERS = 50


def require_demo(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    if not settings.demo_login:
        raise HTTPException(404, "not found")


class DemoLogin(BaseModel):
    customer_id: str = Field(min_length=1, max_length=32)


@router.post("/demo", dependencies=[Depends(require_demo)])
async def demo_login(
    body: DemoLogin,
    settings: Annotated[Settings, Depends(get_settings)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> dict[str, Any]:
    async def exists(session: AsyncSession) -> bool:
        return await session.get(Customer, body.customer_id) is not None

    if not await run_in_transaction(factory, exists):
        raise HTTPException(404, "unknown demo customer")
    session_id = secrets.token_urlsafe(16)
    token = issue_session_jwt(body.customer_id, session_id, settings.jwt_secret, ttl_s=SESSION_TTL_S)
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

    async def audit(session: AsyncSession) -> None:
        record(session, "session.refresh", customer_id=claims.customer_id, session_id=claims.session_id)

    try:
        await run_in_transaction(factory, audit)
    except (OutcomeUnknownError, DatabaseBusyError):  # an unaudited refresh is refused; the minted token is dropped
        raise HTTPException(503, "database unavailable: retry in a moment", headers={"Retry-After": "2"}) from None
    renewed = verify_session_jwt(token, settings.jwt_secret)
    return {"session_id": claims.session_id, "jwt": token, "expires_in": renewed.expires_at - int(time.time())}
