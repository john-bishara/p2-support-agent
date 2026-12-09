"""The verified-hash cache: a restart does not re-hash the model, and a changed or corrupted file is still refused."""

import hashlib
import os
from pathlib import Path

import pytest
from test_wolf_guard import FakeModel, model_folder

from support_v2.agent import wolf_guard
from support_v2.agent.wolf_guard import PINNED_SHA256, WolfGuard, WolfGuardError

BIG = "onnx/onnx_fp32/model.onnx"


@pytest.fixture
def hashed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of the files that were hashed in full."""
    names: list[str] = []
    real = wolf_guard.file_sha256

    def counting(path: Path) -> str:
        names.append(path.name)
        return real(path)

    monkeypatch.setattr(wolf_guard, "file_sha256", counting)
    return names


def make(tmp_path: Path) -> tuple[Path, dict[str, str], Path]:
    folder, pins = model_folder(tmp_path / "model")
    return folder, pins, tmp_path / "state" / "verified.json"


def new_guard(folder: Path, pins: dict[str, str], cache: Path | None) -> WolfGuard:
    return WolfGuard(folder, pins, lambda f: FakeModel(), verify_cache=cache)


def test_a_second_load_in_the_same_process_does_not_hash_again(tmp_path: Path, hashed: list[str]) -> None:
    folder, pins, _ = make(tmp_path)
    g = new_guard(folder, pins, None)
    for _ in range(3):
        g.score("hello")
    assert len(hashed) == len(PINNED_SHA256)


def test_a_restart_with_the_cache_does_not_hash_an_unchanged_model(tmp_path: Path, hashed: list[str]) -> None:
    folder, pins, cache = make(tmp_path)
    new_guard(folder, pins, cache).warm()
    assert len(hashed) == len(PINNED_SHA256)  # the first start hashes everything
    hashed.clear()
    new_guard(folder, pins, cache).warm()  # "restart": a new guard, the same cache file
    assert hashed == []


def test_without_a_cache_every_start_hashes(tmp_path: Path, hashed: list[str]) -> None:
    folder, pins, _ = make(tmp_path)
    new_guard(folder, pins, None).warm()
    new_guard(folder, pins, None).warm()
    assert len(hashed) == 2 * len(PINNED_SHA256)


def test_a_file_changed_after_caching_is_refused_when_the_size_changes(tmp_path: Path, hashed: list[str]) -> None:
    folder, pins, cache = make(tmp_path)
    new_guard(folder, pins, cache).warm()
    (folder / BIG).write_bytes(b"tampered, and longer than before")
    with pytest.raises(WolfGuardError, match=r"model.onnx"):
        new_guard(folder, pins, cache).warm()


def test_a_file_changed_after_caching_is_refused_when_only_the_mtime_changes(tmp_path: Path) -> None:
    folder, pins, cache = make(tmp_path)
    new_guard(folder, pins, cache).warm()
    path = folder / BIG
    same_size = bytes(b ^ 1 for b in path.read_bytes())
    stat = path.stat()
    path.write_bytes(same_size)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    with pytest.raises(WolfGuardError, match=r"model.onnx"):
        new_guard(folder, pins, cache).warm()


def test_a_file_swapped_while_it_is_hashed_is_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hashed: list[str]
) -> None:
    """Review B-1: the stamp is taken before the hash; a file that changes during it is not recorded."""
    folder, pins, cache = make(tmp_path)
    real = wolf_guard.file_sha256

    def hash_then_swap(path: Path) -> str:
        digest = real(path)
        if path.name == "model.onnx":
            os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 7_000_000_000))
        return digest

    monkeypatch.setattr(wolf_guard, "file_sha256", hash_then_swap)
    new_guard(folder, pins, cache).warm()
    monkeypatch.setattr(wolf_guard, "file_sha256", real)
    names: list[str] = []
    monkeypatch.setattr(wolf_guard, "file_sha256", lambda p: names.append(p.name) or real(p))
    new_guard(folder, pins, cache).warm()
    assert "model.onnx" in names  # hashed again: the swapped file was never trusted from the cache


def test_a_same_size_rewrite_with_its_old_mtime_restored_is_still_hashed(tmp_path: Path) -> None:
    """Review B-2: the stamp also holds ctime and inode, which `touch -r` cannot restore."""
    folder, pins, cache = make(tmp_path)
    new_guard(folder, pins, cache).warm()
    path = folder / BIG
    stat = path.stat()
    tampered = path.with_name("model.onnx.new")
    tampered.write_bytes(bytes(b ^ 1 for b in path.read_bytes()))
    os.replace(tampered, path)  # a new inode with the same size
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # the old mtime restored
    with pytest.raises(WolfGuardError, match=r"model.onnx"):
        new_guard(folder, pins, cache).warm()


def test_a_corrupted_file_is_refused_on_the_first_start_and_never_cached(tmp_path: Path) -> None:
    folder, pins, cache = make(tmp_path)
    (folder / BIG).write_bytes(b"corrupt")
    with pytest.raises(WolfGuardError, match=r"model.onnx"):
        new_guard(folder, pins, cache).warm()
    if cache.exists():
        assert str(folder / BIG) not in cache.read_text(encoding="utf-8")
    with pytest.raises(WolfGuardError, match=r"model.onnx"):  # and again on the next start
        new_guard(folder, pins, cache).warm()


def test_a_new_pin_is_never_answered_from_a_cache_made_for_the_old_one(tmp_path: Path, hashed: list[str]) -> None:
    folder, pins, cache = make(tmp_path)
    new_guard(folder, pins, cache).warm()
    hashed.clear()
    other = dict(pins, **{BIG: "sha256:" + hashlib.sha256(b"another model").hexdigest()})
    with pytest.raises(WolfGuardError, match=r"model.onnx"):
        new_guard(folder, other, cache).warm()
    assert BIG.rsplit("/", 1)[-1] in hashed


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '{"x": 5}', ""])
def test_a_broken_cache_file_is_only_a_miss(tmp_path: Path, hashed: list[str], content: str) -> None:
    folder, pins, cache = make(tmp_path)
    cache.parent.mkdir(parents=True)
    cache.write_text(content, encoding="utf-8")
    new_guard(folder, pins, cache).warm()
    assert len(hashed) == len(PINNED_SHA256)


def test_an_unwritable_cache_does_not_stop_the_start(tmp_path: Path) -> None:
    folder, pins, _ = make(tmp_path)
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    new_guard(folder, pins, blocker / "verified.json").warm()  # the parent is a file: cannot be written


def test_compose_gives_the_cache_a_volume_and_the_healthcheck_covers_a_cold_start() -> None:
    import re

    import yaml

    from support_v2.core.config import REPO_ROOT

    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    api = compose["services"]["api"]
    target = api["environment"]["P2V2_GUARD_VERIFY_CACHE"]
    assert any(
        isinstance(v, str) and v.endswith(":" + str(Path(target).parent).replace("\\", "/")) for v in api["volumes"]
    )
    assert "guard_verify_cache" in compose["volumes"]
    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert (
        "/home/app/.cache/wolf-verify" in dockerfile
    )  # created and chowned for the app user, so the volume is writable
    match = re.search(r"--start-period=(\d+)s", dockerfile)
    assert match and int(match.group(1)) >= 900  # a cold first start was measured at about 12 minutes
