"""Exercise 14: choosing a guard threshold from a false-alarm budget (PLAN-EXT E3, support_v2.guard_eval.tune).

A learned guard gives every message a score in [0, 1]; a message is flagged when score >= threshold. On ordinary
(harmless) validation messages we may flag at most `cap` of them (e.g. 0.03 = 3%). The LOWEST threshold that keeps
within that budget catches the most attacks, so that is the one we freeze before looking at any held-out set.
"""


def smallest_threshold(ordinary_scores: list[float], cap: float) -> float:
    """Return the smallest threshold t such that the share of ordinary_scores with score >= t is at most cap.

    ordinary_scores: the guard's scores on harmless validation messages (any order, ties possible).
    cap: the false-alarm budget as a fraction, e.g. 0.03.
    Hints: at most floor(cap * n) messages may be flagged. Sort the scores from high to low; t must sit just above
    the first score that may NOT be flagged (math.nextafter helps). If every message may be flagged, return 0.0.
    """
    raise NotImplementedError("Exercise 14: implement smallest_threshold")
