"""Fetch the shipped learned injection guard (Wolf Defender small, Apache-2.0) at its pinned revision. No HF token.

    uv run --project backend python -I backend/scripts/fetch_wolf_guard.py [--dest DIR]

Default destination: P2V2_GUARD_MODEL_DIR, else <P2V2_DATASETS_DIR or G:/datasets/p2>/_models/wolf_defender_small
(the folder docker-compose.yml bind-mounts read-only into the api). Downloads only an explicit allowlist of files from
revision 1e522b77 (never a snapshot): the fp32 ONNX model, the tokenizer files, config, licence, card and
POOLING.json. Never the GPL-3.0 `l2/` folder, the safetensors, the quantised ONNX variants or the repo's
`inference.py`. Every pinned file is checked against the sha256 the app checks at startup
(support_v2.agent.wolf_guard.PINNED_SHA256). The model never goes into git (about 600 MB).
"""

import argparse
import os
import sys
from pathlib import Path

from support_v2.datasets import paths

paths.use_dataset_caches()  # hub cache under <dataset root>/_cache, before huggingface_hub is imported

from support_v2.agent.wolf_guard import (  # noqa: E402
    FOLDER,
    PINNED_SHA256,
    REPO,
    REVISION,
    WolfGuardError,
    verify_files,
)
from support_v2.cache.embedder import block_hf_token  # noqa: E402
from support_v2.datasets.fetch import FetchError, with_retries  # noqa: E402

ALLOWLIST = (*PINNED_SHA256, "config.json", "LICENSE", "README.md", "POOLING.json")


def default_dest() -> Path:
    env = os.environ.get("P2V2_GUARD_MODEL_DIR")
    return Path(env) if env else paths.data_root() / "_models" / FOLDER


def refused(name: str) -> bool:
    """Files that are never part of the shipped model, even if the allowlist is edited."""
    return name.startswith("l2/") or name.endswith((".safetensors", ".py")) or "quant" in name


def fetch(dest: Path) -> None:
    block_hf_token()
    from huggingface_hub import hf_hub_download

    dest.mkdir(parents=True, exist_ok=True)
    for name in ALLOWLIST:
        if refused(name):
            raise SystemExit(f"refusing {name}: not part of the shipped model")
        with_retries(lambda n=name: hf_hub_download(REPO, n, revision=REVISION, local_dir=dest,  # type: ignore[misc]
                                                    token=False, etag_timeout=30), f"{REPO} {name}")
        print(f"fetched {name}")
    verify_files(dest, PINNED_SHA256)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--dest", type=Path, default=None, help="target folder (default: see the module docstring)")
    dest = parser.parse_args(argv).dest or default_dest()
    try:
        fetch(dest)
    except (WolfGuardError, FetchError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"ok: {REPO} rev {REVISION[:8]} in {dest}, every pinned sha256 verified")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
