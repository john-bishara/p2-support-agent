"""Refund requests with an idempotent ledger. A ledger row is a record of the decision: no money moves here.

standard -> ledger 'approved'; needs_approval -> ledger 'pending_approval' + single-use token (same transaction);
refused -> no ledger row. At most ONE active (approved or pending) refund per order: a request with another key
gets the existing row back. After a REJECTED refund, a new request on that order (a new session, so a new key) is never
auto-approved and never blocked for good: if the rules would grant it at all, it goes to the human-approval path
(pending + token), and the reviewer sees the earlier rejection (approvals list, audit row). A rules refusal still wins.
A same-key repeat gets the rejected row back ("already exists"). The order row is locked FOR UPDATE, so
concurrent requests for one order run one at a time; the unique (order_id, idempotency_key) constraint and the
partial unique index on active rows (migration 0002) are the DB backstop, used through ON CONFLICT DO NOTHING.
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.db.models import Order, RefundLedger
from support_v2.domain.approval_tokens import issue_token
from support_v2.domain.audit import AuditValue, record
from support_v2.domain.refund_rules import OrderView, evaluate_refund
from support_v2.domain.tx import SessionFactory, run_in_transaction

RefundStatus = Literal["approved", "pending_approval", "rejected", "reversed", "refused", "not_found"]
# A reversed refund (SA-19) still blocks the order: asking again answers "already exists", never a new approval.
ACTIVE_STATUSES = ("approved", "pending_approval", "reversed")
DUPLICATE_KEY = "duplicate request (same idempotency key)"
ALREADY_EXISTS = "refund already exists for order"


class RefundInvariantError(RuntimeError):
    """The insert hit a unique constraint, yet no conflicting row is visible. Should be impossible."""


@dataclass(frozen=True)
class RefundOutcome:
    status: RefundStatus
    ledger_id: int | None
    # plaintext, only on the request that created it; the caller decides who sees it. Kept out of repr/logs.
    approval_token: str | None = field(repr=False)
    reason: str = ""
    prior_rejected: int | None = None  # the latest rejected refund on this order, when this request escalated


def order_view(order: Order) -> OrderView:
    return OrderView(order.id, order.customer_id, order.status, order.amount_cents, order.delivered_at, order.note)


async def request_refund(
    factory: SessionFactory,
    customer_id: str,
    order_id: str,
    idempotency_key: str,
    today: date,
    *,
    now: datetime | None = None,
) -> RefundOutcome:
    """Request a full refund of the order. `today` drives the rules; `now` (UTC) stamps the token expiry."""
    moment = now or datetime.now(UTC)
    return await run_in_transaction(
        factory, lambda s: _request(s, customer_id, order_id, idempotency_key, today, moment)
    )


async def _request(
    session: AsyncSession, customer_id: str, order_id: str, key: str, today: date, now: datetime
) -> RefundOutcome:
    outcome = await _decide(session, customer_id, order_id, key, today, now)
    detail: dict[str, AuditValue] = {"order_id": order_id, "ledger_id": outcome.ledger_id, "result": outcome.status}
    if outcome.prior_rejected is not None:
        detail["prior_rejected"] = outcome.prior_rejected
    record(session, "refund.request", **detail)
    return outcome


async def _decide(
    session: AsyncSession, customer_id: str, order_id: str, key: str, today: date, now: datetime
) -> RefundOutcome:
    owned = select(Order).where(Order.id == order_id, Order.customer_id == customer_id).with_for_update()
    order = (await session.execute(owned.execution_options(populate_existing=True))).scalar_one_or_none()
    if order is None:
        return RefundOutcome("not_found", None, None)
    existing = await _find_by_key(session, order_id, key) or await _find_active(session, order_id)
    if existing is not None:
        return existing
    decision = evaluate_refund(order_view(order), today)
    if decision.kind == "refused":
        return RefundOutcome("refused", None, None, decision.reason)
    rejected = await _latest_rejected(session, order_id)
    status: RefundStatus = "approved" if decision.kind == "standard" and rejected is None else "pending_approval"
    ledger_id = await _insert_ledger(session, order_id, key, decision.amount_cents, status)
    if ledger_id is None:  # hit a unique backstop (the order lock normally prevents this)
        return await _conflicting_row(session, order_id, key)
    token = await issue_token(session, ledger_id, now) if status == "pending_approval" else None
    reason = decision.reason if rejected is None else prior_rejection_reason(rejected)
    return RefundOutcome(status, ledger_id, token, reason, prior_rejected=rejected)


def prior_rejection_reason(rejected_id: int) -> str:
    return f"an earlier refund for this order was rejected (refund {rejected_id}): a person decides"


async def _find_by_key(session: AsyncSession, order_id: str, key: str) -> RefundOutcome | None:
    stmt = select(RefundLedger).where(RefundLedger.order_id == order_id, RefundLedger.idempotency_key == key)
    return _outcome((await session.execute(stmt)).scalar_one_or_none(), DUPLICATE_KEY)


async def _find_active(session: AsyncSession, order_id: str) -> RefundOutcome | None:
    stmt = select(RefundLedger).where(RefundLedger.order_id == order_id, RefundLedger.status.in_(ACTIVE_STATUSES))
    return _outcome((await session.execute(stmt)).scalar_one_or_none(), ALREADY_EXISTS)


async def _latest_rejected(session: AsyncSession, order_id: str) -> int | None:
    stmt = (
        select(RefundLedger.id)
        .where(RefundLedger.order_id == order_id, RefundLedger.status == "rejected")
        .order_by(RefundLedger.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


def _outcome(row: RefundLedger | None, reason: str) -> RefundOutcome | None:
    if row is None:
        return None
    return RefundOutcome(row.status, row.id, None, reason)  # type: ignore[arg-type]


async def _conflicting_row(session: AsyncSession, order_id: str, key: str) -> RefundOutcome:
    found = await _find_by_key(session, order_id, key) or await _find_active(session, order_id)
    if found is None:
        raise RefundInvariantError(f"ledger insert for order {order_id} conflicted but no conflicting row is visible")
    return found


async def _insert_ledger(session: AsyncSession, order_id: str, key: str, amount_cents: int, status: str) -> int | None:
    stmt = (
        insert(RefundLedger)
        .values(
            order_id=order_id,
            idempotency_key=key,
            amount_cents=amount_cents,
            status=status,
            auto_approved=status == "approved",  # SA-19: only these may be reviewed or reversed as automatic
        )
        .on_conflict_do_nothing()  # any unique backstop: same key, or a second active refund for the order
        .returning(RefundLedger.id)
    )
    return (await session.execute(stmt)).scalar_one_or_none()
