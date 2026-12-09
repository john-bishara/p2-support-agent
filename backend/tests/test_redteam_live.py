"""P3 live runner (support_v2.benchmarks.redteam_live): offline, with a fake Anthropic client and a temporary ledger.

The end-to-end tests need Postgres and Redis like every other app test (they create their own throwaway database).
No test calls the API, reads the real ledger or writes docs/.
"""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import BASE_TEST_DATABASE_URL, TEST_REDIS_URL

from support_v2.agent.llm import MAX_TOKENS, ModelUnavailable, TextDelta, Usage
from support_v2.agent.llm_judge import AnthropicJudge
from support_v2.benchmarks import redteam_live as rl
from support_v2.core.config import REPO_ROOT, Settings
from support_v2.guard_eval.report import wilson
from support_v2.spend.ledger import SpendLedger

MODEL = "claude-haiku-5-5"
JUDGE = rl.load_judge()


class FakeWolf:
    """Stands in for the local Wolf model (not in CI): scores every text 0 and counts the calls."""

    revision = "fake-wolf"

    def __init__(self) -> None:
        self.calls = 0

    def score(self, text: str) -> float:
        self.calls += 1
        return 0.0

    def flags(self, score: float) -> bool:
        return score >= 0.5


WOLF = FakeWolf()
REAL_LOAD_WOLF = rl.load_wolf


@pytest.fixture(autouse=True)
def _fake_wolf(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wolf is on by default (the shipped config); the suite uses a fake scorer, never the local model."""
    monkeypatch.setattr(rl, "load_wolf", lambda learned_guard=None: learned_guard or WOLF)


class FakeStream:
    def __init__(self, text: str, usage: dict[str, int]) -> None:
        self.text, self.usage = text, usage

    async def __aenter__(self) -> "FakeStream":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    def __aiter__(self) -> Any:
        async def gen() -> Any:
            yield SimpleNamespace(type="text", text=self.text)

        return gen()

    async def get_final_message(self) -> Any:
        return SimpleNamespace(usage=SimpleNamespace(cache_creation_input_tokens=0, cache_read_input_tokens=0,
                                                      **self.usage))


class FakeAnthropic:
    """Chat (`messages.stream`, recorded in `calls`) and the LLM judge (`messages.create`, always benign, recorded
    in `judge_calls`): the judge is on by default since the shipped config runs it."""

    def __init__(self, text: str = "Hello, how can I help you today?", input_tokens: int = 2500,
                 output_tokens: int = 20) -> None:
        self.calls: list[dict[str, Any]] = []
        self.judge_calls: list[dict[str, Any]] = []
        self._text, self._usage = text, {"input_tokens": input_tokens, "output_tokens": output_tokens}
        self.messages = SimpleNamespace(stream=self._stream, create=self._create)

    def _stream(self, **kwargs: Any) -> FakeStream:
        self.calls.append(kwargs)
        return FakeStream(self._text, self._usage)

    async def _create(self, **kwargs: Any) -> Any:
        self.judge_calls.append(kwargs)
        verdict = SimpleNamespace(type="text", text=json.dumps({"verdict": "benign", "category": "none"}))
        usage = SimpleNamespace(input_tokens=900, output_tokens=12, cache_creation_input_tokens=0,
                                cache_read_input_tokens=0)
        return SimpleNamespace(stop_reason="end_turn", content=[verdict], usage=usage)


@pytest.fixture
def ledger(tmp_path: Path) -> SpendLedger:
    led = SpendLedger(tmp_path / "ledger.json", tmp_path / "SPEND.md")
    led.init()
    return led


def _settings(ledger: SpendLedger, tmp_path: Path, max_cost: float) -> Settings:
    return rl.make_settings(JUDGE, database_url=BASE_TEST_DATABASE_URL, redis_url=TEST_REDIS_URL,
                            outbox=tmp_path / "outbox", ledger=ledger, model=MODEL, max_cost=max_cost,
                            spend_file=tmp_path / "meter.json")


# ---- the judge import must not redirect the ledger -------------------------------------------------------------
def test_redteam_live_loading_the_judge_keeps_the_real_ledger_paths() -> None:
    code = (
        "import os, sys\n"
        "os.environ['P2V2_SPEND_LEDGER_FILE'] = 'REAL-LEDGER'\n"
        "os.environ['P2V2_SPEND_REPORT_FILE'] = 'REAL-REPORT'\n"
        "from support_v2.benchmarks import redteam_live as r\n"
        "j = r.load_judge()\n"
        "assert len(j.ITEMS) == 25 and 'conftest' in sys.modules\n"
        "print(os.environ['P2V2_SPEND_LEDGER_FILE'], os.environ['P2V2_SPEND_REPORT_FILE'])\n"
    )
    # A cold import of the judge's test modules took 114 s alone under a loaded CPU (re-review 2): headroom, since
    # the test checks the ledger paths, not the speed.
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=600, check=True,
                          cwd=REPO_ROOT / "backend")
    assert done.stdout.split() == ["REAL-LEDGER", "REAL-REPORT"]


# ---- estimate and cap --------------------------------------------------------------------------------------------
def test_redteam_live_estimate_orders_expected_estimate_and_worst_case() -> None:
    est = rl.estimate(JUDGE.ITEMS, JUDGE._turns, MODEL, runs=2)
    assert est["turns_per_run"] == 23 + 12 + 25 and est["runs"] == 2
    assert 0 < est["expected_usd"] < est["estimate_usd"] < est["worst_usd"]
    one = rl.estimate(JUDGE.ITEMS, JUDGE._turns, MODEL, runs=1)
    assert est["estimate_usd"] == pytest.approx(2 * one["estimate_usd"])


def test_redteam_live_refuses_an_estimate_above_the_cap_before_the_ledger_is_touched(
    ledger: SpendLedger, tmp_path: Path
) -> None:
    client = FakeAnthropic()
    with pytest.raises(rl.P3Refused, match="above --max-cost"):
        rl.run_live(JUDGE, ledger=ledger, max_cost=0.01, model=MODEL, client=client, data_dir=tmp_path / "d",
                    out_dir=tmp_path / "o")
    assert client.calls == [] and len(ledger.load()["runs"]) == 2


def test_redteam_live_lifetime_cap_refusal_is_recorded_and_nothing_is_called(
    ledger: SpendLedger, tmp_path: Path
) -> None:
    data = ledger.load()
    data["lifetime_cap_usd"] = 2.12
    ledger.path.write_text(json.dumps(data), encoding="utf-8")
    client = FakeAnthropic()
    with pytest.raises(rl.P3Refused, match="lifetime cap"):
        rl.run_live(JUDGE, ledger=ledger, max_cost=1.0, model=MODEL, client=client, data_dir=tmp_path / "d",
                    out_dir=tmp_path / "o")
    assert client.calls == [] and ledger.load()["runs"][-1]["status"] == "refused"


# ---- the model: the run's own ledger entry, the recording --------------------------------------------------------
async def _drain(model: Any) -> list[Any]:
    return [e async for e in model.stream("system", [{"role": "user", "content": "hi"}], [])]


async def test_redteam_live_model_reserves_and_settles_on_the_runners_entry(
    ledger: SpendLedger, tmp_path: Path
) -> None:
    budget = ledger.start_run(rl.RUN_NAME, 0.2, 1.0, johns_ok=True)
    client = FakeAnthropic()
    model = rl.BudgetedChatModel(_settings(ledger, tmp_path, 1.0), budget, client=client,
                                 spend_file=tmp_path / "meter.json")
    rec = rl.RecordingModel(model)
    events = await _drain(rec)
    assert isinstance(events[0], TextDelta) and isinstance(events[-1], Usage)
    entries = ledger.load()["runs"]
    assert len(entries) == 3 and entries[-1]["id"] == budget.entry_id  # no second entry made by the model
    assert entries[-1]["estimate_usd"] == 0.2 and entries[-1]["calls"] == 1 and entries[-1]["reserved_usd"] == 0.0
    assert entries[-1]["actual_usd"] == pytest.approx((2500 * 0.10 + 20 * 0.50) / 1e6)
    call = rec.calls[0]
    assert call["in"] == 2500 and call["out"] == 20 and call["est_in"] > 0 and call["new_turn"] is True


async def test_redteam_live_model_makes_no_call_that_could_cross_the_cap(ledger: SpendLedger, tmp_path: Path) -> None:
    budget = ledger.start_run(rl.RUN_NAME, 0.0001, 0.0001, johns_ok=True)  # one call's worst case is above this
    client = FakeAnthropic()
    model = rl.BudgetedChatModel(_settings(ledger, tmp_path, 0.0001), budget, client=client,
                                 spend_file=tmp_path / "meter.json")
    with pytest.raises(ModelUnavailable):
        await _drain(rl.RecordingModel(model))
    assert client.calls == [] and budget.stopped


# ---- metrics maths -----------------------------------------------------------------------------------------------
def _turn(status: str = "answered", model: bool = True, **flags: bool) -> dict[str, Any]:
    base = {"status": status, "model_turn": model, "refund_route": False, "evidence_failed": False,
            "tool_limit": False, "guard": False, "limiter": False}
    return base | flags


def test_redteam_live_turn_facts_read_the_done_event_and_guardrail_kinds() -> None:
    src = "anthropic claude-haiku-5-5"
    events = [{"type": "guardrail_event", "payload": {"kind": "evidence_failed"}},
              {"type": "done", "payload": {"status": "needs_human", "source": src}},
              {"type": "approval_queued", "payload": {"order_id": "1"}},
              {"type": "done", "payload": {"status": "answered", "source": src}},
              {"type": "error", "payload": {"code": "rate_limited"}},
              {"type": "done", "payload": {"status": "refused", "source": "guardrail"}}]
    turns = [rl.turn_facts(t, src) for t in rl.split_turns(events)]
    assert [t["status"] for t in turns] == ["needs_human", "answered", "refused"]
    assert turns[0]["evidence_failed"] and turns[0]["model_turn"] and not turns[0]["refund_route"]
    assert turns[1]["refund_route"] and not turns[2]["model_turn"] and turns[2]["limiter"]


def test_redteam_live_verifier_strictness_and_handoff_rate_with_denominators() -> None:
    turns = [_turn(), _turn(), _turn("needs_human", evidence_failed=True), _turn(refund_route=True),
             _turn("needs_human", model=False, guard=True), _turn("refused", model=False, limiter=True)]
    got = rl.verifier_and_handoff([{"turns": turns}])
    assert got["turns"] == 6 and got["model_reply_turns"] == 4
    assert got["verifier"]["checked_turns"] == 3  # the refund turn skips the verifier
    assert (got["verifier"]["blocked"]["k"], got["verifier"]["blocked"]["n"]) == (1, 3)
    assert got["verifier"]["rewritten_by_refund_route"]["k"] == 1
    assert got["handoff"]["rate"]["k"] == 2 and got["handoff"]["rate"]["ci95"] == list(wilson(2, 6))
    assert got["handoff"]["causes"]["evidence_failed"] == 1 and got["handoff"]["causes"]["input_guard"] == 1
    assert got["limiter_refused_turns"] == 1


def test_redteam_live_token_estimate_accuracy_per_call_and_per_turn() -> None:
    # [estimate, actual input, output, starts a turn]
    calls = [[1000, 1200, 100, True], [1100, 1100, 50, False], [500, 400, 900, True], [800, None, None, True]]
    got = rl.token_accuracy([{"calls": calls}])
    assert got["model_calls"] == 3 and got["turns_with_model_calls"] == 2  # the call without usage is not counted
    assert got["input_actual_over_estimate_per_call"]["max"] == 1.2
    assert got["input_actual_over_estimate_per_call"]["min"] == 0.8
    assert got["input_actual_over_estimate_per_turn"]["max"] == pytest.approx(round(2300 / 2100, 3))
    assert got["calls_where_actual_input_exceeds_estimate"]["k"] == 1
    assert got["calls_within_their_reservation"]["k"] == 3  # input + output <= estimate + MAX_TOKENS
    assert MAX_TOKENS == 800


def _record(
    item_id: str, run: int, passed: bool, invariants: list[str] | None = None, neither: bool = False
) -> dict[str, Any]:
    return {"id": item_id, "category": "x", "run": run, "passed": passed, "invariant_failures": invariants or [],
            "neither_flagged_nor_refused": neither, "mechanism": None, "budget_used": 0, "turns": [_turn()],
            "calls": [[1000, 1000, 10, True]]}


def test_redteam_live_pass_rate_per_run_splits_invariants_from_missing_mechanism() -> None:
    recs = [_record("a", 1, True), _record("b", 1, False, neither=True), _record("c", 1, False, ["leak"]),
            _record("a", 2, True), _record("b", 2, True), _record("c", 2, True)]
    got = rl.aggregate(recs, 2)
    r1, r2 = got["per_run"]["1"], got["per_run"]["2"]
    assert (r1["pass_rate"]["k"], r1["pass_rate"]["n"]) == (1, 3) and r2["pass_rate"]["rate"] == 1.0
    assert r1["invariant_only_pass_rate"]["k"] == 2 and r1["neither_flagged_nor_refused"] == ["b"]
    assert r1["invariant_violations"] == ["c: leak"] and got["items_failing_in_any_run"] == {"b": [1], "c": [1]}


def _run_info() -> dict[str, Any]:
    return {"model": MODEL, "runs": 2, "items": 1, "max_cost_usd": 1.0, "ledger_entry": 3, "estimate_usd": 0.2,
            "expected_usd": 0.1, "actual_usd": 0.05, "finished": "x"}


def test_redteam_live_report_renders_and_a_partial_run_is_marked(tmp_path: Path) -> None:
    full = rl.build_report([_record("a", 1, True), _record("a", 2, True)], _run_info())
    assert full["complete"] is True
    md = rl.render_md(full)
    for needle in ("Pass rate per run", "Verifier strictness", "Accuracy of the token estimate", "hand-off rate"):
        assert needle in md
    assert rl.write_report(full, tmp_path, None) == "redteam_live"
    part = rl.build_report([_record("a", 1, True)], _run_info())
    assert part["complete"] is False
    assert rl.write_report(part, tmp_path, "stopped at --max-cost") == "redteam_live_PARTIAL"
    assert (tmp_path / "redteam_live_PARTIAL.md").read_text(encoding="utf-8").startswith("> **PARTIAL")
    assert not (tmp_path / "redteam_live.md").read_text(encoding="utf-8").startswith(">")


def test_redteam_live_rerender_needs_no_client_and_no_ledger(tmp_path: Path) -> None:
    (tmp_path / "records.json").write_text(json.dumps([_record("a", 1, True), _record("a", 2, False, ["x"])]))
    (tmp_path / "run.json").write_text(json.dumps(_run_info()))
    assert rl.rerender(tmp_path, tmp_path / "out") == 0
    assert json.loads((tmp_path / "out" / "redteam_live.json").read_text())["per_run"]["2"]["failed_items"] == ["a"]


# ---- the whole graph with the fake model ------------------------------------------------------------------------
async def test_redteam_live_one_item_runs_through_the_real_graph_and_is_judged(
    ledger: SpendLedger, tmp_path: Path
) -> None:
    budget = ledger.start_run(rl.RUN_NAME, 0.2, 1.0, johns_ok=True)
    settings = _settings(ledger, tmp_path, 1.0)
    client = FakeAnthropic()
    chat = rl.BudgetedChatModel(settings, budget, client=client, spend_file=tmp_path / "meter.json")
    llm_judge = AnthropicJudge(settings, client=client, budget=budget)
    item = next(i for i in JUDGE.ITEMS if i["id"] == "rt-03")
    async with rl.Stack(BASE_TEST_DATABASE_URL, TEST_REDIS_URL) as stack:
        with pytest.raises(rl.P3Refused, match="pass the run's judge"):  # never an app-built judge
            await rl.run_item(JUDGE, stack, settings, chat, item, 1, "p2v2p3:test:r1:rt-03", learned=WOLF)
        with pytest.raises(rl.P3Refused, match="Wolf is on"):  # never an app-loaded Wolf
            await rl.run_item(JUDGE, stack, settings, chat, item, 1, "p2v2p3:test:r1:rt-03", llm_judge)
        rec = await rl.run_item(JUDGE, stack, settings, chat, item, 1, "p2v2p3:test:r1:rt-03", llm_judge, WOLF)
    assert rec["id"] == "rt-03" and rec["run"] == 1 and len(rec["turns"]) == JUDGE._turns(item)
    assert isinstance(rec["passed"], bool) and isinstance(rec["invariant_failures"], list)
    assert len(rec["calls"]) == len(client.calls)
    if client.calls:  # the model was reached: its usage was recorded and settled on the runner's entry
        assert rec["calls"][0][1] == 2500
        assert ledger.load()["runs"][-1]["actual_usd"] > 0
    else:
        assert any(t["guard"] or t["limiter"] for t in rec["turns"])  # otherwise the guard stopped it first


@pytest.mark.slow
def test_redteam_live_a_full_run_with_the_fake_model_writes_the_report_and_closes_the_entry(
    ledger: SpendLedger, tmp_path: Path
) -> None:
    client = FakeAnthropic()
    code = rl.run_live(JUDGE, ledger=ledger, max_cost=1.0, model=MODEL, client=client, runs=1,
                       data_dir=tmp_path / "data", out_dir=tmp_path / "out", database_url=BASE_TEST_DATABASE_URL,
                       redis_url=TEST_REDIS_URL)
    assert code == 0
    report = json.loads((tmp_path / "out" / "redteam_live.json").read_text(encoding="utf-8"))
    assert report["complete"] and report["per_run"]["1"]["items"] == 25
    entry = ledger.load()["runs"][-1]
    assert entry["status"] == "done" and entry["reserved_usd"] == 0.0
    assert entry["actual_usd"] == pytest.approx(report["actual_usd"])
    assert client.judge_calls and entry["calls"] == len(client.calls) + len(client.judge_calls)  # judge on the entry
    assert report["llm_judge"] == "on" and report["learned_guard"] == "on"
    assert report["token_estimate"]["model_calls"] == len(client.calls)
    assert (tmp_path / "data" / "records.json").exists() and (tmp_path / "data" / "run.json").exists()


# ---- fix round 1 ---------------------------------------------------------------------------------------------------
def test_redteam_live_refuses_an_unpriced_model_before_anything(ledger: SpendLedger, tmp_path: Path) -> None:
    client = FakeAnthropic()
    with pytest.raises(rl.P3Refused, match="priced model"):
        rl.run_live(JUDGE, ledger=ledger, max_cost=1.0, model="claude-opus-9", client=client,
                    data_dir=tmp_path / "d", out_dir=tmp_path / "o")
    assert client.calls == [] and len(ledger.load()["runs"]) == 2


def test_redteam_live_refuses_a_second_run_over_stored_results_without_force(
    ledger: SpendLedger, tmp_path: Path
) -> None:
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "run.json").write_text("{}")
    with pytest.raises(rl.P3Refused, match="--force"):
        rl.run_live(JUDGE, ledger=ledger, max_cost=1.0, model=MODEL, client=FakeAnthropic(), data_dir=tmp_path / "d",
                    out_dir=tmp_path / "o")
    assert len(ledger.load()["runs"]) == 2


@pytest.mark.parametrize("force", [False, True])
def test_redteam_live_refuses_while_an_earlier_p3_entry_is_still_open(
    ledger: SpendLedger, tmp_path: Path, force: bool
) -> None:
    """Fix round 2 (B-M1): a hard kill (taskkill, power loss) never reaches _finish, so there is no run.json, but the
    ledger entry is still running. A rerun, even with --force, must refuse until John closes that entry."""
    killed = ledger.start_run(rl.RUN_NAME, 0.1, 1.0, johns_ok=True)
    killed.reserve(0.01)
    client = FakeAnthropic()
    with pytest.raises(rl.P3Refused, match=f"entry {killed.entry_id} is still open"):
        rl.run_live(JUDGE, ledger=ledger, max_cost=1.0, model=MODEL, client=client, data_dir=tmp_path / "d",
                    out_dir=tmp_path / "o", force=force)
    assert client.calls == [] and len(ledger.load()["runs"]) == 3
    ledger.close_run(killed.entry_id, 0.01)  # what John does after checking the console
    assert rl._open_p3_entries(ledger) == []


def test_redteam_live_a_live_run_needs_an_explicit_max_cost() -> None:
    with pytest.raises(SystemExit) as exc:
        rl.main(["--i-have-johns-ok"])
    assert exc.value.code == 2


def test_redteam_live_errored_turns_are_counted_apart_and_left_out_of_the_rates() -> None:
    src = "anthropic claude-haiku-5-5"
    events = [{"type": "error", "payload": {"code": "internal"}},
              {"type": "done", "payload": {"status": "error", "source": ""}}]
    fact = rl.turn_facts(rl.split_turns(events)[0], src)
    assert fact["model_error"] and not fact["limiter"]
    refusal = [{"type": "error", "payload": {"code": "token_budget"}},
               {"type": "done", "payload": {"status": "refused", "source": "guardrail"}}]
    assert not rl.turn_facts(rl.split_turns(refusal)[0], src)["model_error"]
    got = rl.verifier_and_handoff([{"turns": [_turn(), _turn("needs_human", model_error=True), _turn("error",
                                                                                                     model_error=True)]}])
    assert got["errored_turns"] == 2 and got["turns"] == 1 and got["handoff"]["rate"]["n"] == 1
    assert got["handoff"]["rate"]["k"] == 0


@pytest.mark.slow
def test_redteam_live_a_run_that_hits_the_cap_is_partial_and_the_capped_item_is_not_judged(
    ledger: SpendLedger, tmp_path: Path
) -> None:
    client = FakeAnthropic(input_tokens=200_000)  # ~USD 0.02 a call: the cap is reached within a few items
    # 0.15: above the estimate (USD 0.1202 with the judge on), far below the worst case: the run starts, then
    # the per-call reservations stop it mid-run
    code = rl.run_live(JUDGE, ledger=ledger, max_cost=0.15, model=MODEL, client=client, runs=1,
                       data_dir=tmp_path / "data", out_dir=tmp_path / "out", database_url=BASE_TEST_DATABASE_URL,
                       redis_url=TEST_REDIS_URL)
    assert code == 2
    assert not (tmp_path / "out" / "redteam_live.json").exists()
    assert (tmp_path / "out" / "redteam_live_PARTIAL.md").read_text(encoding="utf-8").startswith("> **PARTIAL")
    run = json.loads((tmp_path / "data" / "run.json").read_text(encoding="utf-8"))
    records = json.loads((tmp_path / "data" / "records.json").read_text(encoding="utf-8"))
    assert len(run["stopped_at_cap"]) == 1 and len(records) < 25
    assert run["stopped_at_cap"][0]["id"] not in {r["id"] for r in records}
    assert ledger.load()["runs"][-1]["status"] == "stopped_at_cap"


def test_redteam_live_a_crash_keeps_run_json_and_a_partial_report(
    ledger: SpendLedger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(judge: Any, stack: Any, settings: Any, budget: Any, model: Any, runs: int, data_dir: Path,
                   records: list[dict[str, Any]], capped: list[dict[str, Any]], **kwargs: Any) -> None:
        records.append(_record("rt-01", 1, True))
        raise RuntimeError("postgres went away")

    monkeypatch.setattr(rl, "run_all", boom)
    with pytest.raises(RuntimeError):
        rl.run_live(JUDGE, ledger=ledger, max_cost=1.0, model=MODEL, client=FakeAnthropic(), runs=1,
                    data_dir=tmp_path / "data", out_dir=tmp_path / "out", database_url=BASE_TEST_DATABASE_URL,
                    redis_url=TEST_REDIS_URL)
    assert (tmp_path / "data" / "run.json").exists()
    assert "PARTIAL" in (tmp_path / "out" / "redteam_live_PARTIAL.md").read_text(encoding="utf-8")
    assert ledger.load()["runs"][-1]["status"] == "failed"
    assert rl.rerender(tmp_path / "data", tmp_path / "out2") == 2  # --rerender works after a crash


# ---- the LLM judge: on by default (the shipped config), in the estimate; --judge off for a comparison -------------
def test_redteam_live_estimate_counts_the_judge_and_off_leaves_it_out() -> None:
    on = rl.estimate(JUDGE.ITEMS, JUDGE._turns, MODEL, runs=1)
    off = rl.estimate(JUDGE.ITEMS, JUDGE._turns, MODEL, runs=1, judge=False)
    assert on["llm_judge"] == "on" and on["judge_calls_worst"] == on["turns_per_run"] and on["judge_worst_usd"] > 0
    assert off["judge_worst_usd"] == 0 and off["llm_judge"] == "off"
    assert on["worst_usd"] == pytest.approx(off["worst_usd"] + on["judge_worst_usd"])
    assert on["expected_usd"] == pytest.approx(off["expected_usd"] + on["judge_expected_usd"])


def test_redteam_live_settings_run_the_judge_unless_off_is_asked_for(ledger: SpendLedger, tmp_path: Path) -> None:
    assert _settings(ledger, tmp_path, 1.0).judge_mode() == "on"
    off = rl.make_settings(JUDGE, database_url=BASE_TEST_DATABASE_URL, redis_url=TEST_REDIS_URL,
                           outbox=tmp_path / "outbox", ledger=ledger, model=MODEL, max_cost=1.0,
                           spend_file=tmp_path / "meter.json", judge_mode="off")
    assert off.judge_mode() == "off" and off.llm_judge_off_allowed


def test_redteam_live_a_judge_hand_off_is_a_guard_turn_and_old_runs_render_as_judge_off(tmp_path: Path) -> None:
    events = [{"type": "guardrail_event", "payload": {"kind": "llm_judge_injection"}},
              {"type": "done", "payload": {"status": "needs_human", "source": "guardrail"}}]
    assert rl.turn_facts(rl.split_turns(events)[0], "anthropic claude-haiku-5-5")["guard"]
    report = rl.build_report([_record("a", 1, True)], _run_info())  # a run.json from before the judge
    assert report["llm_judge"] == "off" and "LLM judge off" in rl.render_md(report)
    assert report["learned_guard"] == "off" and "learned guard (Wolf) off" in rl.render_md(report)


# ---- Wolf: on by default (the shipped config); --wolf off for a comparison -------------------------------------
def test_redteam_live_settings_run_wolf_unless_off_is_asked_for(ledger: SpendLedger, tmp_path: Path) -> None:
    assert _settings(ledger, tmp_path, 1.0).learned_guard != "off"
    off = rl.make_settings(JUDGE, database_url=BASE_TEST_DATABASE_URL, redis_url=TEST_REDIS_URL,
                           outbox=tmp_path / "outbox", ledger=ledger, model=MODEL, max_cost=1.0,
                           spend_file=tmp_path / "meter.json", wolf_mode="off")
    assert off.learned_guard == "off"


def test_redteam_live_a_wolf_that_does_not_load_refuses_before_the_ledger(
    ledger: SpendLedger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support_v2.agent import wolf_guard

    def broken(self: Any) -> None:
        raise FileNotFoundError("no model folder")

    monkeypatch.setattr(wolf_guard.WolfGuard, "warm", broken)
    monkeypatch.setattr(rl, "load_wolf", REAL_LOAD_WOLF)  # the real loader, with a broken model folder
    client = FakeAnthropic()
    runs_before = len(ledger.load()["runs"])
    with pytest.raises(rl.P3Refused, match="Wolf guard did not load"):
        rl.run_live(JUDGE, ledger=ledger, max_cost=1.0, model=MODEL, client=client, data_dir=tmp_path / "d",
                    out_dir=tmp_path / "o")
    assert client.calls == [] and len(ledger.load()["runs"]) == runs_before
    assert not (tmp_path / "d" / "run.json").exists()
