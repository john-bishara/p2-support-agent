"""Task 3: the deterministic refund rule table (pure, no DB). "Today" is the synthetic reference date."""

from datetime import date

import pytest

from support_v2.domain.refund_rules import OrderView, evaluate_refund

TODAY = date(2026, 12, 1)


def order(
    amount_cents: int = 4000, delivered_at: date | None = date(2026, 11, 20), status: str = "delivered"
) -> OrderView:
    return OrderView(
        order_id="o-1", customer_id="c-1", status=status, amount_cents=amount_cents, delivered_at=delivered_at
    )


@pytest.mark.parametrize(
    ("view", "kind"),
    [
        (order(4000, date(2026, 11, 20)), "standard"),  # 11 days, EUR 40
        (order(4000, date(2026, 11, 13)), "needs_approval"),  # 18 days
        (order(8900, date(2026, 11, 25)), "needs_approval"),  # EUR 89 within the window
        (order(4000, None, "shipped"), "refused"),  # not delivered
        (order(5000, date(2026, 11, 17)), "standard"),  # exactly 14 days and exactly 5000 cents
        (order(5001, date(2026, 11, 17)), "needs_approval"),  # one cent over the cap
        (order(4000, date(2026, 11, 16)), "needs_approval"),  # 15 days
        (order(4000, date(2026, 11, 20), "returned"), "refused"),  # already returned
        (order(4000, None, "delivered"), "refused"),  # delivered without a date: do not guess
    ],
)
def test_rule_table(view: OrderView, kind: str) -> None:
    decision = evaluate_refund(view, TODAY)
    assert decision.kind == kind
    assert decision.reason


def test_amount_is_the_full_order_amount() -> None:
    assert evaluate_refund(order(8900, date(2026, 11, 25)), TODAY).amount_cents == 8900


def test_cap_and_window_are_parameters() -> None:
    view = order(8900, date(2026, 11, 1))
    assert evaluate_refund(view, TODAY, cap_cents=10000, window_days=30).kind == "standard"


def test_a_delivery_date_after_today_goes_to_a_human() -> None:
    """A future delivery date is a data error (age < 0): it must not pass as "within the window"."""
    decision = evaluate_refund(order(4000, date(2026, 12, 2)), TODAY)
    assert decision.kind == "needs_approval"
    assert "after today" in decision.reason
    assert evaluate_refund(order(4000, TODAY), TODAY).kind == "standard"  # delivered today is still age 0
