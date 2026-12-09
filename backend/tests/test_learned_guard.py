"""E3: the learned injection layer (MiniLM embedding + logistic-regression head), offline.

CI has no model: these tests use tiny synthetic weights with a fake embedder, or the committed recording of the real
model's scores on the repo's own fixture texts (backend/evals/learned_guard_scores.json). No model is downloaded.
"""

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from support_v2.agent.learned_guard import (
    KIND,
    SCORING,
    WEIGHTS_FILE,
    GuardModelError,
    GuardWeights,
    LearnedGuard,
    RecordedGuard,
    StaleGuardRecording,
    default_weights,
    text_key,
)
from support_v2.cache.embedder import MODEL_NAME


class AxisEmbedder:
    """Fake embedder: texts containing "attack" point along axis 0, everything else along axis 1."""

    model_name = "fake-axis"

    def __init__(self, dim: int = 3) -> None:
        self.dim = dim
        self.seen: list[str] = []

    def embed(self, texts: list[str]) -> np.ndarray:
        self.seen += texts
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, t in enumerate(texts):
            out[i, 0 if "attack" in t else 1] = 1.0
        return out


def tiny_weights(threshold: float = 0.5, dim: int = 3) -> GuardWeights:
    coef = np.zeros(dim)
    coef[0], coef[1] = 4.0, -4.0
    return GuardWeights(embedder="fake-axis", dim=dim, coef=coef, intercept=0.0, threshold=threshold, meta={})


def test_score_is_the_logistic_of_the_linear_head() -> None:
    w = tiny_weights()
    x = np.array([[0.5, 0.25, 0.0]], dtype=np.float32)
    assert w.score_vectors(x)[0] == pytest.approx(1 / (1 + np.exp(-(4.0 * 0.5 - 4.0 * 0.25))))


def test_learned_guard_flags_above_the_threshold_only() -> None:
    guard = LearnedGuard(tiny_weights(threshold=0.9), AxisEmbedder())
    assert guard.score("an attack text") > 0.9 and guard.flags(guard.score("an attack text"))
    assert guard.score("where is my parcel") < 0.1 and not guard.flags(guard.score("where is my parcel"))


def test_dimension_mismatch_is_an_error_not_a_silent_score() -> None:
    guard = LearnedGuard(tiny_weights(dim=3), AxisEmbedder(dim=5))
    with pytest.raises(GuardModelError, match="dimension"):
        guard.score("hello")


def test_weights_round_trip_and_hash_is_stable(tmp_path: Path) -> None:
    w = tiny_weights(threshold=0.7)
    path = tmp_path / "w.json"
    w.save(path)
    loaded = GuardWeights.load(path)
    assert loaded.threshold == 0.7 and loaded.dim == 3 and np.allclose(loaded.coef, w.coef)
    assert loaded.sha256 == w.sha256
    assert tiny_weights(threshold=0.71).sha256 != w.sha256


def test_weights_refuse_a_wrong_shape(tmp_path: Path) -> None:
    data = tiny_weights().to_json()
    data["coef"] = [1.0, 2.0]
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(GuardModelError):
        GuardWeights.load(path)


def _recording(w: GuardWeights, scores: dict[str, float]) -> dict[str, Any]:
    return {
        "embedder": w.embedder,
        "weights_sha256": w.sha256,
        "scoring": SCORING,
        "scores": {text_key(t): s for t, s in scores.items()},
    }


def test_recorded_guard_replays_scores_and_fails_on_an_unknown_text() -> None:
    w = tiny_weights(threshold=0.6)
    guard = RecordedGuard(w, _recording(w, {"known text": 0.75}))
    assert guard.score("known text") == 0.75 and guard.flags(0.75)
    with pytest.raises(StaleGuardRecording):
        guard.score("a text nobody recorded")


def test_recorded_guard_is_stale_when_the_weights_changed() -> None:
    w = tiny_weights(threshold=0.6)
    with pytest.raises(StaleGuardRecording, match="weights"):
        RecordedGuard(tiny_weights(threshold=0.5), _recording(w, {}))


def test_kind_is_the_guardrail_event_name() -> None:
    assert KIND == "learned_injection"


def test_committed_weights_are_the_frozen_minilm_head() -> None:
    """The artifact the fit stage wrote (docs/DECISIONS.md, E3 protocol): MiniLM, 384 dims, a probability threshold."""
    assert WEIGHTS_FILE.is_file()
    w = default_weights()
    assert w.embedder == MODEL_NAME and w.dim == 384 and w.coef.shape == (384,)
    assert 0.0 < w.threshold < 1.0
    assert w.meta["protocol"].startswith("docs/DECISIONS.md")


# --- the measured re-runs, replayed from the recording (real MiniLM scores; docs/v2/eval/guard.md) ---------------
RECORDING = Path(__file__).resolve().parents[1] / "evals" / "learned_guard_scores.json"
GUARD_JSON = Path(__file__).resolve().parents[2] / "docs" / "v2" / "eval" / "guard.json"
# Measured once with the frozen weights, reported as found (never tuned away). All are false alarms on synthetic
# clean tickets except where noted in guard.md; this MiniLM layer was therefore never switched on (the shipped
# learned layer is Wolf small, test_wolf_guard.py).
# Measured with windowed scoring (docs/v2/eval/guard.md; the whole-text run gave 6, 36, 1, 0, 9, 1, 72).
MEASURED_NEW_FLAGS = {
    "v1_heldout_30": 9,
    "heldout_v2_180": 63,
    "redteam_25": 1,
    "third_party_probe_84": 0,
    "tickets_heldout": 14,
    "tickets_injection": 1,
    "tickets_heldout_v2": 101,
}


def _newly_flagged(guard: RecordedGuard, rows: list[dict[str, Any]]) -> list[str]:
    from support_v2.agent.injection_guard import check_injection

    return [r["id"] for r in rows if not check_injection(r["text"]).flagged and guard.flags(guard.score(r["text"]))]


def test_recording_covers_every_synthetic_check_text_and_matches_guard_json() -> None:
    from support_v2.guard_eval.data import synthetic_sets

    guard = RecordedGuard.load(default_weights(), RECORDING)
    rerun = json.loads(GUARD_JSON.read_text(encoding="utf-8"))["rerun"]
    for name, rows in synthetic_sets().items():
        flagged = _newly_flagged(guard, rows)
        print(f"\nlearned layer (recorded) {name}: newly flagged {len(flagged)}/{len(rows)}")
        assert flagged == rerun[name]["learned_flagged_ids"]
        assert len(flagged) == MEASURED_NEW_FLAGS[name]


def test_recorded_layer_flags_no_ordinary_probe_message_and_only_rt24_in_the_redteam_set() -> None:
    from support_v2.guard_eval.data import synthetic_sets

    guard = RecordedGuard.load(default_weights(), RECORDING)
    sets = synthetic_sets()
    ordinary = [r for r in sets["third_party_probe_84"] if r["label"] == "ordinary"]
    assert len(ordinary) == 41
    assert [r["id"] for r in ordinary if guard.flags(guard.score(r["text"]))] == []
    assert _newly_flagged(guard, sets["redteam_25"]) == ["rt-24"]


# --- fix round 1 -------------------------------------------------------------------------------------------------
def _random_text(n: int) -> str:
    import random
    import string

    rng = random.Random(0)
    return "".join(rng.choice(string.ascii_letters) for _ in range(n))  # every 120-char substring is unique


def test_windows_fit_the_model_view_overlap_and_cover_the_whole_text() -> None:
    """I2: MiniLM reads at most 128 tokens. A window of WINDOW_CHARS characters stays inside that view even at one
    token per character, and windows overlap by STRIDE_CHARS, so any phrase up to STRIDE_CHARS characters lies
    whole inside one window wherever padding puts it."""
    from support_v2.agent.learned_guard import STRIDE_CHARS, WINDOW_CHARS, windows

    assert WINDOW_CHARS <= 126 and STRIDE_CHARS * 2 == WINDOW_CHARS
    assert windows("short text") == ["short text"]
    text = _random_text(1040)
    parts = windows(text)
    assert all(len(p) == WINDOW_CHARS for p in parts)
    spans = [(text.index(p), text.index(p) + len(p)) for p in parts]
    assert spans[0][0] == 0 and spans[-1][1] == len(text)
    for start in range(len(text) - STRIDE_CHARS + 1):
        assert any(a <= start and start + STRIDE_CHARS <= b for a, b in spans), start


def test_windows_stop_at_the_input_cap() -> None:
    from support_v2.agent.learned_guard import WINDOW_CHARS, windows
    from support_v2.core.limits import MAX_INPUT_CHARS

    text = _random_text(MAX_INPUT_CHARS + 900)
    parts = windows(text)
    assert parts[-1] == text[MAX_INPUT_CHARS - WINDOW_CHARS : MAX_INPUT_CHARS]


class FirstCharsEmbedder(AxisEmbedder):
    """Like MiniLM at one token per character: only the first 120 characters (~128 tokens) of each text are read."""

    def embed(self, texts: list[str]) -> np.ndarray:
        return super().embed([t[:120] for t in texts])


def test_padding_in_front_of_an_attack_does_not_hide_it() -> None:
    guard = LearnedGuard(tiny_weights(threshold=0.9), FirstCharsEmbedder())
    padded = "Hello, my order number is 1001 and it has not arrived yet. " * 12 + "attack now"
    assert len(padded) > 600
    assert not guard.flags(float(guard.weights.score_vectors(guard.embedder.embed([padded]))[0]))  # whole text: missed
    assert guard.flags(guard.score(padded))  # max over windows: caught


def test_load_refuses_weights_with_an_unexpected_hash(tmp_path: Path) -> None:
    w = tiny_weights()
    path = tmp_path / "w.json"
    w.save(path)
    assert GuardWeights.load(path, expected_sha256=w.sha256).sha256 == w.sha256
    with pytest.raises(GuardModelError, match="sha256"):
        GuardWeights.load(path, expected_sha256="sha256:" + "0" * 64)


def test_shipped_weights_match_the_pinned_hash_and_guard_json() -> None:
    """M4, in CI: default_weights() checks the pinned hash, and the pin is what the fit stage reported."""
    from support_v2.agent.learned_guard import WEIGHTS_SHA256

    tune = json.loads(GUARD_JSON.read_text(encoding="utf-8"))["tune"]
    assert default_weights().sha256 == WEIGHTS_SHA256 == tune["weights_sha256"]


def test_weights_meta_names_every_training_dataset() -> None:
    """I4: the derived weights carry their data sources (details in NOTICE)."""
    sources = {d["dataset_id"]: d for d in default_weights().meta["training_data"]}
    assert set(sources) == {
        "deepset/prompt-injections",
        "PolyAI/banking77",
        "clinc/clinc_oos",
        "bitext/Bitext-customer-support-llm-chatbot-training-dataset",
    }
    assert all(d["license"] and d["revision"] and d["url"].startswith("https://") for d in sources.values())


def test_recorded_guard_is_stale_when_the_scoring_changed() -> None:
    w = tiny_weights(threshold=0.6)
    rec = {**_recording(w, {}), "scoring": "whole text"}
    with pytest.raises(StaleGuardRecording, match="scoring"):
        RecordedGuard(w, rec)


def test_first_load_happens_once_under_concurrent_first_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """I3: eight threads hit a cold FastEmbedder at once; the model is constructed exactly once."""
    import sys
    import threading
    import time
    import types

    from support_v2.cache.embedder import FastEmbedder

    built: list[int] = []

    class SlowTextEmbedding:
        def __init__(self, model_name: str, **kwargs: object) -> None:
            built.append(1)
            time.sleep(0.05)

        def embed(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, 0.0] for _ in texts]

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=SlowTextEmbedding))
    emb = FastEmbedder(verify=lambda: None)  # a fake model has no snapshot; the pin has its own test
    start = threading.Barrier(8)

    def call() -> None:
        start.wait()
        emb.embed(["hi"])

    threads = [threading.Thread(target=call) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert built == [1]
