"""Scores. Every result carries its n."""

from collections.abc import Sequence
from typing import Any

from sklearn.metrics import accuracy_score, f1_score  # type: ignore[import-untyped, unused-ignore]


def classification(y_true: Sequence[str], y_pred: Sequence[str]) -> dict[str, Any]:
    return {"n": len(y_true), "accuracy": round(float(accuracy_score(y_true, y_pred)), 4),
            "macro_f1": round(float(f1_score(y_true, y_pred, average="macro", zero_division=0)), 4)}


def oos_report(y_true: Sequence[str], y_pred: Sequence[str], oos: str = "oos") -> dict[str, Any]:
    pairs = list(zip(y_true, y_pred, strict=True))
    ins = [(t, p) for t, p in pairs if t != oos]
    out = [(t, p) for t, p in pairs if t == oos]
    predicted_oos = [(t, p) for t, p in pairs if p == oos]

    def ratio(a: int, b: int) -> float | None:
        return round(a / b, 4) if b else None

    return {
        "n": len(pairs), "n_in_scope": len(ins), "n_oos": len(out),
        "in_scope_accuracy": ratio(sum(t == p for t, p in ins), len(ins)),
        "oos_recall": ratio(sum(p == oos for _, p in out), len(out)),
        "oos_precision": ratio(sum(t == oos for t, _ in predicted_oos), len(predicted_oos)),
        "overall_accuracy": ratio(sum(t == p for t, p in pairs), len(pairs)),
        "in_scope_rejected_as_oos": ratio(sum(p == oos for _, p in ins), len(ins)),
    }
