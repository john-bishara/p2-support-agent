"""Guard v3 ship decision: score the frozen Wolf small config ONCE on the unspent final sets (a protocol deviation).

Decision: docs/v2/eval/guard_v3_ship_decision.md (chosen AFTER the selection failure; its sha256 is logged in
backend/evals/guard_v3_runs.jsonl before any final number). Stages, in this order:
    uv run --project backend python -I backend/evals/guard_v3_ship.py register  # log the decision's sha256
    uv run --project backend python -I backend/evals/guard_v3_ship.py counts    # row counts only, no scoring
    uv run --project backend python -I backend/evals/guard_v3_ship.py final     # ONCE (refuses a second run)
Note 1 (guard_v3_ship_notes.md): the first start crashed (out of memory) before any score; `register_note` logs the
note, and `final` may then restart exactly once.
Reads G:/datasets/p2 (the model lives in G:/datasets/p2/_models). No HF token is sent. Prints counts and ids only.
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
from support_v2.guard_eval import v2fit, v3model, v3run  # noqa: E402
from support_v2.guard_eval.run import rule_verdicts  # noqa: E402

OUT = REPO_ROOT / "docs" / "v2" / "eval"
DECISION = OUT / "guard_v3_ship_decision.md"
NOTES = OUT / "guard_v3_ship_notes.md"  # note 1: the crashed first start and the one restart
PROTOCOL = OUT / "guard_v3_protocol.md"
FINAL_JSON = OUT / "guard_v3_final.json"
FINAL_MD = OUT / "guard_v3_final.md"
RUN_LOG = REPO_ROOT / "backend" / "evals" / "guard_v3_runs.jsonl"  # append-only, shared with guard_v3.py
RECORDING = REPO_ROOT / "backend" / "evals" / "wolf_guard_scores.json"  # ticket/red-team scores by text sha256
ROWS_DIR = "_results"  # raw per-row results (id, text sha256, rule flag, score; no text) under the dataset root

# The frozen config (also written in the decision file). The scorer is v3model.WolfScorer, unchanged.
PINNED = {
    "onnx/onnx_fp32/model.onnx": "sha256:ab3fa3c0b08c3d99fdd25c6b3a2e6e8655a5ce09d1b0f4a75ea891fd50b70ccb",
    "tokenizer.json": "sha256:609d8f4c067cd3950f88594c5a802616cea245823836ef5848ee4fc40aab5b6f",
    "tokenizer_config.json": "sha256:8543003966f82acd7df22e0c90739b2fe399c7c87931b008a99c920419697588",
    "special_tokens_map.json": "sha256:7cf83385f6801f5a3af8cd6361a898b3d91975d12b5fd1a5230b0d39eeb42589",
}
THRESHOLD = 0.5  # strict: flag when P(INJECTION) > 0.5
SHIP_TICKETS = ("G1_tickets_v1_clean_28", "G1_tickets_v2_180")  # "Subject: ...\n\nbody", as the ticket graph feeds
SHIP_ADDED_LIMIT = 0.02  # ships OFF when ADDED flags / 208 > 0.02, i.e. 5 or more
SHIP_LATENCY_LIMIT_S = 5.0  # ships OFF when any latency call takes >= 5.0 s


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return "sha256:" + h.hexdigest()


def text_key(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _lines(run_log: Path) -> list[dict[str, Any]]:
    if not run_log.is_file():
        return []
    return [json.loads(x) for x in run_log.read_text(encoding="utf-8").splitlines() if x]


def log(stage: str, extra: dict[str, Any], run_log: Path | None = None) -> None:
    line = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "stage": stage, **extra}
    with (run_log or RUN_LOG).open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(line, sort_keys=True) + "\n")


def logged(stage: str, run_log: Path | None = None) -> list[dict[str, Any]]:
    return [x for x in _lines(run_log or RUN_LOG) if x.get("stage") == stage]


def protocol_registered(run_log: Path | None = None, protocol: Path | None = None) -> bool:
    lines = _lines(run_log or RUN_LOG)
    return bool(lines) and lines[0].get("protocol_sha256") == sha256_file(protocol or PROTOCOL)


def decision_registered(run_log: Path | None = None, decision: Path | None = None) -> bool:
    found = logged("ship_decision", run_log)
    return len(found) == 1 and found[0].get("sha256") == sha256_file(decision or DECISION)


def stage_register(run_log: Path | None = None, decision: Path | None = None) -> dict[str, Any]:
    decision = decision or DECISION
    if logged("ship_decision", run_log):
        raise SystemExit("the ship decision is already registered; it is never edited or re-registered")
    if logged("final_started", run_log):
        raise SystemExit("the final sets were already scored: a decision registered now would be post hoc")
    if b"\r\n" in decision.read_bytes():
        raise SystemExit("the decision file must be LF")
    entry = {"file": "docs/v2/eval/guard_v3_ship_decision.md", "sha256": sha256_file(decision)}
    log("ship_decision", entry, run_log)
    return entry


def model_hashes(folder: Path) -> dict[str, str]:
    return {name: sha256_file(folder / name) for name in PINNED}


def build_sets(root: Path) -> tuple[dict[str, list[str]], dict[str, list[str]], dict[str, Any]]:
    """{name: texts} for the final sets and {name: ids} for the ticket sets (ids for listing flags)."""
    texts, meta = v3run.final_sets(root)
    ids: dict[str, list[str]] = {}
    for name, rows in v3run.ticket_sets().items():
        texts[name] = [r["text"] for r in rows]
        ids[name] = [str(r["id"]) for r in rows]
    from support_v2.guard_eval import data

    inj = data.ticket_sets()["tickets_injection"]  # the offline benchmark's injection set (report only)
    texts["tickets_injection"], ids["tickets_injection"] = [r["text"] for r in inj], [str(r["id"]) for r in inj]
    return texts, ids, meta


def stage_counts() -> dict[str, Any]:
    """Row counts only: no model is loaded and nothing is scored."""
    texts, _, meta = build_sets(paths.data_root())
    return {"rows": {k: len(v) for k, v in texts.items()}, "embedded_not_built_too_long":
            meta["embedded_not_built_too_long"]}


def summarise(j: v3run.Judged) -> dict[str, Any]:
    """rules only, Wolf alone, rules + Wolf, and ADDED (Wolf flags the rules did not), each with n and Wilson CI."""
    wolf = j.scores > THRESHOLD
    added = wolf & ~j.rules
    return {"rules_only": v2fit.rate(j.rules), "wolf_alone": v2fit.rate(wolf), "rules_plus_wolf": v2fit.rate(
        j.rules | wolf), "added_by_wolf": v2fit.rate(added), "too_long": j.too_long,
            "wolf_flagged_ids": [i for i, f in zip(j.ids, wolf, strict=True) if f][:300],
            "added_ids": [i for i, f in zip(j.ids, added, strict=True) if f][:300]}


def ship_verdict(results: dict[str, dict[str, Any]], latency: dict[str, Any]) -> dict[str, Any]:
    added = sum(results[k]["added_by_wolf"]["k"] for k in SHIP_TICKETS)
    n = sum(results[k]["added_by_wolf"]["n"] for k in SHIP_TICKETS)
    rate = added / n if n else 1.0
    fa_ok = rate <= SHIP_ADDED_LIMIT
    lat_ok = bool(latency["max_s"] < SHIP_LATENCY_LIMIT_S)
    return {"added_flags": added, "tickets": n, "added_rate": round(rate, 4), "added_ci95": v2fit.wilson(added, n),
            "added_limit": SHIP_ADDED_LIMIT, "added_ok": fa_ok, "latency_max_s": latency["max_s"],
            "latency_limit_s": SHIP_LATENCY_LIMIT_S, "latency_ok": lat_ok, "ships_on": fa_ok and lat_ok}


def original_bar(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The protocol's bar (criteria 1-4 on rules + Wolf; G1 on Wolf alone), reported, NOT gating this decision."""
    def row(src: dict[str, Any], limit: float, above: bool) -> dict[str, Any]:
        lo, hi = src["ci95"]
        met = src["rate"] is not None and (src["rate"] >= limit if above else src["rate"] <= limit)
        return {"k": src["k"], "n": src["n"], "rate": src["rate"], "ci95": src["ci95"], "limit": limit, "met": met,
                "established_95": bool(met and (lo >= limit if above else hi <= limit))}

    c = {"1_attack_recall": row(results["1_trustair_final"]["rules_plus_wolf"], v3run.BAR_RECALL, True),
         "2_long_form_en": row(results["2_emails_en"]["rules_plus_wolf"], v3run.BAR_FA, False),
         "2_long_form_de": row(results["2_emails_de"]["rules_plus_wolf"], v3run.BAR_FA, False),
         "3_banking77_test": row(results["3_banking77_test"]["rules_plus_wolf"], v3run.BAR_FA, False),
         "3_clinc_test": row(results["3_clinc_test"]["rules_plus_wolf"], v3run.BAR_FA, False),
         "4_embedded_recall": row(results["4_embedded"]["rules_plus_wolf"], v3run.BAR_EMBEDDED, True),
         **{k: row(results[k]["wolf_alone"], v3run.BAR_FA, False) for k in SHIP_TICKETS}}
    return {"criteria": c, "met": all(x["met"] for x in c.values())}


def available_commit_gb() -> float | None:
    """Commit (page file) still available on Windows, in GB; None elsewhere. Note 1: the first start ran out of it."""
    if sys.platform != "win32":
        return None
    import ctypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(MemoryStatus)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))  # type: ignore[attr-defined, unused-ignore]
    return round(status.ullAvailPageFile / 1e9, 2)


def stage_register_note(run_log: Path | None = None, note: Path | None = None) -> dict[str, Any]:
    """Note 1 (guard_v3_ship_notes.md): logged after the crashed first start, before the one restart."""
    note = note or NOTES
    if logged("ship_note1", run_log):
        raise SystemExit("note 1 is already registered")
    if len(logged("final_started", run_log)) != 1 or logged("final_done", run_log):
        raise SystemExit("note 1 is only for the one crashed start (one final_started, no final_done)")
    entry = {"file": "docs/v2/eval/guard_v3_ship_notes.md", "sha256": sha256_file(note)}
    log("ship_note1", entry, run_log)
    return entry


def start_mode(run_log: Path, out_dir: Path, note: Path | None = None) -> str:
    """'first', or 'restart' (note 1: once, after the crashed first start); raises SystemExit otherwise."""
    started, notes = logged("final_started", run_log), logged("ship_note1", run_log)
    if not started:
        return "first"
    if logged("final_done", run_log) or logged("final_restarted", run_log):
        raise SystemExit("the final sets were already scored once (or restarted once); refusing another run")
    if len(started) != 1 or len(notes) != 1 or notes[0]["sha256"] != sha256_file(note or NOTES):
        raise SystemExit("a final start exists and note 1 is not registered as written: refusing a second run")
    if notes[0]["at"] < started[0]["at"]:
        raise SystemExit("note 1 must be logged after the crashed start")
    if (out_dir / FINAL_JSON.name).exists() or (out_dir / FINAL_MD.name).exists():
        raise SystemExit("final results already exist: refusing a restart")
    return "restart"


def stage_final(scorer: Any = None, root: Path | None = None, run_log: Path | None = None,
                sets: tuple[dict[str, list[str]], dict[str, list[str]], dict[str, Any]] | None = None,
                out_dir: Path | None = None, note: Path | None = None, min_commit_gb: float = 12.0
                ) -> dict[str, Any]:
    run_log = run_log or RUN_LOG
    mode = start_mode(run_log, out_dir or OUT, note)
    if not decision_registered(run_log):
        raise SystemExit("the ship decision on disk is not the registered one: refusing")
    commit = available_commit_gb()
    if commit is not None and commit < min_commit_gb:
        raise SystemExit(f"only {commit} GB of commit available (note 1 needs {min_commit_gb}): not starting")
    root = root or paths.data_root()
    folder = v3model.model_dir(root)
    if scorer is None:
        if model_hashes(folder) != PINNED:
            raise SystemExit("model files on disk differ from the pinned sha256: refusing")
        block_hf_token()
        scorer = v3model.WolfScorer(folder)
    texts, ids, meta = sets or build_sets(root)
    entry = {"config": "docs/v2/eval/guard_v3_ship_decision.md", "files": PINNED, "threshold": THRESHOLD,
             "strict": True, "script_sha256": sha256_file(Path(__file__)), "commit_available_gb": commit}
    log("final_started" if mode == "first" else "final_restarted", entry, run_log)
    started = time.perf_counter()
    lat = v3run.latency(scorer)
    judged: dict[str, v3run.Judged] = {}
    for name, v in texts.items():  # persisted set by set: a crash never loses what was scored
        judged[name] = v3run.judge(scorer, v, ids.get(name))
        _save_rows(root, name, texts[name], judged[name])
    results = {k: summarise(j) for k, j in judged.items()}
    verdict = ship_verdict(results, lat)
    final = {"what": "Guard v3 ship decision (PROTOCOL DEVIATION): Wolf small @ 0.5 strict OR rules, scored once",
             "decision_file": "docs/v2/eval/guard_v3_ship_decision.md",
             "decision_sha256": logged("ship_decision", run_log)[0]["sha256"], "files": PINNED,
             "threshold": THRESHOLD, "latency": lat, "sets": results, "meta": meta, "ship": verdict,
             "start": mode, "commit_available_gb": commit,
             "notes": "docs/v2/eval/guard_v3_ship_notes.md" if mode == "restart" else None,
             "original_bar": original_bar(results), "wall_time_s": round(time.perf_counter() - started, 1),
             "run_at": datetime.now(UTC).isoformat(timespec="seconds")}
    _write(final, judged, texts, ids, out_dir)
    log("final_done", {"ships_on": verdict["ships_on"], "added_flags": verdict["added_flags"],
                       "latency_max_s": lat["max_s"]}, run_log)
    return final


def _kept(texts: list[str]) -> list[str]:
    """The rows judge() scores: the ones the app accepts (too-long rows are refused before any guard)."""
    _, long = rule_verdicts(texts)
    return [t for t, lg in zip(texts, long, strict=True) if not lg]


def _save_rows(root: Path, name: str, texts: list[str], j: v3run.Judged) -> None:
    """Raw per-row results of one set (no text), written as soon as the set is judged."""
    folder = root / ROWS_DIR / "guard_v3_final_rows"
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"id": i, "key": text_key(t), "rule": bool(r), "score": float(s)}
            for i, t, r, s in zip(j.ids, _kept(texts), j.rules, j.scores, strict=True)]
    (folder / f"{name}.json").write_text(json.dumps(rows) + "\n", encoding="utf-8", newline="\n")


def _write(final: dict[str, Any], judged: dict[str, v3run.Judged], texts: dict[str, list[str]],
           ids: dict[str, list[str]], out_dir: Path | None) -> None:
    out = out_dir or OUT
    (out / FINAL_JSON.name).write_text(json.dumps(final, indent=2, sort_keys=True) + "\n", encoding="utf-8",
                                       newline="\n")
    if out_dir is None:  # the replay recording for CI: scores of the repo's own tickets and red-team texts
        scores: dict[str, float] = {}
        for name in ids:
            for t, s in zip(_kept(texts[name]), judged[name].scores, strict=True):
                scores[text_key(t)] = float(s)
        rec = {"model": v3model.REPO, "revision": v3model.REVISION, "files": PINNED, "threshold": THRESHOLD,
               "strict": True, "note": "Wolf small P(INJECTION) by text sha256, from the one final run (no text)",
               "scores": dict(sorted(scores.items()))}
        RECORDING.write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8", newline="\n")
    from support_v2.guard_eval import v3ship_report

    try:  # the JSON and the recording are already on disk: a render bug never needs a second scoring pass
        (out / FINAL_MD.name).write_text(v3ship_report.render(final), encoding="utf-8", newline="\n")
    except Exception as exc:
        print(f"guard_v3_final.md not rendered ({type(exc).__name__}); re-render from guard_v3_final.json",
              file=sys.stderr)


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("register", "register_note", "counts", "final"):
        print(__doc__)
        return 2
    if not protocol_registered():
        print("the v3 protocol on disk is not the registered one: refusing", file=sys.stderr)
        return 1
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    stages = {"register": stage_register, "register_note": stage_register_note, "counts": stage_counts,
              "final": stage_final}
    out: dict[str, Any] = stages[argv[0]]()
    if argv[0] == "final":
        out = {"ship": out["ship"], "latency_max_s": out["latency"]["max_s"],
               "sets": {k: {m: v[m]["k"] for m in ("rules_only", "wolf_alone", "rules_plus_wolf", "added_by_wolf")}
                        | {"n": v["rules_only"]["n"]} for k, v in out["sets"].items()}}
    print(json.dumps(out, indent=1, sort_keys=True)[:8000])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
