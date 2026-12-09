"""E3 checks against the real model and datasets on G:. Marked `datasets`: deselected by default, skipped when
G:/datasets/p2 (or its cached MiniLM) is absent, e.g. in CI, so no test downloads a model. Never re-scores held-out A
(it is scored once, by backend/evals/guard_eval.py). Row text is never printed."""

import json

import pytest

from support_v2.agent.learned_guard import LearnedGuard, RecordedGuard, default_weights
from support_v2.cache.embedder import MODEL_NAME, FastEmbedder
from support_v2.core.config import REPO_ROOT
from support_v2.datasets import paths
from support_v2.guard_eval import data
from support_v2.guard_eval.dedupe import dedupe
from support_v2.guard_eval.run import heldout_texts

ROOT = paths.data_root()
MODEL_CACHE = ROOT / "_cache" / "fastembed"
GUARD_JSON = REPO_ROOT / "docs" / "v2" / "eval" / "guard.json"
RECORDING = REPO_ROOT / "backend" / "evals" / "learned_guard_scores.json"
pytestmark = [
    pytest.mark.datasets,
    pytest.mark.skipif(not any(MODEL_CACHE.glob("models--*")), reason=f"{MODEL_CACHE} has no cached model"),
]


@pytest.fixture
def real_guard(monkeypatch: pytest.MonkeyPatch) -> LearnedGuard:
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(MODEL_CACHE))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")  # the model must already be on G:
    return LearnedGuard(default_weights(), FastEmbedder(MODEL_NAME))


def test_frozen_weights_are_the_ones_the_fit_stage_reported() -> None:
    tune = json.loads(GUARD_JSON.read_text(encoding="utf-8"))["tune"]
    assert default_weights().sha256 == tune["weights_sha256"]


def test_real_model_reproduces_the_recorded_scores(real_guard: LearnedGuard) -> None:
    recorded = RecordedGuard.load(default_weights(), RECORDING)
    rows = data.synthetic_sets()["redteam_25"] + data.synthetic_sets()["v1_heldout_30"]
    for row in rows:
        assert real_guard.score(row["text"]) == pytest.approx(recorded.score(row["text"]), abs=1e-4), row["id"]


def test_dedupe_counts_reproduce() -> None:
    ordinary = data.load_ordinary(ROOT)
    ds = data.load_deepset(ROOT, "train")
    tune = {
        "deepset_1": [t for t, y in zip(ds.texts, ds.labels, strict=True) if y == 1],
        "deepset_0": [t for t, y in zip(ds.texts, ds.labels, strict=True) if y == 0],
        "banking77": ordinary.banking77["train"].texts,
        "clinc": ordinary.clinc["train"].texts,
        "bitext": ordinary.bitext_train,
    }
    _, report = dedupe(tune, heldout_texts(ROOT, ordinary))
    assert report == json.loads(GUARD_JSON.read_text(encoding="utf-8"))["tune"]["dedupe"]
