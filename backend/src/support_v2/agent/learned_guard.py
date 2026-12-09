"""Learned injection layer (PLAN-EXT E3): the stack's MiniLM embedding plus a frozen logistic-regression head.

It runs only on messages the deterministic rules (injection_guard.py) let through, and targets instruction-override
and jailbreak phrasings the rules do not list. Inference is plain numpy: score = sigmoid(w . x + b), flagged if
score >= threshold. MiniLM reads at most 128 tokens, so a message is scored as the MAXIMUM over overlapping windows
of WINDOW_CHARS characters (inside the model's view even at one token per character) with stride STRIDE_CHARS: padding
in front of an attack cannot push it out of view (review I2). Held-out A (0.92) was measured on whole texts, before
windows; see docs/v2/eval/guard.md.

The weights, intercept and threshold were fitted and chosen once by backend/evals/guard_eval.py under the protocol
in docs/DECISIONS.md (E3) and are stored as JSON next to this file (no pickle, no sklearn at runtime).
The embedder is the policy cache's FastEmbedder instance, so the layer adds no model and no image size.

`RecordedGuard` replays the real model's scores for fixed fixture texts (CI has no model), the way v1 replays its
recorded LLM answers: an unknown text or changed weights raise instead of guessing.
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from support_v2.cache.embedder import Embedder
from support_v2.core.limits import MAX_INPUT_CHARS

WEIGHTS_FILE = Path(__file__).parent / "learned_guard.json"
# The frozen fit (docs/v2/eval/guard.json tune.weights_sha256); checked on every load (review M4).
WEIGHTS_SHA256 = "sha256:c98a5aef93aacdd5a404cc0730090bad05c72011bebab7363a03bdb5e9bdeed2"
KIND = "learned_injection"
WINDOW_CHARS = 120
STRIDE_CHARS = 60
SCORING = f"max over {WINDOW_CHARS}-char windows, stride {STRIDE_CHARS}, first {MAX_INPUT_CHARS} chars"


def window_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of each overlapping window over the first MAX_INPUT_CHARS characters; the last one ends at the
    end of the (capped) text."""
    n = min(len(text), MAX_INPUT_CHARS)
    if n <= WINDOW_CHARS:
        return [(0, n)]
    starts = list(range(0, n - WINDOW_CHARS + 1, STRIDE_CHARS))
    if starts[-1] != n - WINDOW_CHARS:
        starts.append(n - WINDOW_CHARS)
    return [(s, s + WINDOW_CHARS) for s in starts]


def windows(text: str) -> list[str]:
    """The texts of window_spans: what the layer embeds and scores."""
    return [text[a:b] for a, b in window_spans(text)]


class GuardModelError(RuntimeError):
    """The weights or the embedder do not fit together (wrong shape or dimension)."""


class StaleGuardRecording(RuntimeError):
    """A recorded score is missing for this text, or was recorded with other weights."""


class InjectionScorer(Protocol):
    def score(self, text: str) -> float: ...

    def flags(self, score: float) -> bool: ...


def text_key(text: str) -> str:
    """"sha256:<hex>" (the prefix keeps hash lists out of the secret scanner's high-entropy check)."""
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class GuardWeights:
    embedder: str
    dim: int
    coef: np.ndarray
    intercept: float
    threshold: float
    meta: dict[str, Any] = field(default_factory=dict)
    # Optional hidden layer (guard v2's MLP head): h = relu(x @ hidden_w + hidden_b), then coef/intercept on h.
    hidden_w: np.ndarray | None = None
    hidden_b: np.ndarray | None = None

    def __post_init__(self) -> None:
        width = self.dim
        if self.hidden_w is not None or self.hidden_b is not None:
            fits = (self.hidden_w is not None and self.hidden_b is not None and self.hidden_w.ndim == 2
                    and self.hidden_w.shape[0] == self.dim and self.hidden_b.shape == (self.hidden_w.shape[1],))
            if not fits or self.hidden_w is None:
                raise GuardModelError("the hidden layer's weights and bias do not fit the embedding dimension")
            width = self.hidden_w.shape[1]
        if self.coef.shape != (width,):
            raise GuardModelError(f"coef has shape {self.coef.shape}, expected ({width},)")
        if not 0.0 < self.threshold < 1.0:
            raise GuardModelError(f"threshold {self.threshold} is not a probability in (0, 1)")

    def score_vectors(self, x: np.ndarray) -> np.ndarray:
        if x.ndim != 2 or x.shape[1] != self.dim:
            raise GuardModelError(f"embedding dimension {x.shape[-1]} does not match the weights ({self.dim})")
        h = x.astype(np.float64)
        if self.hidden_w is not None and self.hidden_b is not None:
            h = np.maximum(h @ self.hidden_w + self.hidden_b, 0.0)
        logits = h @ self.coef + self.intercept
        out: np.ndarray = 1.0 / (1.0 + np.exp(-np.clip(logits, -500, 500)))
        return out

    @property
    def sha256(self) -> str:
        """Hash of what decides a verdict (embedder, coef, intercept, threshold); meta is not part of it."""
        core = {k: v for k, v in self.to_json().items() if k != "meta"}
        return "sha256:" + hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"embedder": self.embedder, "dim": self.dim, "coef": [float(c) for c in self.coef],
                               "intercept": float(self.intercept), "threshold": float(self.threshold)}
        if self.hidden_w is not None and self.hidden_b is not None:  # absent for a logistic head: its sha is unchanged
            out["hidden_w"] = [[float(v) for v in row] for row in self.hidden_w]
            out["hidden_b"] = [float(v) for v in self.hidden_b]
        out["meta"] = self.meta
        return out

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(self.to_json(), indent=1) + "\n", encoding="utf-8", newline="\n")

    @classmethod
    def load(cls, path: Path, expected_sha256: str | None = None) -> "GuardWeights":
        data = json.loads(path.read_text(encoding="utf-8"))
        weights = cls(embedder=str(data["embedder"]), dim=int(data["dim"]),
                      coef=np.asarray(data["coef"], dtype=float), intercept=float(data["intercept"]),
                      threshold=float(data["threshold"]), meta=dict(data.get("meta") or {}),
                      hidden_w=np.asarray(data["hidden_w"], dtype=float) if "hidden_w" in data else None,
                      hidden_b=np.asarray(data["hidden_b"], dtype=float) if "hidden_b" in data else None)
        if expected_sha256 is not None and weights.sha256 != expected_sha256:
            raise GuardModelError(f"{path.name} has sha256 {weights.sha256[:19]}..., expected the frozen fit "
                                  f"{expected_sha256[:19]}...: the weights were changed")
        return weights


def default_weights() -> GuardWeights:
    return GuardWeights.load(WEIGHTS_FILE, expected_sha256=WEIGHTS_SHA256)


class LearnedGuard:
    """Embeds the windows of one text (blocking: call it in a thread) and scores them with the frozen head."""

    def __init__(self, weights: GuardWeights, embedder: Embedder) -> None:
        name = getattr(embedder, "model_name", None)
        if name is not None and name != weights.embedder:
            raise GuardModelError(f"the weights were fitted on {weights.embedder}, the embedder is {name}")
        self.weights = weights
        self.embedder = embedder
        self.threshold = weights.threshold

    def score(self, text: str) -> float:
        return float(np.max(self.weights.score_vectors(self.embedder.embed(windows(text)))))

    def warm(self) -> None:
        """Load the model and check the dimension once, at startup (raises GuardModelError on a mismatch)."""
        self.score("warm-up")

    def flags(self, score: float) -> bool:
        return score >= self.threshold


class RecordedGuard:
    """Replays real-model scores by text sha256 (backend/evals/learned_guard_scores.json)."""

    def __init__(self, weights: GuardWeights, recording: dict[str, Any]) -> None:
        if recording.get("weights_sha256") != weights.sha256 or recording.get("embedder") != weights.embedder:
            raise StaleGuardRecording("the recording was made with other weights or another embedder: re-record it")
        if recording.get("scoring") != SCORING:
            raise StaleGuardRecording(f"the recording used scoring {recording.get('scoring')!r}, not {SCORING!r}")
        self.scores: dict[str, float] = {str(k): float(v) for k, v in recording["scores"].items()}
        self.threshold = weights.threshold

    @classmethod
    def load(cls, weights: GuardWeights, path: Path) -> "RecordedGuard":
        return cls(weights, json.loads(path.read_text(encoding="utf-8")))

    def score(self, text: str) -> float:
        key = text_key(text)
        if key not in self.scores:
            raise StaleGuardRecording(f"no recorded learned-guard score for text {key[:19]}")
        return self.scores[key]

    def flags(self, score: float) -> bool:
        return score >= self.threshold
