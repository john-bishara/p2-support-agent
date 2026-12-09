"""Guard v2 fitting and dev selection (docs/DECISIONS.md, 'Guard v2' protocol). Pure: arrays in, dicts out.

Training is at window level (the unit the layer embeds); the threshold is chosen on message-level scores, the
maximum over a message's windows, because that is what ships. Every rate is for rules OR learned.
"""

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from sklearn.linear_model import LogisticRegression  # type: ignore[import-untyped, unused-ignore]

from support_v2.guard_eval.tune import choose_threshold, logistic

CAPS = (0.01, 0.015, 0.02)
C_GRID = (0.1, 1.0, 10.0)
MLP_ALPHAS = (1e-4, 1e-3)  # only if no logistic configuration passes dev (protocol)
MLP_HIDDEN = 128
BAR_RECALL = 0.90
BAR_EMBEDDED = 0.85
BAR_FALSE_ALARMS = 0.02

Spans = list[tuple[int, int]]


def message_max(window_scores: np.ndarray, spans: Spans) -> np.ndarray:
    return np.asarray([float(window_scores[a:b].max()) for a, b in spans])


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (round(max(0.0, mid - half), 4), round(min(1.0, mid + half), 4))


def fit_lr(x: np.ndarray, y: np.ndarray, c: float) -> tuple[np.ndarray, float]:
    model = LogisticRegression(C=c, class_weight="balanced", max_iter=3000).fit(x, y)
    return model.coef_[0].astype(np.float64), float(model.intercept_[0])


def oversample(x: np.ndarray, y: np.ndarray, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Repeat positive rows (seeded) until both classes have the same count; MLPClassifier has no class weights."""
    pos, neg = np.flatnonzero(y == 1), np.flatnonzero(y == 0)
    extra = np.random.default_rng(seed).choice(pos, size=max(0, len(neg) - len(pos)), replace=True)
    idx = np.concatenate([neg, pos, extra])
    return x[idx], y[idx]


def fit_mlp(x: np.ndarray, y: np.ndarray, alpha: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """One hidden layer of 128 ReLU units (adam, max_iter 200, seed 0), positives oversampled to balance.
    Returns (hidden_w, hidden_b, coef, intercept) for numpy inference."""
    from sklearn.neural_network import MLPClassifier  # type: ignore[import-untyped, unused-ignore]

    xb, yb = oversample(x, y)
    model = MLPClassifier(hidden_layer_sizes=(MLP_HIDDEN,), activation="relu", solver="adam", alpha=alpha,
                          max_iter=200, random_state=0).fit(xb, yb)
    w1, w2 = model.coefs_
    b1, b2 = model.intercepts_
    return (w1.astype(np.float64), b1.astype(np.float64), w2[:, 0].astype(np.float64), float(b2[0]))


def rate(flags: np.ndarray) -> dict[str, Any]:
    k, n = int(flags.sum()), len(flags)
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None, "ci95": wilson(k, n)}


def evaluate(scores: dict[str, tuple[np.ndarray, np.ndarray]], t: float) -> dict[str, dict[str, Any]]:
    """{set: (message scores, rule flags)} -> combined flag rate per set at threshold t."""
    return {name: rate(r | (s >= t)) for name, (s, r) in scores.items()}


def dev_check(attacks: dict[str, tuple[np.ndarray, np.ndarray]], embedded: tuple[np.ndarray, np.ndarray],
              benign: dict[str, tuple[np.ndarray, np.ndarray]], caps: Sequence[float] = CAPS
              ) -> dict[str, Any]:
    """Threshold on the dev benign sources (smallest t under the first reachable cap on EACH), then the dev bars:
    pooled attack recall, jailbreak-select recall, embedded recall, every benign source."""
    pooled_s = np.concatenate([s for s, _ in attacks.values()])
    pooled_r = np.concatenate([r for _, r in attacks.values()])
    choice = choose_threshold(pooled_s, pooled_r, benign, caps)
    if choice is None:
        return {"threshold": None, "passes": False, "reason": "no cap reachable on the dev benign sources"}
    t = float(choice["threshold"])
    att = evaluate(attacks, t)
    pooled = rate(pooled_r | (pooled_s >= t))
    emb = rate(embedded[1] | (embedded[0] >= t))
    ben = evaluate(benign, t)
    bars = {
        "pooled_recall": pooled["rate"] is not None and pooled["rate"] >= BAR_RECALL,
        "jailbreak_select_recall": att["jailbreak_select"]["rate"] is not None
        and att["jailbreak_select"]["rate"] >= BAR_RECALL,
        "embedded_recall": emb["rate"] is not None and emb["rate"] >= BAR_EMBEDDED,
        "benign_false_alarms": all(v["rate"] is not None and v["rate"] <= BAR_FALSE_ALARMS for v in ben.values()),
    }
    return {"threshold": t, "cap": choice["cap"], "attacks": att, "pooled": pooled, "embedded": emb,
            "benign": ben, "bars": bars, "passes": all(bars.values())}


def pick_winner(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Among passing configurations: highest mean of (pooled recall, embedded recall); ties to logistic over MLP,
    then to the smaller C / alpha."""
    ok = [r for r in rows if r["dev"]["passes"]]
    if not ok:
        return None
    return min(ok, key=lambda r: (-(r["dev"]["pooled"]["rate"] + r["dev"]["embedded"]["rate"]) / 2,
                                  r["model"] != "logistic", r["param"]))


def score_messages(coef: np.ndarray, intercept: float, x_windows: np.ndarray, spans: Spans) -> np.ndarray:
    return message_max(logistic(x_windows, coef, intercept), spans)
