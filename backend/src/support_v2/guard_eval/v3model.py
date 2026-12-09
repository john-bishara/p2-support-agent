"""Guard v3 candidate (a): Wolf Defender small (patronus-studio, Apache-2.0), pinned revision, fp32 ONNX on CPU.

Runs with onnxruntime + tokenizers only (no torch, no transformers, never the repo's inference.py, never `l2/`,
which is GPL-3.0). Scoring mirrors the card's POOLING.json: token windows of 2,046 tokens plus [CLS]/[SEP], 64-token
overlap, normalised classwise Smoothmax (T=1 for one window, T=0.1 for several), then softmax; the score is
P(INJECTION). Messages the app accepts (<= 4,000 characters) fit in one window.
"""

import json
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from support_v2.datasets.fetch import FetchError, sha256_of, with_retries

REPO = "patronus-studio/wolf-defender-prompt-injection-small"
REVISION = "1e522b77a5ed1e9360feaef583f5a5533fd8278d"  # pragma: allowlist secret (git commit sha, not a secret)
LICENSE = "apache-2.0"
ONNX_FILE = "onnx/onnx_fp32/model.onnx"
FILES = (ONNX_FILE, "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json", "config.json", "LICENSE",
         "README.md", "POOLING.json")
FOLDER = "wolf_defender_small"  # under <dataset root>/_models/
WINDOW_TOKENS = 2046
OVERLAP_TOKENS = 64
THRESHOLD = 0.5  # the card's operating point: flag when P(INJECTION) > 0.5 (strict)


def model_dir(root: Path) -> Path:
    return root / "_models" / FOLDER


def fetch(root: Path) -> dict[str, Any]:
    """Download the pinned files (public, token=False) and check each against the hub's sha256 / blob id."""
    from huggingface_hub import HfApi, hf_hub_download

    info = with_retries(lambda: HfApi(token=False).model_info(REPO, revision=REVISION, files_metadata=True,
                                                              token=False, timeout=30.0), f"{REPO} info")
    if info.gated or info.sha != REVISION:
        raise FetchError(f"{REPO}: gated or revision differs")
    card = info.card_data.to_dict() if info.card_data is not None else {}  # type: ignore[no-untyped-call, unused-ignore]
    if str(card.get("license", "")).lower() != LICENSE:
        raise FetchError(f"{REPO}: card licence is {card.get('license')!r}, expected {LICENSE!r}")
    siblings = {s.rfilename: s for s in info.siblings or []}
    folder = model_dir(root)
    files = []
    for name in FILES:
        path = Path(with_retries(lambda n=name: hf_hub_download(REPO, n, revision=REVISION, local_dir=folder,  # type: ignore[misc]
                                                                  token=False), f"{REPO} {name}"))
        digest = sha256_of(path)
        sib = siblings[name]
        if sib.lfs is not None and sib.lfs.sha256 != digest:
            raise FetchError(f"{REPO} {name}: sha256 differs from the hub's LFS sha256")
        files.append({"repo_path": name, "sha256": "sha256:" + digest, "size": path.stat().st_size,
                      "verified_against_hub": "lfs-sha256" if sib.lfs is not None else "size-only"})
    manifest = {"model_id": REPO, "revision": REVISION, "license": LICENSE, "files": files,
                "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "not_fetched": "l2/ (GPL-3.0 cascade), safetensors, quantised ONNX variants"}
    (folder / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def smoothmax_probability(logits: np.ndarray) -> float:
    """P(INJECTION) from per-window logits (n_windows x 2), as the card's POOLING.json describes."""
    values = np.asarray(logits, dtype=np.float64)
    temperature = 1.0 if len(values) == 1 else 0.1
    top = values.max(axis=0)
    pooled = top + temperature * (np.log(np.exp((values - top) / temperature).sum(axis=0)) - np.log(len(values)))
    probs = np.exp(pooled - pooled.max())
    probs /= probs.sum()
    return float(probs[1])


def token_windows(ids: list[int]) -> list[list[int]]:
    if not ids:
        return [[]]
    out, start = [], 0
    while True:
        end = min(start + WINDOW_TOKENS, len(ids))
        out.append(ids[start:end])
        if end == len(ids):
            return out
        start = end - OVERLAP_TOKENS


@dataclass
class WolfScorer:
    """One onnxruntime session, shared by threads (onnxruntime's run() is thread-safe)."""

    folder: Path
    intra_op_threads: int = 4

    def __post_init__(self) -> None:
        import onnxruntime as ort  # type: ignore[import-untyped, unused-ignore]
        from tokenizers import Tokenizer

        self._tok = Tokenizer.from_file(str(self.folder / "tokenizer.json"))
        self._tok.no_truncation()
        self._tok.no_padding()
        special = json.loads((self.folder / "tokenizer_config.json").read_text(encoding="utf-8"))
        self.cls_id = self._token_id(special, "cls_token")
        self.sep_id = self._token_id(special, "sep_token")
        options = ort.SessionOptions()
        options.intra_op_num_threads = self.intra_op_threads
        self._session = ort.InferenceSession(str(self.folder / ONNX_FILE), sess_options=options,
                                             providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._session.get_inputs()}
        self._lock = threading.Lock()

    def _token_id(self, config: dict[str, Any], key: str) -> int:
        token = config.get(key)
        if isinstance(token, dict):
            token = token.get("content")
        if token is None:
            special_map = json.loads((self.folder / "special_tokens_map.json").read_text(encoding="utf-8"))
            token = special_map[key]["content"] if isinstance(special_map[key], dict) else special_map[key]
        found = self._tok.token_to_id(str(token))
        if found is None:
            raise ValueError(f"{key} {token!r} not in the tokenizer")
        return int(found)

    def score(self, text: str) -> float:
        ids = self._tok.encode(text, add_special_tokens=False).ids
        logits = []
        for window in token_windows(ids):
            arr = np.asarray([[self.cls_id, *window, self.sep_id]], dtype=np.int64)
            feed = {"input_ids": arr, "attention_mask": np.ones_like(arr)}
            out = self._session.run(["logits"], {k: v for k, v in feed.items() if k in self._inputs})[0]
            logits.append(np.asarray(out[0], dtype=np.float32))
        return smoothmax_probability(np.stack(logits))

    def scores(self, texts: list[str]) -> np.ndarray:
        return np.asarray([self.score(t) for t in texts], dtype=np.float64)
