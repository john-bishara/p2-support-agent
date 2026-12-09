"""Where the datasets and every model / hub cache live: G:/datasets/p2 (P2V2_DATASETS_DIR overrides it, for tests).

`use_dataset_caches` must run before huggingface_hub or fastembed is imported, so nothing lands on C: (fastembed's
default cache is the system temp dir; the hub's is ~/.cache/huggingface).
"""

import os
from pathlib import Path

DEFAULT_ROOT = Path("G:/datasets/p2")


def data_root() -> Path:
    return Path(os.environ.get("P2V2_DATASETS_DIR") or DEFAULT_ROOT)


def available(root: Path | None = None) -> bool:
    return (root or data_root()).is_dir()


def use_dataset_caches(root: Path | None = None) -> Path:
    """Point the HF hub and fastembed caches under `root/_cache`, and never send a token (public data only)."""
    base = root or data_root()
    cache = base / "_cache"
    os.environ["HF_HOME"] = str(cache / "hf")
    os.environ["HF_HUB_CACHE"] = str(cache / "hf" / "hub")
    os.environ["HF_XET_CACHE"] = str(cache / "hf" / "xet")
    os.environ["FASTEMBED_CACHE_PATH"] = str(cache / "fastembed")
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"  # noqa: S105  # fastembed's download has no token arg (I5)
    for var in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        os.environ.pop(var, None)
    os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")
    return cache
