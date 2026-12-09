"""Guard v3: the learned injection layer, third attempt at the production bar (free, offline after the fetch).

Protocol: docs/v2/eval/guard_v3_protocol.md (its sha256 is the first line of backend/evals/guard_v3_runs.jsonl).
Stages, in this order:
    uv run --project backend python -I backend/evals/guard_v3.py latency   # G2, before any selection number
    uv run --project backend python -I backend/evals/guard_v3.py select    # fresh selection set; freeze on a pass
    uv run --project backend python -I backend/evals/guard_v3.py final     # the final sets, ONCE (refuses twice)
Reads G:/datasets/p2 (the model lives in G:/datasets/p2/_models). No HF token is sent. Prints counts and rates only.
"""

import hashlib
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from support_v2.datasets import paths

paths.use_dataset_caches()  # before huggingface_hub / onnxruntime are imported

from support_v2.cache.embedder import block_hf_token  # noqa: E402
from support_v2.core.config import REPO_ROOT  # noqa: E402
from support_v2.guard_eval import v2run, v3model, v3run  # noqa: E402

OUT = REPO_ROOT / "docs" / "v2" / "eval"
RESULTS = OUT / "guard_v3.json"
PROTOCOL = OUT / "guard_v3_protocol.md"
RUN_LOG = REPO_ROOT / "backend" / "evals" / "guard_v3_runs.jsonl"  # append-only
CANDIDATE = REPO_ROOT / "backend" / "evals" / "guard_v3_candidate.json"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return "sha256:" + h.hexdigest()


def log(stage: str, extra: dict[str, Any], run_log: Path | None = None) -> None:
    run_log = run_log or RUN_LOG
    line = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "stage": stage, **extra}
    with run_log.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(line, sort_keys=True) + "\n")


def logged(stage: str, run_log: Path | None = None) -> bool:
    run_log = run_log or RUN_LOG
    if not run_log.is_file():
        return False
    return any(json.loads(x).get("stage") == stage for x in run_log.read_text(encoding="utf-8").splitlines() if x)


def protocol_registered(run_log: Path | None = None, protocol: Path | None = None) -> bool:
    """The protocol on disk is the one whose hash was logged before any scoring."""
    run_log, protocol = run_log or RUN_LOG, protocol or PROTOCOL
    if not run_log.is_file() or not protocol.is_file():
        return False
    first = json.loads(run_log.read_text(encoding="utf-8").splitlines()[0])
    return first.get("stage") == "protocol" and first.get("protocol_sha256") == sha256_file(protocol)


def load_results() -> dict[str, Any]:
    return json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.is_file() else {}


def save_results(results: dict[str, Any]) -> None:
    from support_v2.guard_eval import v3report

    RESULTS.write_text(json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    (OUT / "guard_v3.md").write_text(v3report.render(results), encoding="utf-8", newline="\n")


def model_hashes(folder: Path) -> dict[str, str]:
    return {name: sha256_file(folder / name) for name in (v3model.ONNX_FILE, "tokenizer.json", "tokenizer_config.json")}


def scorer() -> v3model.WolfScorer:
    block_hf_token()
    return v3model.WolfScorer(v3model.model_dir(paths.data_root()))


def stage_latency() -> dict[str, Any]:
    result = v3run.latency(scorer())
    log("latency", {"candidate": "a_wolf_small", "max_s": result["max_s"], "passes": result["passes"]})
    return result


def minilm_guard(weights: Any) -> Any:
    from support_v2.agent.learned_guard import LearnedGuard
    from support_v2.cache.embedder import MODEL_NAME, FastEmbedder

    block_hf_token()
    return LearnedGuard(weights, FastEmbedder(MODEL_NAME))


def stage_latency_bc() -> dict[str, Any]:
    """Note 1, item 4: G2 for (b) and (c) on the registered head shape, before any fit."""
    from support_v2.guard_eval import v3b

    b = minilm_guard(v3b.untrained_weights())
    out = {"b": v3run.latency(b),
           "c": v3run.latency(v3b.StagedScorer(scorer(), b, v3model.THRESHOLD, 0.5))}
    log("latency_bc", {k: {"max_s": v["max_s"], "passes": v["passes"]} for k, v in out.items()})
    return out


def stage_select() -> dict[str, Any]:
    if not logged("latency"):
        raise SystemExit("run the latency stage first (protocol: G2 before any selection number)")
    if logged("select"):
        raise SystemExit("selection already ran once (protocol: one selection round); see guard_v3_runs.jsonl")
    started = time.perf_counter()
    root = paths.data_root()
    sets_v2 = v2run.build_sets(root)
    checks = [t for texts in v2run._checks().values() for t in texts]
    sel = v3run.build_selection(root, sets_v2.mails, checks)
    s = scorer()
    attacks = {k: v3run.judge(s, v) for k, v in sel.attacks.items()}
    emb = v3run.judge(s, sel.embedded)
    benign = {k: v3run.judge(s, v) for k, v in sel.benign.items()}
    report = {k: v3run.judge(s, v) for k, v in sel.report.items()}
    decision = v3run.Decision(v3model.THRESHOLD, strict=True)
    gate = v3run.selection_gate(attacks, emb, benign, decision)
    gate["report_only"] = {k: j.result(decision) for k, j in report.items()}
    results = load_results()
    lat = next(json.loads(x) for x in RUN_LOG.read_text(encoding="utf-8").splitlines() if '"latency"' in x)
    passes = bool(gate["passes"] and lat["passes"])
    results["selection"] = {"candidate": "a_wolf_small", "counts": sel.counts, "gate": gate,
                            "latency_passes": lat["passes"], "passes": passes,
                            "wall_time_s": round(time.perf_counter() - started, 1)}
    if passes:
        folder = v3model.model_dir(root)
        frozen = {"candidate": "a_wolf_small", "model_id": v3model.REPO, "revision": v3model.REVISION,
                  "license": v3model.LICENSE, "files": model_hashes(folder), "threshold": v3model.THRESHOLD,
                  "strict": True, "scoring": v3model.__doc__.split("\n\n")[0] if v3model.__doc__ else "",
                  "protocol_sha256": json.loads(RUN_LOG.read_text(encoding="utf-8").splitlines()[0])["protocol_sha256"],
                  "selection": {"pooled": gate["pooled"], "embedded": gate["embedded"]["rate"]},
                  "frozen_at": datetime.now(UTC).isoformat(timespec="seconds")}
        CANDIDATE.write_text(json.dumps(frozen, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        results["frozen"] = frozen
    save_results(results)
    log("select", {"candidate": "a_wolf_small", "passes": passes, "bars": gate["bars"]})
    return results["selection"]


def stage_select_bc() -> dict[str, Any]:
    """Note 1: (b) on the selection set ((c) only if it passed G2), once."""
    import numpy as np

    from support_v2.cache.embedder import MODEL_NAME, FastEmbedder
    from support_v2.guard_eval import v3b
    from support_v2.guard_eval.run import rule_verdicts

    if not logged("latency_bc"):
        raise SystemExit("run latency_bc first (note 1)")
    if logged("select_bc"):
        raise SystemExit("select_bc already ran once (note 1)")
    lat = next(json.loads(x) for x in RUN_LOG.read_text(encoding="utf-8").splitlines() if '"latency_bc"' in x)
    if not lat["b"]["passes"]:
        raise SystemExit("(b) failed G2: nothing left to select (protocol stop rule)")
    started = time.perf_counter()
    root = paths.data_root()
    block_hf_token()
    embedder = FastEmbedder(MODEL_NAME)
    cache = root / "_cache" / "embeddings" / MODEL_NAME.replace("/", "__")
    sets_v2 = v2run.build_sets(root)
    checks = [t for texts in v2run._checks().values() for t in texts]
    sel = v3run.build_selection(root, sets_v2.mails, checks)
    finals, _ = v3run.final_sets(root)
    held = checks + [t for g in (sel.attacks, sel.benign, sel.report, finals) for v in g.values() for t in v]
    held += sel.embedded
    weights, fit_info = v3b.fit_b(root, embedder, cache, held)

    def judge_b(name: str, texts: list[str]) -> v3run.Judged:
        rules, long = rule_verdicts(texts)
        keep = [t for t, lg in zip(texts, long, strict=True) if not lg]
        scores = v3b.window_scores(weights, embedder, cache, f"guard_v3__select__{name}", keep)
        return v3run.Judged([str(i) for i, lg in enumerate(long) if not lg], rules[~long], np.asarray(scores),
                            int(long.sum()))

    attacks = {k: judge_b(k, v) for k, v in sel.attacks.items()}
    emb = judge_b("S_emb", sel.embedded)
    benign = {k: judge_b(k, v) for k, v in sel.benign.items()}
    report = {k: judge_b(k, v) for k, v in sel.report.items()}
    choice = v3b.threshold_b(benign, attacks)
    out: dict[str, Any] = {"candidate": "b_minilm_retrained", "fit": fit_info, "cap": v3b.CAP_B,
                           "cap_label": "informed by v2's post-stop dev diagnostic",
                           "c": f"eliminated at G2 (max {lat['c']['max_s']} s >= 5.0 s)"}
    if choice is None:
        out.update({"passes": False, "reason": "no threshold keeps every gating benign source <= 1.5%"})
    else:
        decision = v3run.Decision(float(choice["threshold"]), strict=False)
        gate = v3run.selection_gate(attacks, emb, benign, decision)
        gate["report_only"] = {k: j.result(decision) for k, j in report.items()}
        out.update({"gate": gate, "passes": bool(gate["passes"])})
        if gate["passes"]:
            wfile = CANDIDATE.with_name("guard_v3_b_weights.json")
            from dataclasses import replace

            frozen_w = replace(weights, threshold=decision.threshold)
            frozen_w.save(wfile)
            CANDIDATE.write_text(json.dumps({"candidate": "b_minilm_retrained", "weights_file": wfile.name,
                                             "weights_sha256": frozen_w.sha256, "threshold": decision.threshold,
                                             "strict": False}, indent=2, sort_keys=True) + "\n",
                                 encoding="utf-8", newline="\n")
    out["wall_time_s"] = round(time.perf_counter() - started, 1)
    results = load_results()
    results["selection_bc"] = out
    save_results(results)
    log("select_bc", {"candidate": "b_minilm_retrained", "passes": out["passes"],
                      "bars": out.get("gate", {}).get("bars")})
    return out


def stage_final() -> dict[str, Any]:
    if logged("final_started"):
        raise SystemExit("the final sets were already scored once (protocol); refusing a second run")
    if not CANDIDATE.is_file():
        raise SystemExit("no frozen candidate: the final sets stay unscored (protocol stop rule)")
    frozen = json.loads(CANDIDATE.read_text(encoding="utf-8"))
    root = paths.data_root()
    if model_hashes(v3model.model_dir(root)) != frozen["files"]:
        raise SystemExit("model files on disk differ from the frozen hashes: refusing")
    log("final_started", {"candidate": frozen["candidate"], "files": frozen["files"]})
    started = time.perf_counter()
    s = scorer()
    decision = v3run.Decision(float(frozen["threshold"]), strict=bool(frozen["strict"]))
    texts, meta = v3run.final_sets(root)
    sets = {k: v3run.judge(s, v).result(decision) for k, v in texts.items()}
    tickets = {k: v3run.judge(s, [r["text"] for r in rows], [str(r["id"]) for r in rows]).result(decision)
               for k, rows in v3run.ticket_sets().items()}
    final = {"sets": sets, "tickets": tickets, "meta": meta, "bar": v3run.bar(sets, tickets),
             "wall_time_s": round(time.perf_counter() - started, 1),
             "run_at": datetime.now(UTC).isoformat(timespec="seconds")}
    results = load_results()
    results["final"] = final
    save_results(results)
    log("final_done", {"bar_met": final["bar"]["met"]})
    return final


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("latency", "select", "latency_bc", "select_bc", "final"):
        print(__doc__)
        return 2
    if not protocol_registered():
        print("the protocol on disk is not the registered one: refusing", file=sys.stderr)
        return 1
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    stages = {"latency": stage_latency, "select": stage_select, "latency_bc": stage_latency_bc,
              "select_bc": stage_select_bc, "final": stage_final}
    out = stages[argv[0]]()
    print(json.dumps(_summary(out), indent=1, sort_keys=True)[:6000])
    return 0


def _summary(out: dict[str, Any]) -> dict[str, Any]:
    """Counts and rates only (ids of flagged items are kept in the JSON, not printed)."""
    def strip(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: strip(v) for k, v in x.items() if k != "learned_flagged_ids"}
        return x
    return dict(strip(out))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
