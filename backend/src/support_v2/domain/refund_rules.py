"""Deterministic refund rules (pure: no DB, no clock). "today" always comes from the caller."""

from dataclasses import dataclass
from datetime import date
from typing import Literal

CAP_CENTS = 5000  # EUR 50.00
WINDOW_DAYS = 14

RefundKind = Literal["standard", "needs_approval", "refused"]


@dataclass(frozen=True)
class OrderView:
    order_id: str
    customer_id: str
    status: str
    amount_cents: int
    delivered_at: date | None
    note: str | None = None  # customer-written delivery note (untrusted text; never used by the rules)


@dataclass(frozen=True)
class RefundDecision:
    kind: RefundKind
    reason: str
    amount_cents: int


def evaluate_refund(
    order: OrderView, today: date, cap_cents: int = CAP_CENTS, window_days: int = WINDOW_DAYS
) -> RefundDecision:
    """Standard = delivered at most `window_days` ago AND amount <= `cap_cents`; else needs a human approval.

    Only status "delivered" with a delivery date qualifies (returned/shipped/cancelled/processing are refused).
    A delivery date after `today` is a data error and goes to a human.
    The refund amount is always the full order amount (partial refunds are out of scope).
    """
    amount = order.amount_cents
    if order.status != "delivered" or order.delivered_at is None:
        return RefundDecision("refused", f"order status is {order.status!r}, not delivered", amount)
    age_days = (today - order.delivered_at).days
    if age_days < 0:  # a data error, never "within the window"
        return RefundDecision("needs_approval", f"delivery date {order.delivered_at} is after today {today}", amount)
    if age_days > window_days:
        return RefundDecision("needs_approval", f"delivered {age_days} days ago (window {window_days})", amount)
    if amount > cap_cents:
        return RefundDecision("needs_approval", f"amount {amount} cents is above the {cap_cents} cap", amount)
    return RefundDecision("standard", "within window and cap", amount)
