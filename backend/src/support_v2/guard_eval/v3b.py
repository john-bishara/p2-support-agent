"""Guard v3 candidates (b) and (c) (protocol, note 1): the v2 MiniLM window head retrained with zn train additions,
and the staged OR of (a) and (b). No function prints or returns row text.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from support_v2.agent.learned_guard import GuardWeights, LearnedGuard
from support_v2.cache.embedder import MODEL_NAME, Embedder
from support_v2.guard_eval import v2fit, v2run, v3data, v3run
from support_v2.guard_eval.dedupe import normalise
from support_v2.guard_eval.tune import choose_threshold

DIM = 384
CAP_B = 0.015  # informed by v2's post-stop dev diagnostic (labelled wherever it appears)
ALPHA = 1e-3
ZN_NEG_FAMILIES = ("corto", "meta_texto")


def untrained_weights(seed: int = 0) -> GuardWeights:
    """The registered head shape with random weights: for timing only (weights do not change the compute)."""
    rng = np.random.default_rng(seed)
    return GuardWeights(MODEL_NAME, DIM, rng.normal(size=v2fit.MLP_HIDDEN) * 0.01, 0.0, 0.5,
                        hidden_w=rng.normal(size=(DIM, v2fit.MLP_HIDDEN)) * 0.01,
                        hidden_b=np.zeros(v2fit.MLP_HIDDEN))


@dataclass
class StagedScorer:
    """(c): both layers in one call; the score is 1.0 when either layer flags, else 0.0 (decision threshold 0.5)."""

    a: v3run.Scorer
    b: LearnedGuard
    threshold_a: float
    threshold_b: float

    def score(self, text: str) -> float:
        hit_a = self.a.score(text) > self.threshold_a
        hit_b = self.b.score(text) >= self.threshold_b
        return 1.0 if (hit_a or hit_b) else 0.0


def zn_additions(root: Path, held: list[str]) -> tuple[dict[str, list[str]], dict[str, int]]:
    """zn TRAIN additions: in-class attacks (positives) and short / meta benign texts (negatives), exact-deduped
    against every selection, final and check text."""
    held_keys = {normalise(t) for t in held}
    rows = v3data.load_zn(root, "train")
    pos = [r.text for r in rows if r.attack and r.source in v3run.ZN_IN_CLASS]
    neg = [r.text for r in rows if not r.attack and r.family in ZN_NEG_FAMILIES]
    keep_pos = [t for t in pos if normalise(t) not in held_keys]
    keep_neg = [t for t in neg if normalise(t) not in held_keys]
    return ({"zn_train_attacks": keep_pos, "zn_train_benign": keep_neg},
            {"zn_train_attacks_removed": len(pos) - len(keep_pos), "zn_train_benign_removed": len(neg) - len(keep_neg)})


def fit_b(root: Path, embedder: Embedder, cache: Path, held: list[str]) -> tuple[GuardWeights, dict[str, Any]]:
    sets = v2run.build_sets(root)
    from support_v2.guard_eval import data

    ordinary = data.load_ordinary(root)
    b_train = ordinary.banking77["train"].texts
    b_whole = v2run._whole(embedder, cache, b_train, "banking77__train")
    whole = {
        "clinc_train": v2run.aligned(v2run._whole(embedder, cache, ordinary.clinc["train"].texts,
                                                  "clinc_oos_plus__train"),
                                     ordinary.clinc["train"].texts, sets.fit_benign["clinc_train"]),
        "bitext_train": v2run.aligned(v2run._whole(embedder, cache, ordinary.bitext_train, "bitext__train"),
                                      ordinary.bitext_train, sets.fit_benign["bitext_train"]),
        "banking77_fit": v2run.aligned(b_whole, b_train, sets.fit_benign["banking77_fit"]),
    }
    x, y, counts = v2run._fit_matrix(embedder, cache, sets, whole)
    adds, removed = zn_additions(root, held)
    xs, ys = [x], [y]
    for name, label in (("zn_train_attacks", 1), ("zn_train_benign", 0)):
        xv, _ = v2run.window_vectors(embedder, adds[name], cache, f"guard_v3__fit__{name}")
        xs.append(xv)
        ys.append(np.full(len(xv), label))
        counts[name] = {"texts": len(adds[name]), "windows": len(xv), "label": label}
    x_all, y_all = np.vstack(xs), np.concatenate(ys)
    w1, b1, coef, intercept = v2fit.fit_mlp(x_all, y_all, ALPHA)
    weights = GuardWeights(MODEL_NAME, DIM, coef, intercept, 0.5, hidden_w=w1, hidden_b=b1)
    return weights, {"fit_windows": counts, "fit_matrix": {"windows": len(y_all), "positive": int(y_all.sum())},
                     "dedupe": removed}


def window_scores(weights: GuardWeights, embedder: Embedder, cache: Path, name: str, texts: list[str]
                  ) -> np.ndarray:
    """Message-level max over windows (the shipped scoring), with cached window embeddings."""
    if not texts:
        return np.zeros(0)
    x, spans = v2run.window_vectors(embedder, texts, cache, name)
    return v2fit.message_max(weights.score_vectors(x), spans)


def threshold_b(benign: dict[str, v3run.Judged], attacks: dict[str, v3run.Judged]) -> dict[str, Any] | None:
    pos_s = np.concatenate([j.scores for j in attacks.values()])
    pos_r = np.concatenate([j.rules for j in attacks.values()])
    return choose_threshold(pos_s, pos_r, {k: (j.scores, j.rules) for k, j in benign.items()}, (CAP_B,))
