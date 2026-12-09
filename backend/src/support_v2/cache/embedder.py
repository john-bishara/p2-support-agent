"""Embedders. `embed` returns an L2-normalised float32 matrix (one row per text), so cosine = dot product."""

import hashlib
import os
import re
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import numpy as np

MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"  # DESIGN.md ruling 2
# SA-22: fastembed serves MODEL_NAME from this Hugging Face repo; the snapshot it downloaded must be this revision with
# these files (sha256 of the snapshot in the evals' cache, <datasets>/_cache/fastembed). fastembed has no revision
# argument, so the pin is checked on disk after the download and before the model is loaded, like the Wolf files.
EMBEDDER_REPO_DIR = "models--Qdrant--paraphrase-multilingual-MiniLM-L12-v2-onnx-Q"
EMBEDDER_REVISION = "faf4aa4225822f3bc6376869cb1164e8e3feedd0"  # pragma: allowlist secret (git commit sha)
EMBEDDER_SHA256 = {
    # pragma: allowlist nextline secret
    "model_optimized.onnx": "634d0f66c29dc934c8fa72b8a4fe91dd4d420a22f1d82a241058d4316e659a99",
    # pragma: allowlist nextline secret
    "tokenizer.json": "fa685fc160bbdbab64058d4fc91b60e62d207e8dc60b9af5c002c5ab946ded00",  # gitleaks:allow
    # pragma: allowlist nextline secret
    "config.json": "c8ec081fdad2df991bf5abbf18418fec7a5cdaa421f60ffb060a30040b8c376f",
    # pragma: allowlist nextline secret
    "special_tokens_map.json": "8c785abebea9ae3257b61681b4e6fd8365ceafde980c21970d001e834cf10835",  # gitleaks:allow
    # pragma: allowlist nextline secret
    "tokenizer_config.json": "0666eebf692422757e1dddf3c9fb1ded73ba3dc726c5828671fc89e45bf3609f",  # gitleaks:allow
}  # pragma: allowlist secret


class EmbedderPinError(RuntimeError):
    """The embedder snapshot is not the pinned revision, or a file differs from its pinned sha256."""


def fastembed_cache() -> Path:
    """fastembed's cache: FASTEMBED_CACHE_PATH, else `fastembed_cache` in the temp directory (fastembed's default)."""
    return Path(os.environ.get("FASTEMBED_CACHE_PATH") or Path(tempfile.gettempdir()) / "fastembed_cache")


def verify_snapshot(cache: Path, pins: dict[str, str] | None = None) -> None:
    folder = cache / EMBEDDER_REPO_DIR / "snapshots" / EMBEDDER_REVISION
    if not folder.is_dir():
        raise EmbedderPinError(f"the embedder snapshot is not the pinned revision {EMBEDDER_REVISION[:8]}")
    for name, expected in (EMBEDDER_SHA256 if pins is None else pins).items():
        path = folder / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise EmbedderPinError(f"embedder file {name} is missing or differs from its pinned sha256")


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> np.ndarray: ...


def _normalise(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    return (m / np.where(norms == 0, 1.0, norms)).astype(np.float32)


def block_hf_token() -> None:
    """Never send a Hugging Face token: the model is public and fastembed's download has no token argument.

    Must run before fastembed / huggingface_hub is imported (the hub reads these variables at import time).
    """
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"  # noqa: S105
    for var in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        os.environ.pop(var, None)


class FastEmbedder:
    """fastembed ONNX model. Loaded lazily on first use; the first use downloads the model (~0.22 GB)."""

    def __init__(self, model_name: str = MODEL_NAME, verify: Callable[[], None] | None = None) -> None:
        self.model_name = model_name
        self._verify = verify if verify is not None else lambda: verify_snapshot(fastembed_cache())
        self._model: object | None = None
        self._load_lock = threading.Lock()  # one load even when the cache warm-up and guard threads start together

    def _loaded(self) -> object:
        if self._model is None:
            with self._load_lock:
                if self._model is None:
                    block_hf_token()
                    from fastembed import TextEmbedding

                    # lazy_load: download only; the ONNX session opens on the first embed, after the pin check.
                    model = TextEmbedding(model_name=self.model_name, lazy_load=True)
                    self._verify()  # SA-22: refuse a snapshot that is not the pinned one, before it is loaded
                    self._model = model
        return self._model

    def embed(self, texts: list[str]) -> np.ndarray:
        vectors = list(self._loaded().embed(texts))  # type: ignore[attr-defined]
        return _normalise(np.asarray(vectors, dtype=np.float32))


class HashEmbedder:
    """Deterministic bag-of-words hashing into `dim` buckets. Tests only: no semantics, just word overlap."""

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            for word in re.findall(r"\w+", text.lower()):
                out[i, int(hashlib.sha256(word.encode()).hexdigest(), 16) % self.dim] += 1.0
        return _normalise(out)
