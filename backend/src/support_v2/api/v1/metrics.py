"""`GET /api/v1/metrics`: aggregates over stored turns (synthetic data). Empty data gives null rates, not zeros.

Sources: `messages` (assistant rows: cache hits, cost) and the `chat.turn` audit rows (latency, guardrail kinds,
tool calls), plus webhook event states. Counts only: no text, no customer ids. Behind the admin bearer (with the
same brute-force throttle as the approvals API): the aggregates scan whole tables, so they are not public.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.api.deps import get_session_factory
from support_v2.api.v1.approvals import require_admin
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError, SessionFactory, run_in_transaction

router = APIRouter(prefix="/api/v1", tags=["metrics"], dependencies=[Depends(require_admin)])

_TURNS = text(
    "SELECT count(*), percentile_cont(0.5) WITHIN GROUP (ORDER BY (detail->>'latency_ms')::int) "
    "FROM audit_log WHERE event = 'chat.turn'"
)
_COUNTS = text(
    "SELECT key, sum(value::int) FROM audit_log, jsonb_each_text(detail -> CAST(:field AS text)) "
    "WHERE event = 'chat.turn' GROUP BY key ORDER BY key"
)
_MESSAGES = text(
    "SELECT count(*), count(*) FILTER (WHERE cache_hit), coalesce(sum(cost_usd), 0) FROM messages "
    "WHERE role = 'assistant'"
)
_WEBHOOKS = text("SELECT status, count(*) FROM webhook_events GROUP BY status ORDER BY status")


@router.get("/metrics")
async def metrics(factory: Annotated[SessionFactory, Depends(get_session_factory)]) -> dict[str, Any]:
    try:
        return await run_in_transaction(factory, _collect)
    except (OutcomeUnknownError, DatabaseBusyError):
        raise HTTPException(503, "database unavailable: retry in a moment", headers={"Retry-After": "2"}) from None


async def _counts(session: AsyncSession, field: str) -> dict[str, int]:
    rows = await session.execute(_COUNTS, {"field": field})
    return {str(k): int(v) for k, v in rows}


async def _collect(session: AsyncSession) -> dict[str, Any]:
    turns, p50 = (await session.execute(_TURNS)).one()
    replies, hits, cost = (await session.execute(_MESSAGES)).one()
    tools = await _counts(session, "tools")
    webhooks = {str(s): int(n) for s, n in await session.execute(_WEBHOOKS)}
    return {
        "synthetic_data": True,
        "turns": int(turns),
        "cache_hit_rate": round(hits / replies, 4) if replies else None,
        "guardrail_events": await _counts(session, "guardrails"),
        "tool_calls": {"total": sum(tools.values()), "by_tool": tools},
        "total_cost_usd": round(float(cost), 6),
        "p50_latency_ms": round(float(p50), 1) if p50 is not None else None,
        "webhook_events": webhooks,
    }
