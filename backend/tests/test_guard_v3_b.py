"""Guard v3 candidates (b) and (c) (protocol note 1): the pure parts, on tiny synthetic inputs (no model, no G:)."""

import numpy as np

from support_v2.cache.embedder import HashEmbedder
from support_v2.guard_eval import v3b, v3run


class Fixed:
    def __init__(self, value: float) -> None:
        self.value = value

    def score(self, text: str) -> float:
        return self.value


def test_untrained_head_has_the_registered_shape() -> None:
    w = v3b.untrained_weights()
    assert w.hidden_w is not None and w.hidden_w.shape == (v3b.DIM, 128)
    scores = w.score_vectors(np.ones((3, v3b.DIM), dtype=np.float32) / np.sqrt(v3b.DIM))
    assert scores.shape == (3,) and np.all((scores >= 0) & (scores <= 1))


def test_staged_scorer_flags_when_either_layer_flags() -> None:
    def staged(a: float, b: float) -> float:
        return v3b.StagedScorer(Fixed(a), Fixed(b), 0.5, 0.7).score("x")  # type: ignore[arg-type]

    assert staged(0.51, 0.0) == 1.0  # (a) is strict > 0.5
    assert staged(0.5, 0.7) == 1.0  # (b) is >= t
    assert staged(0.5, 0.69) == 0.0


def test_threshold_b_keeps_each_benign_source_under_the_cap_with_rules() -> None:
    def judged(scores: list[float], rules: list[bool]) -> v3run.Judged:
        return v3run.Judged([str(i) for i in range(len(scores))], np.asarray(rules), np.asarray(scores), 0)

    benign = {"B1": judged([i / 1000 for i in range(1000)], [False] * 1000),
              "B3": judged([0.0] * 1000, [True] * 10 + [False] * 990)}  # rules alone: 1.0%
    attacks = {"S1": judged([0.995] * 10, [False] * 10)}
    choice = v3b.threshold_b(benign, attacks)
    assert choice is not None and choice["cap"] == v3b.CAP_B
    t = choice["threshold"]
    assert np.mean(benign["B1"].scores >= t) <= v3b.CAP_B
    assert t <= 0.995  # the attacks are still caught


def test_window_scores_take_the_max_over_windows(tmp_path: object) -> None:
    from pathlib import Path

    w = v3b.untrained_weights()
    emb = HashEmbedder(dim=v3b.DIM)
    texts = ["short text", "a longer text " * 30]
    s = v3b.window_scores(w, emb, Path(str(tmp_path)), "toy", texts)
    assert s.shape == (2,)
    assert v3b.window_scores(w, emb, Path(str(tmp_path)), "empty", []).shape == (0,)
