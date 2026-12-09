import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex09_precision_recall import precision_recall  # noqa: E402


def test_perfect_escalation():
    assert precision_recall([True, False, True], [True, False, True]) == (1.0, 1.0)


def test_false_alarm_lowers_precision_only():
    # 2 escalated, 1 of them right; the 1 labelled escalation was caught
    assert precision_recall([True, True, False], [True, False, False]) == (0.5, 1.0)


def test_missed_escalation_lowers_recall_only():
    assert precision_recall([True, False, False, False], [True, True, False, False]) == (1.0, 0.5)


def test_zero_denominators_are_none():
    assert precision_recall([False, False], [False, False]) == (None, None)
    assert precision_recall([False, False], [True, False]) == (None, 0.0)


def test_lengths_must_match():
    with pytest.raises(ValueError):
        precision_recall([True], [True, False])
