"""CLINC150 out-of-scope handling, chosen on the validation split only (DECISIONS, E2 protocol)."""

from collections.abc import Sequence
from typing import Any

import numpy as np

from support_v2.intent_eval.metrics import oos_report

THRESHOLDS = tuple(round(t, 2) for t in np.arange(0.05, 0.96, 0.01))


def apply_threshold(probs: np.ndarray, classes: Sequence[str], threshold: float, oos: str) -> list[str]:
    top = probs.argmax(axis=1)
    return [oos if probs[i, j] < threshold else str(classes[j]) for i, j in enumerate(top)]


def criterion(y_true: Sequence[str], y_pred: Sequence[str], oos: str) -> dict[str, Any]:
    r = oos_report(y_true, y_pred, oos)
    r["criterion"] = round(((r["in_scope_accuracy"] or 0) + (r["oos_recall"] or 0)) / 2, 4)
    return r


def choose(y_val: Sequence[str], dedicated_pred: Sequence[str], inscope_probs: np.ndarray,
           inscope_classes: Sequence[str], oos: str) -> dict[str, Any]:
    """(a) dedicated class vs (b) the best threshold on the in-scope model; mean(in-scope acc, oos recall)."""
    ded = criterion(y_val, dedicated_pred, oos)
    best_t, best = THRESHOLDS[0], None
    for t in THRESHOLDS:
        r = criterion(y_val, apply_threshold(inscope_probs, inscope_classes, t, oos), oos)
        if best is None or r["criterion"] > best["criterion"]:
            best_t, best = t, r
    assert best is not None
    use_threshold = best["criterion"] > ded["criterion"]
    return {"config": "threshold" if use_threshold else "dedicated_class",
            "threshold": best_t if use_threshold else None,
            "criterion": "mean of in-scope accuracy and oos recall on the validation split",
            "validation": {"dedicated_class": ded, "threshold": {**best, "threshold": best_t}}}
