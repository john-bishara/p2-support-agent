import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex14_threshold_selection import smallest_threshold  # noqa: E402

SCORES = [i / 100 for i in range(100)]  # 0.00 .. 0.99


def _share_flagged(scores: list[float], t: float) -> float:
    return sum(s >= t for s in scores) / len(scores)


def test_three_percent_of_100_allows_exactly_three_flags():
    t = smallest_threshold(SCORES, 0.03)
    assert _share_flagged(SCORES, t) == 0.03
    assert 0.96 < t <= 0.97


def test_it_is_the_smallest_such_threshold():
    t = smallest_threshold(SCORES, 0.03)
    assert _share_flagged(SCORES, math.nextafter(t, -math.inf)) > 0.03  # any lower t flags too many


def test_ties_cannot_be_split():
    scores = [0.9, 0.9, 0.9, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1]
    t = smallest_threshold(scores, 0.2)  # 2 flags allowed, but three messages share 0.9
    assert _share_flagged(scores, t) <= 0.2
    assert t > 0.9


def test_a_full_budget_flags_everything():
    assert smallest_threshold([0.2, 0.4], 1.0) == 0.0
