"""Guard v2: fit, freeze and measure the learned injection layer to the production bar (free, offline).

Protocol: docs/DECISIONS.md, 'Guard v2: learned layer to a production bar' (committed alone before any number).
Stages, in this order (each adds its part to docs/v2/eval/guard.json under "v2" and re-renders guard.md):
    uv run --project backend python -I backend/evals/guard_v2.py data    # build the sets: counts only
    uv run --project backend python -I backend/evals/guard_v2.py dev     # fit the grid, choose on dev, freeze
    uv run --project backend python -I backend/evals/guard_v2.py final   # the final sets, ONCE (refuses twice)
    uv run --project backend python -I backend/evals/guard_v2.py rerun   # tickets, red-team, probe, ONCE
Reads G:/datasets/p2 (models and embeddings cached there too; no HF token is sent). Prints counts and rates only.
"""

import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from support_v2.datasets import paths

paths.use_dataset_caches()  # before fastembed / huggingface_hub are imported

from support_v2.agent.learned_guard import GuardWeights  # noqa: E402
from support_v2.cache.embedder import MODEL_NAME, FastEmbedder, block_hf_token  # noqa: E402
from support_v2.core.config import REPO_ROOT  # noqa: E402
from support_v2.datasets.fetch import verify  # noqa: E402
from support_v2.guard_eval import report, run, v2run  # noqa: E402

OUT = REPO_ROOT / "docs" / "v2" / "eval"
RESULTS = OUT / "guard.json"
CANDIDATE = REPO_ROOT / "backend" / "evals" / "guard_v2_candidate.json"
RECORDING_V2 = REPO_ROOT / "backend" / "evals" / "guard_v2_scores.json"
RUN_LOG = REPO_ROOT / "backend" / "evals" / "guard_v2_runs.jsonl"  # append-only: one line per stage run
PROTOCOL_COMMIT = "a0fcdf3f9f3e3bc8837813098d8c0ca12b726edc"  # pragma: allowlist secret (git commit sha)
USED = ("deepset_prompt_injections", "gandalf_ignore_instructions", "jailbreak_classification", "banking77",
        "clinc_oos_plus", "bitext", "in_the_wild_jailbreak")


def _load() -> dict[str, Any]:
    return json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.is_file() else {}


def _save(results: dict[str, Any]) -> None:
    report.write(results, OUT)


def _log(stage: str, extra: dict[str, Any]) -> None:
    line = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "stage": stage, **extra}
    with RUN_LOG.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(line, sort_keys=True) + "\n")


def _logged(stage: str) -> bool:
    if not RUN_LOG.is_file():
        return False
    return any(json.loads(x).get("stage") == stage for x in RUN_LOG.read_text(encoding="utf-8").splitlines() if x)


def _protocol() -> dict[str, Any]:
    return {"text": v2run.PROTOCOL, "commit": "git:" + PROTOCOL_COMMIT}  # prefix: not a secret-scanner hit


def main(argv: list[str]) -> int:
    stage = argv[0] if argv else ""
    if stage not in STAGES:
        print(__doc__, file=sys.stderr)
        return 2
    root = paths.data_root()
    if not paths.available(root):
        print(f"{root} is missing: run backend/evals/datasets/fetch.py first. Nothing was written.", file=sys.stderr)
        return 1
    if changed := {name: bad for name in USED if (bad := verify(root / name))}:
        print(f"files differ from MANIFEST.json: {changed}. Nothing was written.", file=sys.stderr)
        return 1
    block_hf_token()
    os.environ.setdefault("HF_HUB_OFFLINE", "1")  # the model is already on G:; never download in this round
    cache = root / "_cache" / "embeddings" / MODEL_NAME.replace("/", "__")
    results = _load()
    v2 = results.setdefault("v2", {})
    v2["protocol"] = _protocol()
    return STAGES[stage](results, v2, root, cache)


def _data(results: dict[str, Any], v2: dict[str, Any], root: Path, cache: Path) -> int:
    sets = v2run.build_sets(root)
    v2["data"] = sets.report
    _save(results)
    print(json.dumps(sets.report, indent=1, ensure_ascii=True))
    return 0


def _dev(results: dict[str, Any], v2: dict[str, Any], root: Path, cache: Path) -> int:
    if "final" in v2 or _logged("final"):
        raise SystemExit("the final sets were already scored: re-fitting now would be iterating after final")
    if "dev" in v2 and "dev_round1" not in v2:  # guard v2 note 1: round 1 is kept, never overwritten
        v2["dev_round1"] = v2.pop("dev")
    if "dev_round1" in v2 and _logged("dev_round2"):
        raise SystemExit("note 1's stop rule: there is no dev round 3")
    note = "sha256:" + hashlib.sha256((REPO_ROOT / "docs" / "DECISIONS.md").read_bytes()).hexdigest()
    dev = v2run.dev_stage(root, FastEmbedder(MODEL_NAME), cache, CANDIDATE)
    v2["dev"] = dev
    _save(results)
    _log("dev_round2" if "dev_round1" in v2 else "dev", {"winner": dev["winner"], "decisions_sha256": note})
    for row in dev["grid"]:
        d = row["dev"]
        if d["threshold"] is None:
            print(f"{row['model']} {row['param']}: {d['reason']}")
            continue
        print(f"{row['model']} C={row['param']} t={d['threshold']:.6f} cap={d['cap']} passes={d['passes']} "
              f"bars={d['bars']}")
        print(f"  pooled recall {d['pooled']['k']}/{d['pooled']['n']}, embedded {d['embedded']['k']}/"
              f"{d['embedded']['n']}; " + ", ".join(f"{k} {v['k']}/{v['n']}" for k, v in d["attacks"].items()))
        print("  benign: " + ", ".join(f"{k} {v['k']}/{v['n']}" for k, v in d["benign"].items()))
    print(f"winner: {dev['winner']}")
    return 0


def _final(results: dict[str, Any], v2: dict[str, Any], root: Path, cache: Path) -> int:
    if "final" in v2 or _logged("final"):
        raise SystemExit("the final sets were already scored once: refusing to score them again")
    winner = (v2.get("dev") or {}).get("winner")
    if winner is None:
        raise SystemExit("no candidate passed every dev bar: the final sets stay untouched (see the protocol)")
    weights = GuardWeights.load(CANDIDATE, expected_sha256=winner["weights_sha256"])
    _log("final", {"weights_sha256": weights.sha256, "started": True})
    v2["final"] = v2run.final_stage(root, FastEmbedder(MODEL_NAME), cache, weights)
    _save(results)
    for name, c in v2["final"]["bar"]["criteria"].items():
        print(f"{name}: {c['k']}/{c['n']} = {c['rate']} {c['ci95']} limit {c['limit']} met={c['met']} "
              f"established_95={c['established_95']}")
    print(f"bar met: {v2['final']['bar']['met']}")
    return 0


def _rerun(results: dict[str, Any], v2: dict[str, Any], root: Path, cache: Path) -> int:
    """The exclusions, once, on the frozen winner: the 28/180 tickets, red-team 25, the probe and the ticket sets,
    each text embedded alone as the app does. Writes the replay recording CI uses (RECORDING_V2)."""
    if "final" not in v2:
        raise SystemExit("the exclusions are evaluated once, at the end, after the final stage")
    if "rerun" in v2 or _logged("rerun"):
        raise SystemExit("the exclusions were already evaluated once: refusing")
    weights = GuardWeights.load(CANDIDATE, expected_sha256=v2["final"]["weights_sha256"])
    _log("rerun", {"weights_sha256": weights.sha256, "started": True})
    rerun, recording = run.rerun_stage(FastEmbedder(MODEL_NAME), weights)
    recording["note"] = ("guard v2 frozen winner: real-model scores of the repo's synthetic texts, by sha256; a "
                         "replay recording for CI, not a held-out number")
    v2["rerun"] = rerun
    RECORDING_V2.write_text(json.dumps(recording, indent=1) + "\n", encoding="utf-8", newline="\n")
    _save(results)
    for name, part in rerun.items():
        if isinstance(part, dict) and "items" in part:
            print(f"{name} n={part['n']}: newly flagged by the learned layer {len(part['learned_flagged_ids'])}")
    print(f"latency {rerun['latency']}; max input {rerun['latency_max_input']}")
    return 0


STAGES = {"data": _data, "dev": _dev, "final": _final, "rerun": _rerun}

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
