"""Load the E2 datasets from their MANIFEST.json folders. Row text is returned to the caller, never printed."""

import csv
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sklearn.model_selection import train_test_split  # type: ignore[import-untyped, unused-ignore]


@dataclass
class Split:
    texts: list[str]
    labels: list[str]
    categories: list[str] = field(default_factory=list)


@dataclass
class BitextSplit:
    train: Split
    test: Split
    duplicates_dropped: int
    category_of: dict[str, str]


def manifest(folder: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((folder / "MANIFEST.json").read_text(encoding="utf-8"))
    return data


def _file(folder: Path, m: dict[str, Any], split: str) -> Path:
    entry = next(f for f in m["files"] if f["split"] == split)
    return folder / str(entry["local_path"])


def load_parquet_splits(folder: Path, label_col: str, splits: Sequence[str]) -> dict[str, Split]:
    """Integer labels become their ClassLabel names (from the manifest, i.e. the parquet schema)."""
    import pyarrow.parquet as pq  # type: ignore[import-untyped, unused-ignore]

    m = manifest(folder)
    names = m["class_labels"][label_col]
    out = {}
    for split in splits:
        table = pq.read_table(_file(folder, m, split), columns=["text", label_col])
        texts = [str(t) for t in table.column("text").to_pylist()]
        out[split] = Split(texts, [names[int(i)] for i in table.column(label_col).to_pylist()])
    return out


def load_banking77(root: Path) -> dict[str, Split]:
    return load_parquet_splits(root / "banking77", "label", ("train", "test"))


def load_clinc(root: Path) -> dict[str, Split]:
    return load_parquet_splits(root / "clinc_oos_plus", "intent", ("train", "validation", "test"))


def load_bitext(root: Path) -> Split:
    folder = root / "bitext"
    with _file(folder, manifest(folder), "all").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return Split([r["instruction"] for r in rows], [r["intent"] for r in rows], [r["category"] for r in rows])


def bitext_split(texts: list[str], intents: list[str], categories: list[str], seed: int = 42,
                 test_size: float = 0.2) -> BitextSplit:
    """Drop exact duplicates (strip + lower-case; keep the first), then a seeded split stratified by intent."""
    seen: set[str] = set()
    keep = []
    for i, text in enumerate(texts):
        key = text.strip().lower()
        if key not in seen:
            seen.add(key)
            keep.append(i)
    idx_train, idx_test = train_test_split(keep, test_size=test_size, random_state=seed,
                                           stratify=[intents[i] for i in keep])

    def pick(idx: list[int]) -> Split:
        return Split([texts[i] for i in idx], [intents[i] for i in idx], [categories[i] for i in idx])

    category_of = dict(zip(intents, categories, strict=True))
    return BitextSplit(pick(list(idx_train)), pick(list(idx_test)), len(texts) - len(keep), category_of)
