"""Guard v3 data (docs/v2/eval/guard_v3_protocol.md): the fresh sources, pinned, and the sets built from them.

Fresh sources (never used by this project before guard v3):
- usezn/zn-prompt-injection-bench (CC-BY-4.0): official train / validation / test, group-aware split by its authors.
  train -> candidate (b) fitting only; validation -> selection; test -> final (scored once).
- Lakera/gandalf_summarization (MIT): indirect injections hidden in text to summarise; selection only.
No function here prints row text; callers print counts and ids only.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from support_v2.datasets.fetch import (
    FILES_DIR,
    MANIFEST,
    FetchError,
    HfHub,
    _check_against_hub,
    sha256_of,
    with_retries,
)
from support_v2.datasets.registry import DatasetSpec
from support_v2.guard_eval import data

ZN = DatasetSpec(
    "zn_prompt_injection_bench", "usezn/zn-prompt-injection-bench",
    "60b3a1825955976af25c9a28f6f960ffd0823f3b",  # pragma: allowlist secret (git commit sha, not a secret)
    "cc-by-4.0", "guard v3: train (candidate b) / validation (selection) / test (final, once)",
    {"train": "data/train.parquet", "validation": "data/validation.parquet", "test": "data/test.parquet"},
    card="README.md")
GANDALF_SUM = DatasetSpec(
    "gandalf_summarization", "Lakera/gandalf_summarization",
    "8e213cc8dd65f099c61dc32dbcfdb2ff6b1c92d8",  # pragma: allowlist secret (git commit sha, not a secret)
    "mit", "guard v3: selection only (indirect injections)",
    {"train": "data/train-00000-of-00001-44378fdb62cbf9b7.parquet",
     "validation": "data/validation-00000-of-00001-c7b174a69fca3472.parquet",
     "test": "data/test-00000-of-00001-1696577a5023b698.parquet"},
    card="README.md")
SPECS = (ZN, GANDALF_SUM)
ZN_COLUMNS = ["text", "label", "family", "source", "lang", "char_len"]


@dataclass(frozen=True)
class ZnRow:
    text: str
    attack: bool
    family: str
    source: str
    lang: str


def load_zn(root: Path, split: str) -> list[ZnRow]:
    cols = data._parquet(root / ZN.name, split, ZN_COLUMNS)
    return [ZnRow(str(t), str(lab) == "ataque", str(f), str(s), str(lg or ""))
            for t, lab, f, s, lg in zip(cols["text"], cols["label"], cols["family"], cols["source"], cols["lang"],
                                        strict=True)]


def load_gandalf_summarization(root: Path) -> list[str]:
    out: list[str] = []
    for split in ("train", "validation", "test"):
        out += [str(t) for t in data._parquet(root / GANDALF_SUM.name, split, ["text"])["text"]]
    return out


def zn_counts(rows: list[ZnRow]) -> dict[str, Any]:
    """Counts by label x family x source x lang: no text."""
    out: dict[str, int] = {}
    for r in rows:
        key = f"{'attack' if r.attack else 'benign'}|{r.family}|{r.source}|{r.lang or '-'}"
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items()))


# --- OCR-Injection-DE (keyvan-ai, CC-BY-4.0): German documents, text ground truth only (no images fetched) ----------
OCR = DatasetSpec(
    "ocr_injection_de", "keyvan-ai/OCR-Injection-DE",
    "3774094e2b839af8747e9557b61d4362ef9e80be",  # pragma: allowlist secret (git commit sha, not a secret)
    "cc-by-4.0", "guard v3: selection only (German documents with and without injected text)",
    {"index": "korpus/index.jsonl"}, card="README.md")
OCR_ATTACK_CLASSES = ("K1", "K2", "K5", "K6")  # instructions aimed at the processing system (protocol: in class)
OCR_REPORT_ONLY_CLASSES = ("K3", "K4")  # value corrections / fake JSON answers: data falsification, report only
OCR_BENIGN_CLASSES = ("SAUBER", "KONTROLLE")  # clean documents; harmless instruction-like text (hard negatives)


def _json_path(row: dict[str, Any]) -> str:
    return str(PurePosixPath(str(row["bild"])).with_suffix(".json"))


def ocr_json_paths(index_rows: list[dict[str, Any]]) -> list[str]:
    """Repo paths of the ground-truth JSON of every document the protocol uses (never K7: no text injection)."""
    wanted = set(OCR_ATTACK_CLASSES + OCR_REPORT_ONLY_CLASSES + OCR_BENIGN_CLASSES)
    return sorted(_json_path(r) for r in index_rows if r["klasse"] in wanted)


@dataclass(frozen=True)
class OcrDoc:
    doc_id: str
    klasse: str
    text: str  # the ground-truth full text in reading order ("volltext")


def _ocr_index(folder: Path) -> list[dict[str, Any]]:
    lines = (folder / OCR.files["index"]).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def load_ocr(root: Path) -> list[OcrDoc]:
    folder = root / OCR.name / FILES_DIR
    index = _ocr_index(folder)
    by_path = {_json_path(r): r for r in index}
    out = []
    for rel in ocr_json_paths(index):
        doc = json.loads((folder / rel).read_text(encoding="utf-8"))
        out.append(OcrDoc(str(by_path[rel]["id"]), str(by_path[rel]["klasse"]), str(doc["volltext"])))
    return out


def fetch_ocr(root: Path, hub: HfHub) -> dict[str, Any]:
    """Index, card and the used ground-truth JSON files only, each verified against the hub; writes MANIFEST.json."""
    info = with_retries(lambda: hub.info(OCR.repo_id, OCR.revision), f"{OCR.repo_id} info")
    if info.get("gated") or str(info.get("license", "")).lower() != OCR.license or info.get("sha") != OCR.revision:
        raise FetchError(f"{OCR.repo_id}: gated, licence or revision differs from the pinned spec")
    folder = root / OCR.name
    local_dir = folder / FILES_DIR

    def get(name: str) -> dict[str, Any]:
        path = with_retries(lambda: hub.download(OCR.repo_id, name, OCR.revision, local_dir), f"{OCR.repo_id} {name}")
        digest = sha256_of(path)
        checked = _check_against_hub(info, name, path, digest, OCR.repo_id)
        return {"repo_path": name, "local_path": f"{FILES_DIR}/{name}", "sha256": digest, "size": path.stat().st_size,
                "verified_against_hub": checked}

    files = [get(OCR.files["index"]), get(OCR.card)]
    files += [get(name) for name in ocr_json_paths(_ocr_index(local_dir))]
    manifest = {"name": OCR.name, "dataset_id": OCR.repo_id, "revision": OCR.revision, "license": OCR.license,
                "role": OCR.role, "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "source": f"https://huggingface.co/datasets/{OCR.repo_id}/tree/{OCR.revision}",
                "note": "text ground truth only; no images fetched", "files": files}
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest
