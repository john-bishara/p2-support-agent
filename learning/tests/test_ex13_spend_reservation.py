import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex13_spend_reservation import may_call  # noqa: E402


def test_a_call_that_fits_may_start():
    assert may_call(spent_usd=0.50, held_usd=0.10, worst_case_usd=0.20, max_cost_usd=1.00) is True


def test_exactly_at_the_cap_is_allowed():
    assert may_call(spent_usd=0.50, held_usd=0.25, worst_case_usd=0.25, max_cost_usd=1.00) is True


def test_held_reservations_count_even_before_they_are_spent():
    assert may_call(spent_usd=0.50, held_usd=0.40, worst_case_usd=0.20, max_cost_usd=1.00) is False
