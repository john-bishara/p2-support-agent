"""Embedders. `embed` returns an L2-normalised float32 matrix (one row per text), so cosine = dot product."""

import hashlib
import re
from typing import Protocol

import numpy as np

MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"  # DESIGN.md ruling 2


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> np.ndarray: ...


def _normalise(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    return (m / np.where(norms == 0, 1.0, norms)).astype(np.float32)


class FastEmbedder:
    """fastembed ONNX model. Loaded lazily on first use; the first use downloads the model (~0.22 GB)."""

    def __init__(self, model_name: str = MODEL_NAME) -> None:
        self.model_name = model_name
        self._model: object | None = None

    def embed(self, texts: list[str]) -> np.ndarray:
        if self._model is None:
            from fastembed import TextEmbedding

            self._model = TextEmbedding(model_name=self.model_name)
        vectors = list(self._model.embed(texts))  # type: ignore[attr-defined]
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
