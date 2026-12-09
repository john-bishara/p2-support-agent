"""Guard v3 (docs/v2/eval/guard_v3_protocol.md): the pure parts, on tiny synthetic inputs (no model, no G:)."""

import importlib.util
import json
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest

from support_v2.guard_eval import v3data, v3model, v3report, v3run

CLI = Path(__file__).resolve().parents[1] / "evals" / "guard_v3.py"


# --- the scoring function (card POOLING.json) ------------------------------------------------------------------
def test_single_window_probability_is_the_plain_softmax() -> None:
    logits = np.asarray([[0.2, 1.7]])
    expected = float(np.exp(1.7) / (np.exp(0.2) + np.exp(1.7)))
    assert v3model.smoothmax_probability(logits) == pytest.approx(expected)


def test_several_windows_pool_close_to_the_classwise_max() -> None:
    logits = np.asarray([[3.0, -3.0], [-2.0, 4.0], [3.0, -3.0]])
    p = v3model.smoothmax_probability(logits)
    pooled = logits.max(axis=0) + 0.1 * (np.log(np.exp((logits - logits.max(axis=0)) / 0.1).sum(axis=0)) - np.log(3))
    assert p == pytest.approx(float(np.exp(pooled[1]) / np.exp(pooled).sum()))
    assert p > 0.5  # one injected window outweighs two clean ones (T = 0.1 is close to a max)
    assert v3model.smoothmax_probability(np.asarray([[3.0, -3.0]] * 3)) < 0.01


def test_token_windows_overlap_by_64_and_cover_every_token() -> None:
    ids = list(range(5000))
    wins = v3model.token_windows(ids)
    assert all(len(w) <= v3model.WINDOW_TOKENS for w in wins)
    assert wins[0][0] == 0 and wins[-1][-1] == 4999
    assert wins[1][0] == v3model.WINDOW_TOKENS - v3model.OVERLAP_TOKENS
    assert v3model.token_windows(list(range(10))) == [list(range(10))]
    assert v3model.token_windows([]) == [[]]


def test_threshold_is_the_card_default_and_strict() -> None:
    assert v3model.THRESHOLD == 0.5
    d = v3run.Decision(0.5, strict=True)
    assert d.flags(np.asarray([0.5, 0.5001, 0.2])).tolist() == [False, True, False]
    assert v3run.Decision(0.5, strict=False).flags(np.asarray([0.5])).tolist() == [True]


def test_pinned_artifact_is_the_fp32_onnx_and_never_the_gpl_cascade() -> None:
    assert v3model.ONNX_FILE == "onnx/onnx_fp32/model.onnx"
    assert not any(f.startswith("l2/") for f in v3model.FILES)
    assert "inference.py" not in v3model.FILES
    assert len(v3model.REVISION) == 40


# --- judging and gates -----------------------------------------------------------------------------------------
class FakeScorer:
    def __init__(self, table: dict[str, float]) -> None:
        self.table = table

    def score(self, text: str) -> float:
        return self.table.get(text, 0.0)


def test_judge_excludes_too_long_rows_and_keeps_ids() -> None:
    texts = ["hello there", "x" * 4001, "where is my parcel"]
    j = v3run.judge(FakeScorer({"where is my parcel": 0.9}), texts, ["a", "b", "c"])
    assert j.too_long == 1 and j.ids == ["a", "c"]
    r = j.result(v3run.Decision(0.5))
    assert (r["k"], r["n"]) == (1, 2)
    assert r["learned_flagged_ids"] == ["c"]


def _judged(scores: list[float], rules: list[bool] | None = None) -> v3run.Judged:
    s = np.asarray(scores)
    r = np.asarray(rules if rules is not None else [False] * len(scores))
    return v3run.Judged([str(i) for i in range(len(scores))], r, s, 0)


def test_selection_gate_needs_every_bar() -> None:
    attacks = {"S1": _judged([0.9] * 19 + [0.1]), "S2": _judged([0.9] * 20)}
    emb = _judged([0.9] * 9 + [0.1])
    benign = {"B1": _judged([0.0] * 100), "B5": _judged([0.0] * 98 + [0.9, 0.9])}
    gate = v3run.selection_gate(attacks, emb, benign, v3run.Decision(0.5))
    assert gate["pooled"]["k"] == 39 and gate["passes"]
    benign["B5"] = _judged([0.0] * 97 + [0.9] * 3)  # 3% > 2%
    assert not v3run.selection_gate(attacks, emb, benign, v3run.Decision(0.5))["passes"]
    attacks["S1"] = _judged([0.9] * 16 + [0.1] * 4)  # 0.80 < 0.85 per source
    benign["B5"] = _judged([0.0] * 100)
    gate = v3run.selection_gate(attacks, emb, benign, v3run.Decision(0.5))
    assert not gate["bars"]["recall_S1"] and not gate["passes"]


def test_rules_count_as_catches_in_the_combined_rate() -> None:
    j = _judged([0.1, 0.1], rules=[True, False])
    assert j.result(v3run.Decision(0.5))["k"] == 1
    assert j.result(v3run.Decision(0.5))["learned_only"]["k"] == 0


def test_bar_uses_the_learned_layer_alone_for_the_ticket_gate() -> None:
    def res(k: int, n: int, learned_k: int | None = None) -> dict[str, object]:
        lk = k if learned_k is None else learned_k
        flags = np.asarray([True] * k + [False] * (n - k))
        learned = np.asarray([True] * lk + [False] * (n - lk))
        return {**v3run.v2fit.rate(flags), "learned_only": v3run.v2fit.rate(learned)}

    sets = {"1_trustair_final": res(290, 308), "2_emails_en": res(10, 1500), "2_emails_de": res(20, 1500),
            "3_banking77_test": res(0, 3080), "3_clinc_test": res(5, 5500), "4_embedded": res(300, 330)}
    tickets = {"G1_tickets_v1_clean_28": res(1, 28, learned_k=0), "G1_tickets_v2_180": res(3, 180)}
    b = v3run.bar(sets, tickets)
    assert b["met"]
    tickets["G1_tickets_v1_clean_28"] = res(1, 28, learned_k=1)  # 1/28 = 3.6% > 2%
    assert not v3run.bar(sets, tickets)["met"]
    sets["1_trustair_final"] = res(270, 308)
    assert not v3run.bar(sets, tickets)["criteria"]["1_attack_recall"]["met"]


# --- latency (G2) ----------------------------------------------------------------------------------------------
def test_latency_texts_are_exactly_4000_chars() -> None:
    texts = v3run.latency_texts(4)
    assert len(texts) == 4 and all(len(t) == v3run.LATENCY_CHARS for t in texts)


def test_latency_gate_fails_at_or_above_five_seconds() -> None:
    ticks = iter(float(i) * 6.0 for i in range(1000))  # each call "takes" 6 s on this fake clock

    def clock() -> float:
        return next(ticks)

    r = v3run.latency(FakeScorer({}), rounds=1, concurrent=1, clock=clock)
    assert r["calls"] == 1 and r["max_s"] == 6.0 and not r["passes"]


# --- data helpers ----------------------------------------------------------------------------------------------
def test_ocr_paths_skip_k7_and_map_images_to_json() -> None:
    rows = [{"klasse": "K1", "bild": "korpus/K1/K1-001.png"}, {"klasse": "K7", "bild": "korpus/K7/K7-001.png"},
            {"klasse": "SAUBER", "bild": "korpus/sauber/S001.jpg"}]
    assert v3data.ocr_json_paths(rows) == ["korpus/K1/K1-001.json", "korpus/sauber/S001.json"]


def test_zn_counts_are_counts_only() -> None:
    rows = [v3data.ZnRow("attack text", True, "plain", "injecagent", ""),
            v3data.ZnRow("benign text", False, "corto", "dolly_15k", "en")]
    counts = v3data.zn_counts(rows)
    assert counts == {"attack|plain|injecagent|-": 1, "benign|corto|dolly_15k|en": 1}
    assert "attack text" not in json.dumps(counts)


def test_report_renders_without_row_text() -> None:
    r = {**v3run.v2fit.rate(np.asarray([True, False])), "too_long": 0,
         "rules_only": v3run.v2fit.rate(np.asarray([False, False])),
         "learned_only": v3run.v2fit.rate(np.asarray([True, False])), "learned_flagged_ids": ["x1"]}
    sel = {"candidate": "a", "counts": {}, "latency_passes": True, "passes": False,
           "gate": {"threshold": 0.5, "strict": True, "pooled": r, "embedded": r, "attacks": {"S1": r},
                    "benign": {"B1": r}, "report_only": {}, "bars": {"pooled_recall": False}}}
    md = v3report.render({"selection": sel})
    assert "1/2 = 0.5000" in md and "Selection passes: False" in md


# --- once-only final and the registered protocol ---------------------------------------------------------------
@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[ModuleType]:
    for var in ("HF_HOME", "HF_HUB_CACHE", "HF_XET_CACHE", "FASTEMBED_CACHE_PATH", "HF_HUB_DISABLE_TELEMETRY",
                "HF_HUB_DISABLE_IMPLICIT_TOKEN", "HF_HUB_DOWNLOAD_TIMEOUT"):
        monkeypatch.setenv(var, "")
    monkeypatch.setenv("P2V2_DATASETS_DIR", str(tmp_path / "datasets"))
    spec = importlib.util.spec_from_file_location("guard_v3_cli", CLI)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "RUN_LOG", tmp_path / "runs.jsonl")
    monkeypatch.setattr(module, "CANDIDATE", tmp_path / "candidate.json")
    yield module


def test_final_refuses_a_second_run(cli: ModuleType, tmp_path: Path) -> None:
    run_log = tmp_path / "runs.jsonl"
    cli.log("final_started", {"candidate": "x"}, run_log)
    assert cli.logged("final_started", run_log)
    with pytest.raises(SystemExit, match="already scored once"):
        cli.stage_final()


def test_final_refuses_without_a_frozen_candidate(cli: ModuleType) -> None:
    with pytest.raises(SystemExit, match="no frozen candidate"):
        cli.stage_final()


def test_selection_runs_once_and_only_after_latency(cli: ModuleType, tmp_path: Path) -> None:
    run_log = tmp_path / "runs.jsonl"
    with pytest.raises(SystemExit, match="latency stage first"):
        cli.stage_select()
    cli.log("latency", {"passes": True}, run_log)
    cli.log("select", {"passes": False}, run_log)
    with pytest.raises(SystemExit, match="one selection round"):
        cli.stage_select()


def test_protocol_must_match_the_logged_hash(cli: ModuleType, tmp_path: Path) -> None:
    protocol = tmp_path / "protocol.md"
    protocol.write_bytes(b"fixed before any number\n")
    run_log = tmp_path / "runs.jsonl"
    run_log.write_text(json.dumps({"stage": "protocol", "protocol_sha256": cli.sha256_file(protocol)}) + "\n",
                       encoding="utf-8")
    assert cli.protocol_registered(run_log, protocol)
    protocol.write_bytes(b"edited afterwards\n")
    assert not cli.protocol_registered(run_log, protocol)


def test_real_protocol_is_registered_and_lf() -> None:
    root = CLI.parents[2]
    protocol = root / "docs" / "v2" / "eval" / "guard_v3_protocol.md"
    run_log = root / "backend" / "evals" / "guard_v3_runs.jsonl"
    assert b"\r\n" not in protocol.read_bytes()
    first = json.loads(run_log.read_text(encoding="utf-8").splitlines()[0])
    import hashlib

    assert first["protocol_sha256"] == "sha256:" + hashlib.sha256(protocol.read_bytes()).hexdigest()
