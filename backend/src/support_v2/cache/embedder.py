"""Embedders. `embed` returns an L2-normalised float32 matrix (one row per text), so cosine = dot product."""

import hashlib
import os
import re
import threading
from typing import Protocol

import numpy as np

MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"  # DESIGN.md ruling 2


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

    def __init__(self, model_name: str = MODEL_NAME) -> None:
        self.model_name = model_name
        self._model: object | None = None
        self._load_lock = threading.Lock()  # one load even when the cache warm-up and guard threads start together

    def _loaded(self) -> object:
        if self._model is None:
            with self._load_lock:
                if self._model is None:
                    block_hf_token()
                    from fastembed import TextEmbedding

                    self._model = TextEmbedding(model_name=self.model_name)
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
