"""Embeddings cached on disk (G:/datasets/p2/_cache/embeddings), keyed by model name + sha256 of the texts."""

import hashlib
import json
from pathlib import Path

import numpy as np

from support_v2.cache.embedder import Embedder

BATCH = 2048


def _key(model: str, texts: list[str]) -> str:
    digest = hashlib.sha256(model.encode())
    for text in texts:
        digest.update(b"\x1f" + text.encode("utf-8"))
    return digest.hexdigest()


def embed_cached(embedder: Embedder, texts: list[str], cache_dir: Path, name: str) -> np.ndarray:
    model = str(getattr(embedder, "model_name", type(embedder).__name__))
    key = _key(model, texts)
    vec_path, meta_path = cache_dir / f"{name}.npy", cache_dir / f"{name}.json"
    if vec_path.is_file() and meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("key") == key:
            cached: np.ndarray = np.load(vec_path, allow_pickle=False)
            return cached
    parts = [embedder.embed(texts[i:i + BATCH]) for i in range(0, len(texts), BATCH)]
    vectors = np.vstack(parts) if parts else np.zeros((0, 0), dtype=np.float32)
    cache_dir.mkdir(parents=True, exist_ok=True)
    np.save(vec_path, vectors, allow_pickle=False)
    meta_path.write_text(json.dumps({"key": key, "model": model, "n": len(texts)}), encoding="utf-8")
    return vectors
