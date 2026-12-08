"""Dataset fetch + MANIFEST.json (PLAN-EXT E1). Offline: a fake hub serves tiny synthetic files from tmp_path."""

import csv
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from support_v2.datasets import fetch, paths
from support_v2.datasets.registry import DATASETS, DatasetSpec

PLAN_LICENSES = {
    "PolyAI/banking77": "cc-by-4.0",
    "clinc/clinc_oos": "cc-by-3.0",
    "bitext/Bitext-customer-support-llm-chatbot-training-dataset": "cdla-sharing-1.0",
    "deepset/prompt-injections": "apache-2.0",
    "Lakera/gandalf_ignore_instructions": "mit",
    "jackhhao/jailbreak-classification": "apache-2.0",
    "TrustAIRLab/in-the-wild-jailbreak-prompts": "mit",
}


def test_registry_holds_exactly_the_used_datasets_pinned_to_a_commit() -> None:
    assert {d.repo_id: d.license for d in DATASETS.values()} == PLAN_LICENSES
    for spec in DATASETS.values():
        assert re.fullmatch(r"[0-9a-f]{40}", spec.revision), spec.name
        assert spec.files and all(f.endswith((".parquet", ".csv")) for f in spec.files.values())


def test_caches_point_at_the_dataset_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("HF_HOME", "HF_HUB_CACHE", "HF_XET_CACHE", "FASTEMBED_CACHE_PATH", "HF_HUB_DISABLE_TELEMETRY",
                "HF_HUB_DOWNLOAD_TIMEOUT", "HF_HUB_DISABLE_IMPLICIT_TOKEN", "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        monkeypatch.delenv(var, raising=False)  # recorded, so every change below is undone after the test (M9)
    paths.use_dataset_caches(tmp_path)
    import os

    for var in ("HF_HOME", "HF_HUB_CACHE", "FASTEMBED_CACHE_PATH"):
        assert Path(os.environ[var]).is_relative_to(tmp_path)


def test_default_root_is_on_g() -> None:
    assert str(paths.DEFAULT_ROOT).replace("\\", "/").startswith("G:/datasets/p2")


def _parquet(path: Path, n: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"text": [f"synthetic {i}" for i in range(n)], "label": list(range(n))}), path)


def _csv(path: Path, n: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["instruction", "intent"])
        for i in range(n):
            w.writerow([f"line one\nline two {i}", "x"])  # an embedded newline must not count as a row


SPEC = DatasetSpec(
    name="tiny",
    repo_id="example/tiny",
    revision="a" * 40,
    license="mit",
    role="test",
    files={"train": "data/train.parquet", "test": "data/test.csv"},
)


class FakeHub:
    def __init__(self, src: Path, license_: str = "mit", gated: bool = False) -> None:
        self.src = src
        self.license = license_
        self.gated = gated
        self.downloads: list[dict[str, Any]] = []

    def info(self, repo_id: str, revision: str) -> dict[str, Any]:
        shas = {f: hashlib.sha256((self.src / f).read_bytes()).hexdigest() for f in SPEC.files.values()}
        return {"sha": revision, "license": self.license, "gated": self.gated, "lfs_sha256": shas}

    def download(self, repo_id: str, filename: str, revision: str, local_dir: Path) -> Path:
        self.downloads.append({"repo_id": repo_id, "filename": filename, "revision": revision})
        target = local_dir / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.src / filename, target)
        return target


def _hub(tmp_path: Path, **kw: Any) -> FakeHub:
    src = tmp_path / "hub"
    _parquet(src / "data" / "train.parquet", 5)
    _csv(src / "data" / "test.csv", 3)
    return FakeHub(src, **kw)


def test_fetch_writes_a_manifest_with_hashes_sizes_rows_and_license(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    manifest = fetch.fetch_dataset(SPEC, tmp_path / "root", hub)
    on_disk = json.loads((tmp_path / "root" / "tiny" / "MANIFEST.json").read_text(encoding="utf-8"))
    assert on_disk == manifest
    assert manifest["dataset_id"] == "example/tiny" and manifest["revision"] == "a" * 40
    assert manifest["license"] == "mit" and manifest["fetched_at"]
    assert manifest["rows"] == {"train": 5, "test": 3}
    for entry in manifest["files"]:
        local = tmp_path / "root" / "tiny" / entry["local_path"]
        assert entry["sha256"] == hashlib.sha256(local.read_bytes()).hexdigest()
        assert entry["size"] == local.stat().st_size and entry["verified_against_hub"] == "lfs-sha256"
    assert all(d["revision"] == "a" * 40 for d in hub.downloads)


def test_fetch_refuses_a_license_that_changed(tmp_path: Path) -> None:
    with pytest.raises(fetch.FetchError, match="license"):
        fetch.fetch_dataset(SPEC, tmp_path / "root", _hub(tmp_path, license_="other"))


def test_fetch_skips_a_gated_dataset(tmp_path: Path) -> None:
    with pytest.raises(fetch.FetchError, match="gated"):
        fetch.fetch_dataset(SPEC, tmp_path / "root", _hub(tmp_path, gated=True))


def test_fetch_refuses_a_file_whose_hash_differs_from_the_hub(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    real_info = hub.info
    hub.info = lambda r, v: {**real_info(r, v), "lfs_sha256": {"data/train.parquet": "0" * 64}}  # type: ignore[method-assign]
    with pytest.raises(fetch.FetchError, match="sha256"):
        fetch.fetch_dataset(SPEC, tmp_path / "root", hub)


def test_plain_git_files_are_checked_by_git_blob_sha1_and_unhashed_files_refused(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    real_info = hub.info
    blob = fetch.git_blob_sha1(hub.src / "data" / "test.csv")
    lfs_train = real_info("x", "a" * 40)["lfs_sha256"]["data/train.parquet"]

    def info_with(lfs: dict[str, str], blobs: dict[str, str]) -> Any:
        return lambda r, v: {**real_info(r, v), "lfs_sha256": lfs, "blob_id": blobs}

    hub.info = info_with({"data/train.parquet": lfs_train}, {"data/test.csv": blob})  # type: ignore[method-assign]
    files = {f["repo_path"]: f for f in fetch.fetch_dataset(SPEC, tmp_path / "root", hub)["files"]}
    assert files["data/test.csv"]["verified_against_hub"] == "git-blob-sha1"
    assert files["data/train.parquet"]["verified_against_hub"] == "lfs-sha256"
    hub.info = info_with({"data/train.parquet": lfs_train}, {"data/test.csv": "0" * 40})  # type: ignore[method-assign]
    with pytest.raises(fetch.FetchError, match="blob"):
        fetch.fetch_dataset(SPEC, tmp_path / "root2", hub)
    hub.info = info_with({}, {"data/test.csv": blob})  # type: ignore[method-assign]
    with pytest.raises(fetch.FetchError, match="no hash"):  # never accepted unverified (review M8)
        fetch.fetch_dataset(SPEC, tmp_path / "root3", hub)


def test_verify_manifest_detects_a_changed_file(tmp_path: Path) -> None:
    fetch.fetch_dataset(SPEC, tmp_path / "root", _hub(tmp_path))
    assert fetch.verify(tmp_path / "root" / "tiny") == []
    (tmp_path / "root" / "tiny" / "files" / "data" / "test.csv").write_text("changed", encoding="utf-8")
    assert fetch.verify(tmp_path / "root" / "tiny") == ["data/test.csv"]


def test_download_retries_with_backoff_then_gives_a_clear_error(tmp_path: Path) -> None:
    sleeps: list[float] = []
    calls = {"n": 0}

    def flaky() -> Path:
        calls["n"] += 1
        raise OSError("connection reset")

    with pytest.raises(fetch.FetchError, match="after 3 attempts"):
        fetch.with_retries(flaky, "example/tiny data/x.parquet", attempts=3, sleep=sleeps.append)
    assert calls["n"] == 3 and sleeps == [2.0, 4.0]


def test_http_transport_errors_from_the_hub_are_retried(tmp_path: Path) -> None:
    import httpx

    sleeps: list[float] = []
    calls = {"n": 0}

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ConnectError("connection refused")
        return "ok"

    assert fetch.with_retries(flaky, "example/tiny info", attempts=3, sleep=sleeps.append) == "ok"
    assert sleeps == [2.0, 4.0]

    def always_timeout() -> str:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(fetch.FetchError, match="ReadTimeout"):
        fetch.with_retries(always_timeout, "example/tiny info", attempts=2, sleep=sleeps.append)
