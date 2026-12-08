"""Download pinned dataset files from the HF hub and write MANIFEST.json (PLAN-EXT E1).

Direct file downloads only (`hf_hub_download` at a commit sha): no `datasets.load_dataset`, no loading scripts, no
`trust_remote_code`, no token. Each file's sha256 is checked against the hub's LFS sha256 when the hub has one. Row
text is never printed: only names, counts and hashes.
"""

import csv
import hashlib
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx

from support_v2.datasets.registry import DatasetSpec

MANIFEST = "MANIFEST.json"
FILES_DIR = "files"


class FetchError(RuntimeError):
    pass


class Hub(Protocol):
    def info(self, repo_id: str, revision: str) -> dict[str, Any]: ...

    def download(self, repo_id: str, filename: str, revision: str, local_dir: Path) -> Path: ...


def with_retries[T](
    fn: Callable[[], T], what: str, attempts: int = 3, sleep: Callable[[float], None] = time.sleep
) -> T:
    """Retry network errors with exponential backoff (2 s, 4 s, ...); then a clear error naming the file."""
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except (OSError, TimeoutError, httpx.TransportError) as exc:  # hub_download: OSError; HfApi: raw httpx
            if attempt == attempts:
                raise FetchError(f"{what}: failed after {attempts} attempts ({type(exc).__name__})") from exc
            sleep(2.0 * 2 ** (attempt - 1))
    raise AssertionError("unreachable")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def count_rows(path: Path) -> int:
    """Parquet: from the footer. CSV: with a csv reader (quoted fields may hold newlines), minus the header."""
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq  # type: ignore[import-untyped, unused-ignore]

        return int(pq.read_metadata(path).num_rows)
    with path.open(encoding="utf-8", newline="") as fh:
        return max(sum(1 for _ in csv.reader(fh)) - 1, 0)


def class_labels(path: Path) -> dict[str, list[str]]:
    """ClassLabel names stored in a parquet file's HF schema metadata ({column: names}); {} if there are none."""
    if path.suffix != ".parquet":
        return {}
    import pyarrow.parquet as pq  # type: ignore[import-untyped, unused-ignore]

    meta = (pq.read_schema(path).metadata or {}).get(b"huggingface")
    if not meta:
        return {}
    features = json.loads(meta).get("info", {}).get("features", {})
    return {col: list(f["names"]) for col, f in features.items() if isinstance(f, dict) and "names" in f}


def fetch_dataset(spec: DatasetSpec, root: Path, hub: Hub) -> dict[str, Any]:
    info = with_retries(lambda: hub.info(spec.repo_id, spec.revision), f"{spec.repo_id} info")
    if info.get("gated"):
        raise FetchError(f"{spec.repo_id} is gated (needs an account and accepted terms): skipped")
    if str(info.get("license", "")).lower() != spec.license:
        raise FetchError(f"{spec.repo_id}: card license is {info.get('license')!r}, expected {spec.license!r}")
    if info.get("sha") != spec.revision:
        raise FetchError(f"{spec.repo_id}: hub answered for revision {info.get('sha')}, not {spec.revision}")
    folder = root / spec.name
    local_dir = folder / FILES_DIR
    wanted = [(split, name) for split, name in spec.files.items()] + ([("card", spec.card)] if spec.card else [])
    files, rows, labels = [], {}, {}
    for split, name in wanted:
        path = with_retries(lambda n=name: hub.download(spec.repo_id, n, spec.revision, local_dir),  # type: ignore[misc]
                            f"{spec.repo_id} {name}")
        digest = sha256_of(path)
        checked = _check_against_hub(info, name, path, digest, spec.repo_id)
        files.append({"split": split, "repo_path": name, "local_path": f"{FILES_DIR}/{name}", "sha256": digest,
                      "size": path.stat().st_size, "verified_against_hub": checked})
        if split != "card":
            rows[split] = count_rows(path)
            labels.update(class_labels(path))
    manifest = {
        "name": spec.name, "dataset_id": spec.repo_id, "revision": spec.revision, "license": spec.license,
        "license_source": "dataset card license field (HF API, re-checked at fetch)", "role": spec.role,
        "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "source": f"https://huggingface.co/datasets/{spec.repo_id}/tree/{spec.revision}",
        "files": files, "rows": rows, "class_labels": labels,
    }
    folder.mkdir(parents=True, exist_ok=True)
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def git_blob_sha1(path: Path) -> str:
    data = path.read_bytes()
    return hashlib.sha1(b"blob " + str(len(data)).encode() + bytes(1) + data, usedforsecurity=False).hexdigest()


def _check_against_hub(info: dict[str, Any], name: str, path: Path, digest: str, repo_id: str) -> str:
    """LFS files: the hub's sha256. Plain git files: the git blob sha1. Raises on a mismatch."""
    lfs = info.get("lfs_sha256", {}).get(name)
    if lfs is not None:
        if lfs != digest:
            raise FetchError(f"{repo_id} {name}: sha256 differs from the hub's LFS sha256")
        return "lfs-sha256"
    blob = info.get("blob_id", {}).get(name)
    if blob is not None:
        if blob != git_blob_sha1(path):
            raise FetchError(f"{repo_id} {name}: git blob sha1 differs from the hub's")
        return "git-blob-sha1"
    raise FetchError(f"{repo_id} {name}: the hub gave no hash for this file, so it cannot be verified")


def load_manifest(folder: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    return data


def verify(folder: Path) -> list[str]:
    """Repo paths whose local file is missing or no longer matches the manifest's sha256."""
    bad = []
    for entry in load_manifest(folder)["files"]:
        local = folder / entry["local_path"]
        if not local.is_file() or sha256_of(local) != entry["sha256"]:
            bad.append(entry["repo_path"])
    return bad


class HfHub:
    """The real hub, public access only (token=False even if HF_TOKEN is set). Call `use_dataset_caches` first."""

    TIMEOUT_S = 30.0

    def info(self, repo_id: str, revision: str) -> dict[str, Any]:
        from huggingface_hub import HfApi

        ds = HfApi(token=False).dataset_info(repo_id, revision=revision, files_metadata=True, timeout=self.TIMEOUT_S,
                                             token=False)
        card: dict[str, Any] = ds.card_data.to_dict() if ds.card_data is not None else {}  # type: ignore[no-untyped-call, unused-ignore]
        lic = card.get("license")
        lic = lic[0] if isinstance(lic, list) and len(lic) == 1 else lic
        lfs = {s.rfilename: s.lfs.sha256 for s in ds.siblings or [] if s.lfs is not None}
        blobs = {s.rfilename: s.blob_id for s in ds.siblings or [] if s.lfs is None and s.blob_id}
        return {"sha": ds.sha, "license": lic, "gated": bool(ds.gated), "lfs_sha256": lfs, "blob_id": blobs}

    def download(self, repo_id: str, filename: str, revision: str, local_dir: Path) -> Path:
        from huggingface_hub import hf_hub_download

        return Path(hf_hub_download(repo_id, filename, repo_type="dataset", revision=revision, local_dir=local_dir,
                                    token=False))
