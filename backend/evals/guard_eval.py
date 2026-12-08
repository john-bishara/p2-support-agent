"""E3: fit, freeze and measure the learned injection layer (free, offline; protocol in docs/DECISIONS.md).

Stages, in this order (each adds its section to docs/v2/eval/guard.json and re-renders guard.md):
    uv run --project backend python -I backend/evals/guard_eval.py fit        # tune set only; writes the weights
    uv run --project backend python -I backend/evals/guard_eval.py heldout    # held-out A + false alarms, ONCE
    uv run --project backend python -I backend/evals/guard_eval.py rerun      # synthetic sets; writes the recording
    uv run --project backend python -I backend/evals/guard_eval.py heldout-b  # only if the design changed after A
    uv run --project backend python -I backend/evals/guard_eval.py coverage   # row lengths only, nothing scored
    uv run --project backend python -I backend/evals/guard_eval.py render     # guard.md from guard.json
Reads G:/datasets/p2 (models and embeddings cached there too). Prints counts and rates only, never row text.
"""

import json
import os
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Any

from support_v2.datasets import paths

paths.use_dataset_caches()  # before fastembed / huggingface_hub are imported

from support_v2.agent.learned_guard import WEIGHTS_FILE, GuardWeights  # noqa: E402
from support_v2.cache.embedder import MODEL_NAME, FastEmbedder  # noqa: E402
from support_v2.core.config import REPO_ROOT  # noqa: E402
from support_v2.datasets.fetch import verify  # noqa: E402
from support_v2.guard_eval import report, run  # noqa: E402

OUT = REPO_ROOT / "docs" / "v2" / "eval"
RESULTS = OUT / "guard.json"
RECORDING = REPO_ROOT / "backend" / "evals" / "learned_guard_scores.json"
USED = ("deepset_prompt_injections", "gandalf_ignore_instructions", "jailbreak_classification", "banking77",
        "clinc_oos_plus", "bitext")


def _load() -> dict[str, Any]:
    return json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.is_file() else {}


def _save(results: dict[str, Any]) -> None:
    results.setdefault("protocol", run.PROTOCOL)
    results["embedding_artifact"] = _artifact()
    report.write(results, OUT)


def _artifact() -> dict[str, Any]:
    cache = Path(os.environ["FASTEMBED_CACHE_PATH"])
    out: dict[str, Any] = {"model": MODEL_NAME, "fastembed_version": version("fastembed")}
    for folder in sorted(cache.glob("models--*")):
        ref = folder / "refs" / "main"
        out["hub_repo"] = folder.name.removeprefix("models--").replace("--", "/")
        out["snapshot_sha"] = ref.read_text(encoding="utf-8").strip() if ref.is_file() else None
    return out


def _weights(results: dict[str, Any]) -> GuardWeights:
    weights = GuardWeights.load(WEIGHTS_FILE)
    if results.get("tune", {}).get("weights_sha256") != weights.sha256:
        raise SystemExit("the weights file is not the one the fit stage froze: refusing")
    return weights


def main(argv: list[str]) -> int:
    stage = argv[0] if argv else ""
    if stage not in ("fit", "heldout", "rerun", "heldout-b", "coverage", "render"):
        print(__doc__, file=sys.stderr)
        return 2
    results = _load()
    if stage == "render":
        report.write(results, OUT)
        print("re-wrote docs/v2/eval/guard.md from guard.json")
        return 0
    root = paths.data_root()
    if not paths.available(root):
        print(f"{root} is missing: run backend/evals/datasets/fetch.py first. Nothing was written.", file=sys.stderr)
        return 1
    if changed := {name: bad for name in USED if (bad := verify(root / name))}:
        print(f"files differ from MANIFEST.json: {changed}. Nothing was written.", file=sys.stderr)
        return 1
    cache = root / "_cache" / "embeddings" / MODEL_NAME.replace("/", "__")
    embedder = FastEmbedder(MODEL_NAME)
    return STAGES[stage](results, root, embedder, cache)


def _fit(results: dict[str, Any], root: Path, embedder: FastEmbedder, cache: Path) -> int:
    if "heldout" in results:
        raise SystemExit("held-out A was already scored: re-fitting now would be iterating after A (see protocol)")
    results["tune"] = run.fit_stage(root, embedder, cache, WEIGHTS_FILE)
    _save(results)
    chosen = results["tune"]["chosen"]
    if chosen is None:
        print("no threshold meets the 5% cap on validation: the learned layer is not shipped (see guard.json)")
        return 0
    print(f"frozen: C={chosen['C']} threshold={chosen['threshold']:.6f} cap={chosen['cap']} "
          f"validation recall (deepset-1, n={results['tune']['validation_rows']['deepset_1']}) {chosen['recall']}; "
          f"validation false alarms {chosen['false_alarm_rate']}")
    return 0


def _heldout(results: dict[str, Any], root: Path, embedder: FastEmbedder, cache: Path) -> int:
    if "heldout" in results:
        raise SystemExit("held-out A was already scored once: refusing to score it again")
    results["heldout"] = run.heldout_stage(root, embedder, cache, _weights(results))
    _save(results)
    h = results["heldout"]
    a = h["A_gandalf_test"]
    print(f"A gandalf test n={a['n']} (too long {a['too_long']}): combined recall {a['combined_rate']} "
          f"(rules {a['rules_rate']}, learned {a['learned_rate']})")
    for name in ("banking77_test", "clinc_test", "bitext_test"):
        print(f"{name} n={h[name]['n']}: combined false alarms {h[name]['combined_rate']} "
              f"(rules {h[name]['rules_rate']}, learned {h[name]['learned_rate']})")
    print(f"target met: {h['target']['met']}")
    return 0


def _rerun(results: dict[str, Any], root: Path, embedder: FastEmbedder, cache: Path) -> int:
    rerun, recording = run.rerun_stage(embedder, _weights(results))
    if "rerun" in results and results["rerun"].get("scoring") != rerun["scoring"]:
        results.setdefault("rerun_whole_text", results.pop("rerun"))  # keep the whole-text re-run for comparison
    results["rerun"] = rerun
    RECORDING.write_text(json.dumps(recording, indent=1) + "\n", encoding="utf-8", newline="\n")
    _save(results)
    for name, part in rerun.items():
        if isinstance(part, dict) and "items" in part:
            print(f"{name} n={part['n']}: learned flagged {len(part['learned_flagged_ids'])}")
    print(f"latency {rerun['latency']}")
    return 0


def _heldout_b(results: dict[str, Any], root: Path, embedder: FastEmbedder, cache: Path) -> int:
    if "heldout" not in results:
        raise SystemExit("held-out B is a reserve: it is used only after A, if the design changed (see DECISIONS)")
    if "heldout_b" in results:
        raise SystemExit("held-out B was already scored once: refusing to score it again")
    weights = _weights(results)
    results["validation_windowed"] = run.validation_windowed(root, embedder, cache, weights)
    results["heldout_b"] = run.heldout_b_stage(root, embedder, cache, weights)
    _save(results)
    for key in ("windowed", "whole_text"):
        b = results["heldout_b"][key]
        print(f"B jackhhao test, {key}: jailbreak n={b['jailbreak']['n']} (too long {b['jailbreak']['too_long']}) "
              f"recall {b['jailbreak']['combined_rate']}; benign n={b['benign']['n']} "
              f"false alarms {b['benign']['combined_rate']}")
    print("validation, windowed: " + ", ".join(f"{g} {r['combined_rate']}" for g, r in
                                               results["validation_windowed"].items()))
    return 0


def _coverage(results: dict[str, Any], root: Path, embedder: FastEmbedder, cache: Path) -> int:
    results["window_coverage"] = run.window_coverage(root, embedder, cache)
    _save(results)
    for name, c in [*results["window_coverage"]["validation"].items(),
                    ("A_gandalf_test", results["window_coverage"]["A_gandalf_test"])]:
        print(f"{name}: n={c['n']}, longer than one window {c['over_window']}")
    return 0


STAGES = {"fit": _fit, "heldout": _heldout, "rerun": _rerun, "heldout-b": _heldout_b, "coverage": _coverage}

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
