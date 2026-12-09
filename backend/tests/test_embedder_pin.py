"""SA-22: the embedder (eval path) is pinned like the Wolf model: the fastembed snapshot must be the pinned revision
and its files must have the pinned sha256, else loading raises (a force-pushed or tampered repo is refused)."""

import hashlib
from pathlib import Path

import pytest

from support_v2.cache.embedder import EMBEDDER_REPO_DIR, EMBEDDER_REVISION, EmbedderPinError, verify_snapshot


def _snapshot(root: Path, files: dict[str, bytes], revision: str = EMBEDDER_REVISION) -> Path:
    folder = root / EMBEDDER_REPO_DIR / "snapshots" / revision
    folder.mkdir(parents=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    return folder


def _pins(files: dict[str, bytes]) -> dict[str, str]:
    return {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}


def test_the_pinned_snapshot_passes(tmp_path: Path) -> None:
    files = {"model_optimized.onnx": b"onnx", "tokenizer.json": b"{}"}
    _snapshot(tmp_path, files)
    verify_snapshot(tmp_path, _pins(files))


def test_a_changed_file_is_refused(tmp_path: Path) -> None:
    files = {"model_optimized.onnx": b"onnx", "tokenizer.json": b"{}"}
    _snapshot(tmp_path, files | {"tokenizer.json": b"{tampered}"})
    with pytest.raises(EmbedderPinError, match=r"tokenizer\.json"):
        verify_snapshot(tmp_path, _pins(files))


def test_another_revision_is_refused(tmp_path: Path) -> None:
    files = {"model_optimized.onnx": b"onnx"}
    _snapshot(tmp_path, files, revision="0" * 40)
    with pytest.raises(EmbedderPinError, match="revision"):
        verify_snapshot(tmp_path, _pins(files))


def test_the_real_pins_name_the_model_files() -> None:
    from support_v2.cache.embedder import EMBEDDER_SHA256

    assert set(EMBEDDER_SHA256) >= {"model_optimized.onnx", "tokenizer.json"}
    assert all(len(v) == 64 for v in EMBEDDER_SHA256.values()) and len(EMBEDDER_REVISION) == 40
