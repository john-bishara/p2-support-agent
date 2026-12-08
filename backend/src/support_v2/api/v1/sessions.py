"""Demo login for the SYNTHETIC customers (P2V2_DEMO_LOGIN=1 only; otherwise every route answers 404).

`POST /api/v1/sessions/demo {customer_id}` -> `{session_id, jwt, expires_in}`: a fresh random session id per login, so a
session belongs to one customer from its first WebSocket connect. `GET /api/v1/sessions/demo/customers` lists the
synthetic customers for the UI's picker: ids, tier and order ids only (no e-mail, no phone).
"""

import secrets
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.api.deps import get_session_factory, get_settings
from support_v2.core.config import Settings
from support_v2.core.jwt_auth import issue_session_jwt
from support_v2.db.models import Customer, Order
from support_v2.domain.tx import SessionFactory, run_in_transaction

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
