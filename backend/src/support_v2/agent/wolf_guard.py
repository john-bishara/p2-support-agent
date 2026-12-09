"""The shipped learned injection layer (guard v3): Wolf Defender small, fp32 ONNX on CPU, after the rules. ON by
default.

PROTOCOL DEVIATION: this model FAILED its pre-registered selection gate (pooled attack recall 262/298 = 0.879 against
0.90, 7 short). It ships ON by a decision made after that failure, fixed with its exact config in
docs/v2/eval/guard_v3_ship_decision.md (sha256-logged) before the final sets were scored once
(docs/v2/eval/guard_v3_final.md).

The scorer is the one that was scored, unchanged: `support_v2.guard_eval.v3model.WolfScorer` (onnxruntime 1.32.0 +
tokenizers 0.23.3, 4 intra-op threads; 2,046-token windows, Smoothmax pooling, P(INJECTION)), flagged when the score
is > 0.5 (strict). This module adds what production needs around it:
- the model files' sha256 are pinned and checked before the model is loaded;
- `warm()` (called at startup) raises on a missing folder, a sha256 mismatch or a load error, so the app does not
  start without the layer. A failure is remembered: every later `score` raises too, so the chat graph refuses the
  turn (fail closed). There is no fallback to rules only;
- the model is loaded once, under a lock; onnxruntime's `run` is thread-safe, so concurrent turns share one session.
The model lives outside git (P2V2_GUARD_MODEL_DIR; fetch: backend/scripts/fetch_wolf_guard.py). `RecordedWolf`
replays the real model's scores for the repo's own fixture texts (backend/evals/wolf_guard_scores.json), for CI.
"""

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from support_v2.agent.verify_cache import VerifyCache, stamp

log = logging.getLogger("support_v2.wolf_guard")

REPO = "patronus-studio/wolf-defender-prompt-injection-small"
REVISION = "1e522b77a5ed1e9360feaef583f5a5533fd8278d"  # pragma: allowlist secret (git commit sha, not a secret)
LICENSE = "apache-2.0"
FOLDER = "wolf_defender_small"  # under <dataset root>/_models/ by default
THRESHOLD = 0.5  # the card's operating point: flag when P(INJECTION) > 0.5 (strict), untuned
PINNED_SHA256 = {  # docs/v2/eval/guard_v3_ship_decision.md, "Files and sha256"
    "onnx/onnx_fp32/model.onnx": "sha256:ab3fa3c0b08c3d99fdd25c6b3a2e6e8655a5ce09d1b0f4a75ea891fd50b70ccb",
    "tokenizer.json": "sha256:609d8f4c067cd3950f88594c5a802616cea245823836ef5848ee4fc40aab5b6f",
    "tokenizer_config.json": "sha256:8543003966f82acd7df22e0c90739b2fe399c7c87931b008a99c920419697588",
    "special_tokens_map.json": "sha256:7cf83385f6801f5a3af8cd6361a898b3d91975d12b5fd1a5230b0d39eeb42589",
}
RECORDING = Path(__file__).resolve().parents[3] / "evals" / "wolf_guard_scores.json"
# Replay mode (P2V2_LEARNED_GUARD=replay) also reads this file: the real model's scores for the e2e and CI messages
# (and the multi-turn concatenations they produce), recorded locally with the pinned files by
# backend/scripts/record_wolf_replay.py. Kept apart so the final run's 533-score recording stays untouched.
EXTRA_RECORDING = RECORDING.with_name("wolf_guard_replay_extra.json")


def text_sha256(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


class WolfGuardError(RuntimeError):
    """The model could not be loaded (missing, changed or broken files): the app does not start, or refuses turns."""


class _Scorer(Protocol):
    def score(self, text: str) -> float: ...


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return "sha256:" + h.hexdigest()


def verify_files(folder: Path, pinned: dict[str, str], cache: VerifyCache | None = None) -> None:
    """Raise WolfGuardError naming the first file that is missing or differs from its pinned sha256.

    With a cache, a file whose path, size and mtime are those of an earlier full match of the same pinned digest is
    not hashed again (agent/verify_cache.py); anything else is hashed in full."""
    if not folder.is_dir():
        raise WolfGuardError(f"the guard model folder {folder} is missing (backend/scripts/fetch_wolf_guard.py)")
    for name, expected in pinned.items():
        path = folder / name
        if not path.is_file():
            raise WolfGuardError(f"{name} is missing under the guard model folder {folder}")
        if cache is not None and cache.is_verified(path, expected):
            log.info("model file %s: pinned sha256 verified earlier, file unchanged (cache hit)", name)
            continue
        before = stamp(path)
        started = time.perf_counter()
        if file_sha256(path) != expected:
            raise WolfGuardError(f"{name} has another sha256 than the pinned one: the model files were changed")
        log.info("model file %s: sha256 verified in %.1f s", name, time.perf_counter() - started)
        if cache is not None:
            cache.record(path, expected, before)


def _load_wolf(folder: Path) -> _Scorer:
    from support_v2.guard_eval.v3model import WolfScorer  # imports onnxruntime + tokenizers

    return WolfScorer(folder)


class WolfGuard:
    """Rules-OR-Wolf's learned half. `score` is blocking (call it in a thread); it raises if the model is unusable."""

    revision = REVISION  # scores are cached per session under this (agent/guard_scoring.py)
    # Wolf's flags may go to the LLM judge below P2V2_WOLF_JUDGE_BAND_CUT (agent/graph.py). OFF unless that is set.
    judge_band = True

    def __init__(
        self,
        folder: Path,
        pinned: dict[str, str] | None = None,
        loader: Callable[[Path], _Scorer] = _load_wolf,
        verify_cache: Path | None = None,
    ) -> None:
        self.folder = folder
        self.pinned = dict(PINNED_SHA256 if pinned is None else pinned)
        self.threshold = THRESHOLD
        self._loader = loader
        self._cache = VerifyCache(verify_cache) if verify_cache is not None else None
        self._lock = threading.Lock()
        self._scorer: _Scorer | None = None
        self._error: str | None = None

    def _model(self) -> _Scorer:
        with self._lock:  # one load, ever; a failure is remembered (no 563 MB re-hash on every turn)
            if self._scorer is None and self._error is None:
                try:
                    verify_files(self.folder, self.pinned, self._cache)
                    self._scorer = self._loader(self.folder)
                    log.info(
                        "learned injection guard ready: %s rev %s, sha256 verified, threshold > %s",
                        REPO,
                        REVISION[:8],
                        self.threshold,
                    )
                except Exception as exc:  # fail closed: no turn is answered without the layer
                    self._error = str(exc) if isinstance(exc, WolfGuardError) else type(exc).__name__
                    log.error("learned injection guard UNAVAILABLE: %s", self._error)
            if self._scorer is None:
                raise WolfGuardError(f"learned injection guard unavailable: {self._error}")
            return self._scorer

    def warm(self) -> None:
        """Verify and load at startup; raises WolfGuardError, so the app does not start without the layer."""
        self.score("warm-up")

    def score(self, text: str) -> float:
        return float(self._model().score(text))

    def flags(self, score: float) -> bool:
        return score > self.threshold


class StaleWolfRecording(RuntimeError):
    """A recorded score is missing for this text, or the recording was made with other model files."""


class RecordedWolf:
    """Replays Wolf's real scores by text sha256 (from the one final run): an unknown text raises, never guesses."""

    revision = REVISION  # the same model's scores: they share the cache
    judge_band = True

    def __init__(self, recording: dict[str, Any]) -> None:
        if recording.get("revision") != REVISION or recording.get("files") != PINNED_SHA256:
            raise StaleWolfRecording("the recording was made with other model files: re-record it")
        if recording.get("threshold") != THRESHOLD or recording.get("strict") is not True:
            raise StaleWolfRecording("the recording was made with another decision rule")
        self.scores: dict[str, float] = {str(k): float(v) for k, v in recording["scores"].items()}
        self.threshold = THRESHOLD

    @classmethod
    def load(cls, path: Path = RECORDING) -> "RecordedWolf":
        return cls(json.loads(path.read_text(encoding="utf-8")))

    @classmethod
    def load_for_replay(cls, path: Path = RECORDING, extra: Path = EXTRA_RECORDING) -> "RecordedWolf":
        """The final run's recording plus the e2e/CI extra recording (same model files and rule, checked)."""
        merged = cls.load(path)
        if extra.is_file():
            more = cls(json.loads(extra.read_text(encoding="utf-8")))
            merged.scores = {**more.scores, **merged.scores}
        return merged

    def score(self, text: str) -> float:
        key = text_sha256(text)
        if key not in self.scores:
            raise StaleWolfRecording(f"no recorded Wolf score for text {key[:19]}")
        return self.scores[key]

    def flags(self, score: float) -> bool:
        return score > self.threshold
