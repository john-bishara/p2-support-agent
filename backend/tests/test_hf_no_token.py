"""No HF token is ever sent (PLAN-EXT ground rule; review I5). fastembed's model download has no token argument, so
the environment must disable the implicit token before huggingface_hub is imported."""

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from support_v2.core.config import REPO_ROOT

CHILD = """
import os, sys
from pathlib import Path
from support_v2.datasets import paths
paths.use_dataset_caches(Path(sys.argv[1]))
import huggingface_hub
from huggingface_hub import constants
assert constants.HF_HUB_DISABLE_IMPLICIT_TOKEN is True
assert "HF_TOKEN" not in os.environ and "HUGGING_FACE_HUB_TOKEN" not in os.environ
assert huggingface_hub.get_token() is None
print("no-token-ok")
"""


def test_dataset_caches_disable_the_implicit_hf_token(tmp_path: Path) -> None:
    fake = "hf_fake_for_test"  # pragma: allowlist secret
    env = {**os.environ, "HF_TOKEN": fake, "HUGGING_FACE_HUB_TOKEN": fake}
    out = subprocess.run(
        [sys.executable, "-c", CHILD, str(tmp_path)], env=env, capture_output=True, text=True, timeout=120, check=False
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert "no-token-ok" in out.stdout


HUB_MODULES = (
    "huggingface_hub",
    "fastembed",
    "support_v2.cache",
    "support_v2.intent_eval",
    "support_v2.datasets.fetch",
)


def _first_call_line(tree: ast.Module) -> int:
    for node in tree.body:
        is_call = isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        if is_call and "use_dataset_caches" in ast.unparse(node):
            return node.lineno
    raise AssertionError("use_dataset_caches() is not called at module level")


def test_eval_clis_set_the_env_before_importing_the_hub_or_fastembed() -> None:
    for rel in ("backend/evals/datasets/fetch.py", "backend/evals/intent_eval.py"):
        tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
        first = _first_call_line(tree)
        for node in tree.body:
            if isinstance(node, ast.ImportFrom | ast.Import):
                names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
                if any(n.startswith(HUB_MODULES) for n in names):
                    assert node.lineno > first, f"{rel}:{node.lineno} imports {names} before use_dataset_caches()"


def test_the_app_embedder_never_sends_an_hf_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Re-review N1: the api's FastEmbedder (used by the learned guard) loads fastembed outside the eval CLIs."""
    import types

    from support_v2.cache import embedder

    seen: dict[str, object] = {}

    class FakeTextEmbedding:
        def __init__(self, model_name: str, **kwargs: object) -> None:
            seen["token"] = os.environ.get("HF_TOKEN"), os.environ.get("HUGGING_FACE_HUB_TOKEN")
            seen["implicit"] = os.environ.get("HF_HUB_DISABLE_IMPLICIT_TOKEN")

        def embed(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, 0.0] for _ in texts]

    monkeypatch.setenv("HF_TOKEN", "hf_fake_for_test")  # pragma: allowlist secret
    monkeypatch.setenv("HUGGING_FACE_HUB_TOKEN", "hf_fake_for_test")  # pragma: allowlist secret
    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=FakeTextEmbedding))
    embedder.FastEmbedder(verify=lambda: None).embed(["hi"])  # the file pin has its own test (test_embedder_pin)
    assert seen == {"token": (None, None), "implicit": "1"}
