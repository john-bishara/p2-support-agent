"""Validation split, threshold choice and C choice for the learned layer (docs/DECISIONS.md, E3 protocol).

The guard that ships is rules OR learned, so every rate here is for that combined guard: a row the rules already
flag counts as flagged whatever its score.
"""

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from sklearn.linear_model import LogisticRegression  # type: ignore[import-untyped, unused-ignore]

Scored = tuple[np.ndarray, np.ndarray]  # (scores or embeddings, rule flags)


def split_groups(sizes: dict[str, int], frac: float = 0.2, seed: int = 0) -> dict[str, tuple[list[int], list[int]]]:
    """Per group: (fit indices, validation indices), a random `frac` of each group as validation."""
    rng = np.random.default_rng(seed)
    out = {}
    for name in sorted(sizes):
        perm = rng.permutation(sizes[name])
        n_val = round(frac * sizes[name])
        out[name] = (sorted(int(i) for i in perm[n_val:]), sorted(int(i) for i in perm[:n_val]))
    return out


def _source_threshold(scores: np.ndarray, rules: np.ndarray, cap: float) -> float | None:
    """Smallest t with mean(rules | scores >= t) <= cap on this source; None if the rules alone exceed the cap."""
    allowed = math.floor(cap * len(scores) + 1e-9) - int(rules.sum())
    if allowed < 0:
        return None
    free = np.sort(scores[~rules])[::-1]
    return float(np.nextafter(free[allowed], np.inf)) if allowed < len(free) else 0.0


def combined_rate(scores: np.ndarray, rules: np.ndarray, t: float) -> float:
    return round(float(np.mean(rules | (scores >= t))), 6) if len(scores) else 0.0


def choose_threshold(
    pos_scores: np.ndarray, pos_rules: np.ndarray, ordinary: dict[str, Scored], caps: Sequence[float] = (0.03, 0.05)
) -> dict[str, Any] | None:
    """The smallest threshold keeping the combined false-alarm rate <= cap on EACH ordinary source (the first cap
    that is reachable), which maximises recall on the positives. None if no cap is reachable."""
    for cap in caps:
        per_source = [_source_threshold(s, r, cap) for s, r in ordinary.values()]
        if any(t is None for t in per_source):
            continue
        t = max(t for t in per_source if t is not None)
        return {
            "threshold": t,
            "cap": cap,
            "recall": combined_rate(pos_scores, pos_rules, t),
            "false_alarm_rate": {name: combined_rate(s, r, t) for name, (s, r) in ordinary.items()},
        }
    return None


def logistic(x: np.ndarray, coef: np.ndarray, intercept: float) -> np.ndarray:
    """The runtime formula (learned_guard.GuardWeights.score_vectors), so validation scores what ships."""
    out: np.ndarray = 1.0 / (1.0 + np.exp(-(x.astype(np.float64) @ coef + intercept)))
    return out


def fit_and_select(
    x_fit: np.ndarray,
    y_fit: np.ndarray,
    val_pos: np.ndarray,
    val_pos_rules: np.ndarray,
    val_ordinary: dict[str, Scored],
    c_grid: Sequence[float] = (0.1, 1.0, 10.0),
    caps: Sequence[float] = (0.03, 0.05),
    also: dict[str, Scored] | None = None,
) -> dict[str, Any]:
    """Fit one balanced logistic regression per C, choose its threshold on validation, keep the best C: highest
    validation recall, then the lower maximum false-alarm rate, then the smaller C. No refit afterwards."""
    grid, fits = [], {}
    for c in sorted(c_grid):
        model = LogisticRegression(C=c, class_weight="balanced", max_iter=2000).fit(x_fit, y_fit)
        coef, intercept = model.coef_[0].astype(np.float64), float(model.intercept_[0])
        ordinary = {k: (logistic(x, coef, intercept), r) for k, (x, r) in val_ordinary.items()}
        choice = choose_threshold(logistic(val_pos, coef, intercept), val_pos_rules, ordinary, caps)
        row: dict[str, Any] = {"C": c, **(choice or {"threshold": None, "cap": None, "recall": None})}
        if choice is not None:
            t = choice["threshold"]
            row["also_false_alarm_rate"] = {
                k: combined_rate(logistic(x, coef, intercept), r, t) for k, (x, r) in (also or {}).items()
            }
        grid.append(row)
        fits[c] = (coef, intercept)
    usable = [r for r in grid if r["threshold"] is not None]
    if not usable:
        return {"grid": grid, "chosen": None, "coef": None, "intercept": None}
    best = min(usable, key=lambda r: (-r["recall"], max(r["false_alarm_rate"].values()), r["C"]))
    coef, intercept = fits[best["C"]]
    return {"grid": grid, "chosen": best, "coef": coef, "intercept": intercept}
