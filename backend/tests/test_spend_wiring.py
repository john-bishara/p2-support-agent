"""Every paid entry point goes through the spend ledger (PLAN-EXT E1). Offline: fake clients, tmp ledgers, no key."""

import importlib.util
import os
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from support_agent.llm import Answer

from support_v2.agent.llm import AnthropicChatModel, ModelUnavailable
from support_v2.benchmarks import live
from support_v2.core.config import REPO_ROOT, Settings
from support_v2.spend.ledger import SpendLedger, SpendRefused, worst_case_usd

SECRET = "x" * 40  # pragma: allowlist secret
RUN_BENCHMARKS = REPO_ROOT / "backend" / "evals" / "run_benchmarks.py"


def _ledger(tmp_path: Path) -> SpendLedger:
    led = SpendLedger(tmp_path / "ledger.json", tmp_path / "SPEND.md")
    if not led.path.exists():
        led.init()
    return led


def test_tests_never_touch_the_real_ledger() -> None:
    for var in ("P2V2_SPEND_LEDGER_FILE", "P2V2_SPEND_REPORT_FILE"):
        assert not Path(os.environ[var]).resolve().is_relative_to(REPO_ROOT)


# ---- benchmarks --live: v1's AnthropicLLM behind the run budget ----


class FakeInner:
    mode = "live"

    def __init__(self, usage: dict[str, int] | None) -> None:
        self.calls: list[tuple[str, str]] = []
        self._usage = usage

    def classify(self, message_id: str, prompt: str) -> Answer:
        self.calls.append(("classify", message_id))
        if self._usage is None:
            return Answer("", "none: live call failed (APITimeoutError)")
        return Answer('{"intent": "other"}', "live (Anthropic API, claude-haiku-5-5)", self._usage)

    def ask(self, kind: str, message_id: str, prompt: str) -> Answer:
        self.calls.append((kind, message_id))
        return Answer("{}", "live", {"input_tokens": 10, "output_tokens": 5})


def test_budgeted_llm_settles_the_measured_cost(tmp_path: Path) -> None:
    run = _ledger(tmp_path).start_run("bench", estimate_usd=0.01, max_cost_usd=0.5, johns_ok=True)
    inner = FakeInner({"input_tokens": 1000, "output_tokens": 100})
    llm = live.BudgetedLLM(inner, run, "claude-haiku-5-5", max_tokens=2000)
    assert llm.classify("t-1", "prompt text") == '{"intent": "other"}'
    entry = _ledger(tmp_path).load()["runs"][-1]
    assert entry["actual_usd"] == pytest.approx((1000 * 0.10 + 100 * 0.50) / 1e6)
    assert entry["reserved_usd"] == 0 and entry["calls"] == 1


def test_budgeted_llm_makes_no_call_that_could_cross_max_cost(tmp_path: Path) -> None:
    worst = worst_case_usd("p" * 300, 2000, "claude-haiku-5-5")
    run = _ledger(tmp_path).start_run("bench", estimate_usd=0.0001, max_cost_usd=worst * 1.5, johns_ok=True)
    inner = FakeInner({"input_tokens": 100, "output_tokens": 10})
    llm = live.BudgetedLLM(inner, run, "claude-haiku-5-5", max_tokens=2000)
    llm.classify("t-1", "p" * 300)  # fits: 0 + worst <= 1.5 worst
    llm.classify("t-2", "p" * 300)  # fits: tiny actual + worst
    third = llm.ask("claim_check", "t-3", "p" * 300 * 50)  # worst case of a long prompt would cross: no call
    assert str(third) == "" and third.source.startswith("none: run --max-cost")
    assert [c[1] for c in inner.calls] == ["t-1", "t-2"]


def test_budgeted_llm_charges_the_worst_case_when_a_call_reports_no_usage(tmp_path: Path) -> None:
    run = _ledger(tmp_path).start_run("bench", estimate_usd=0.0, max_cost_usd=0.5, johns_ok=True)
    live.BudgetedLLM(FakeInner(None), run, "claude-haiku-5-5", max_tokens=2000).classify("t-1", "abc")
    entry = _ledger(tmp_path).load()["runs"][-1]
    assert entry["actual_usd"] == pytest.approx(worst_case_usd("abc", 2000, "claude-haiku-5-5"))


def test_live_max_cost_above_two_dollars_needs_johns_ok() -> None:
    with pytest.raises(SystemExit, match="i-have-johns-ok"):
        live.check_max_cost(estimate=0.4, max_cost=2.5, johns_ok=False)
    live.check_max_cost(estimate=0.4, max_cost=2.5, johns_ok=True)


def test_live_refuses_an_estimate_above_max_cost_and_records_it(tmp_path: Path) -> None:
    with pytest.raises(SpendRefused, match="above --max-cost"):
        live.start_budget(_ledger(tmp_path), ("heldout",), estimate=0.5, max_cost=0.4, johns_ok=True)
    assert _ledger(tmp_path).load()["runs"][-1]["status"] == "refused"


def _run_benchmarks() -> ModuleType:
    spec = importlib.util.spec_from_file_location("run_benchmarks_cli", RUN_BENCHMARKS)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cli_live_requires_max_cost(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _run_benchmarks().main(["--live", "--sets", "heldout"])
    assert "--max-cost" in capsys.readouterr().err


def test_cli_live_without_key_prints_the_estimate_and_calls_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from support_v2.benchmarks import suite

    def no_run(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a live run must not start without a key")

    monkeypatch.setattr(suite, "full_report", no_run)  # belt and braces: no path below can reach a paid call
    before = SpendLedger(Path(os.environ["P2V2_SPEND_LEDGER_FILE"])).load()["runs"]
    with pytest.raises(SystemExit, match="ANTHROPIC_API_KEY"):
        _run_benchmarks().main(["--live", "--sets", "heldout", "--max-cost", "1", "--i-have-johns-ok"])
    assert "Estimated live cost for heldout" in capsys.readouterr().out
    assert SpendLedger(Path(os.environ["P2V2_SPEND_LEDGER_FILE"])).load()["runs"] == before


# ---- live chat: the ledger's cumulative "live-chat" entry plus the per-call reservation ----


class _Stream:
    async def __aenter__(self) -> "_Stream":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    def __aiter__(self) -> Any:
        return self._it()

    async def _it(self) -> Any:
        yield SimpleNamespace(type="text", text="Hi")

    async def get_final_message(self) -> Any:
        return SimpleNamespace(usage=SimpleNamespace(input_tokens=100, output_tokens=20))


class _Client:
    def __init__(self) -> None:
        self.calls = 0
        self.messages = SimpleNamespace(stream=self._stream)

    def _stream(self, **kwargs: Any) -> _Stream:
        self.calls += 1
        return _Stream()


async def test_chat_model_records_each_call_in_one_cumulative_entry(tmp_path: Path) -> None:
    settings = Settings(jwt_secret=SECRET)
    for _ in range(2):  # two "processes", one ledger entry
        model = AnthropicChatModel(settings, client=_Client(), spend_file=tmp_path / "m.json", ledger=_ledger(tmp_path))
        _ = [e async for e in model.stream("S", [{"role": "user", "content": "hi"}], [])]
    chats = [r for r in _ledger(tmp_path).load()["runs"] if r["run"] == "live-chat"]
    assert len(chats) == 1 and chats[0]["calls"] == 2
    assert chats[0]["actual_usd"] == pytest.approx(2 * (100 * 0.10 + 20 * 0.50) / 1e6)
    assert chats[0]["max_cost_usd"] == settings.spend_cap_usd and chats[0]["reserved_usd"] == 0


async def test_chat_model_makes_no_call_when_the_worst_case_could_cross_the_cap(tmp_path: Path) -> None:
    settings = Settings(jwt_secret=SECRET, spend_cap_usd=0.0001)  # below one call's worst case
    client = _Client()
    model = AnthropicChatModel(settings, client=client, spend_file=tmp_path / "m.json", ledger=_ledger(tmp_path))
    with pytest.raises(ModelUnavailable, match="max-cost"):
        _ = [e async for e in model.stream("S", [{"role": "user", "content": "hi"}], [])]
    assert client.calls == 0


# ---- fix round 1 ----


def _no_full_report(monkeypatch: pytest.MonkeyPatch) -> None:
    from support_v2.benchmarks import suite

    def no_run(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("must not start a live run")

    monkeypatch.setattr(suite, "full_report", no_run)


def test_every_live_run_needs_johns_ok_even_below_two_dollars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")  # pragma: allowlist secret
    _no_full_report(monkeypatch)
    before = SpendLedger(Path(os.environ["P2V2_SPEND_LEDGER_FILE"])).load()["runs"]
    with pytest.raises(SystemExit, match="i-have-johns-ok"):
        _run_benchmarks().main(["--live", "--sets", "heldout", "--max-cost", "1"])
    assert SpendLedger(Path(os.environ["P2V2_SPEND_LEDGER_FILE"])).load()["runs"] == before


def test_a_run_stopped_at_max_cost_is_written_as_partial(tmp_path: Path) -> None:
    run = _ledger(tmp_path).start_run("bench", estimate_usd=0.0, max_cost_usd=0.001, johns_ok=True)
    with pytest.raises(Exception):
        run.reserve(1.0)
    report = {"what": "x", "mode": "live", "model": "m", "synthetic_data": "yes", "sets": {}}
    stem = live.write_live_report(report, run, tmp_path, writer=lambda rep, out, st: (out / f"{st}.md").write_text(
        "# body\n", encoding="utf-8"))
    assert stem == "benchmarks_live_PARTIAL"
    md = (tmp_path / "benchmarks_live_PARTIAL.md").read_text(encoding="utf-8")
    assert md.startswith("> **PARTIAL") and "--max-cost" in md
    assert report["stopped_at_cap"]["ledger_entry"] == run.entry_id
    assert not (tmp_path / "benchmarks_live.md").exists()


def test_a_complete_live_run_keeps_the_normal_name(tmp_path: Path) -> None:
    run = _ledger(tmp_path).start_run("bench", estimate_usd=0.0, max_cost_usd=0.5, johns_ok=True)
    stem = live.write_live_report({}, run, tmp_path, writer=lambda rep, out, st: None)
    assert stem == "benchmarks_live"


def test_budgeted_llm_settles_the_worst_case_when_the_call_raises(tmp_path: Path) -> None:
    class Boom(FakeInner):
        def classify(self, message_id: str, prompt: str) -> Answer:
            raise RuntimeError("network")

    run = _ledger(tmp_path).start_run("bench", estimate_usd=0.0, max_cost_usd=0.5, johns_ok=True)
    with pytest.raises(RuntimeError):
        live.BudgetedLLM(Boom(None), run, "claude-haiku-5-5", max_tokens=2000).classify("t", "abc")
    entry = _ledger(tmp_path).load()["runs"][-1]
    assert entry["reserved_usd"] == 0 and entry["actual_usd"] == pytest.approx(
        worst_case_usd("abc", 2000, "claude-haiku-5-5"))


def test_live_benchmark_pipelines_get_a_refusing_agent_model(monkeypatch: pytest.MonkeyPatch) -> None:
    from support_v2.benchmarks import run as bench_run

    seen: dict[str, Any] = {}

    def fake_pipeline(*args: Any, **kwargs: Any) -> None:
        seen.update(kwargs)
        raise RuntimeError("stop here")

    monkeypatch.setattr(bench_run, "Pipeline", fake_pipeline)
    from support_agent.config import FIXTURE_REFERENCE_DATE, load_settings

    s = load_settings().with_overrides(reference_date=FIXTURE_REFERENCE_DATE)
    with pytest.raises(RuntimeError, match="stop here"):
        bench_run.run_tickets(s, "heldout", "live/pipeline/heldout", graph=True, llm_factory=lambda st, rec: object())
    assert type(seen["agent_model"]).__name__ == "UnavailableAgentModel"


class _BrokenStream(_Stream):
    async def _it(self) -> Any:
        yield SimpleNamespace(type="text", text="Hi")
        raise RuntimeError("connection dropped")


async def test_chat_model_error_path_settles_the_ledger(tmp_path: Path) -> None:
    client = _Client()
    client.messages = SimpleNamespace(stream=lambda **kw: _BrokenStream())
    model = AnthropicChatModel(Settings(jwt_secret=SECRET), client=client, spend_file=tmp_path / "m.json",
                               ledger=_ledger(tmp_path))
    with pytest.raises(RuntimeError):
        _ = [e async for e in model.stream("S", [{"role": "user", "content": "hi"}], [])]
    chat = next(r for r in _ledger(tmp_path).load()["runs"] if r["run"] == "live-chat")
    assert chat["reserved_usd"] == 0 and chat["actual_usd"] > 0 and chat["calls"] == 1


async def test_chat_model_can_run_as_its_own_paid_run(tmp_path: Path) -> None:
    model = AnthropicChatModel(Settings(jwt_secret=SECRET), client=_Client(), spend_file=tmp_path / "m.json",
                               ledger=_ledger(tmp_path), run_name="P3 red-team", max_cost_usd=0.5, johns_ok=True)
    _ = [e async for e in model.stream("S", [{"role": "user", "content": "hi"}], [])]
    entry = _ledger(tmp_path).load()["runs"][-1]
    assert (entry["run"], entry["max_cost_usd"], entry["johns_ok"]) == ("P3 red-team", 0.5, True)


async def test_a_refused_chat_model_does_not_retry_the_ledger(tmp_path: Path) -> None:
    led = _ledger(tmp_path)
    model = AnthropicChatModel(Settings(jwt_secret=SECRET, spend_cap_usd=50.0), client=_Client(),
                               spend_file=tmp_path / "m.json", ledger=led)  # 50 > the lifetime cap: refused
    for _ in range(3):
        with pytest.raises(ModelUnavailable, match="lifetime"):
            _ = [e async for e in model.stream("S", [{"role": "user", "content": "hi"}], [])]
    assert sum(r["status"] == "refused" for r in led.load()["runs"]) == 1


# ---- limitations sweep: live housekeeping (T9 review M7b, M7c) ----


def test_each_live_run_records_its_answers_in_a_directory_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later offline replay of one live run must never mix in answers from an earlier run (M7b)."""
    made: list[Path] = []

    class _Recorder:
        def __init__(self, settings: Any, record_dir: Path, max_tokens: int) -> None:
            made.append(record_dir)

    monkeypatch.setattr(live, "AnthropicLLM", _Recorder)
    first = _ledger(tmp_path).start_run("bench", estimate_usd=0.0, max_cost_usd=0.5, johns_ok=True)
    second = _ledger(tmp_path).start_run("bench", estimate_usd=0.0, max_cost_usd=0.5, johns_ok=True)
    for budget in (first, second):
        live.llm_factory(budget)(SimpleNamespace(live_model="m"), "live/pipeline/heldout")
    assert made[0] != made[1]
    assert made[0] == live.LIVE_DIR / f"entry-{first.entry_id}" / "live/pipeline/heldout"


def test_a_live_run_of_some_sets_never_overwrites_the_full_live_report(tmp_path: Path) -> None:
    """`--live --sets heldout` writes benchmarks_live_partial.*, like the offline benchmarks_partial (M7c)."""
    run = _ledger(tmp_path).start_run("bench", estimate_usd=0.0, max_cost_usd=0.5, johns_ok=True)
    assert live.write_live_report({}, run, tmp_path, lambda r, o, s: None, all_sets=False) == "benchmarks_live_partial"
    assert live.write_live_report({}, run, tmp_path, lambda r, o, s: None, all_sets=True) == "benchmarks_live"


async def test_a_transient_ledger_error_does_not_disable_live_chat(tmp_path: Path) -> None:
    """Only a cap refusal is remembered. A lock or I/O error on the first message must not turn live chat off until
    a restart (e1e2 review R6): the next message tries the ledger again."""
    led = _ledger(tmp_path)
    real_start = led.start_run
    failures = iter([SpendRefused("spend ledger could not be updated (OSError)")])

    def flaky_start(*args: Any, **kwargs: Any) -> Any:
        for exc in failures:
            raise exc
        return real_start(*args, **kwargs)

    led.start_run = flaky_start  # type: ignore[method-assign]
    settings = Settings(jwt_secret=SECRET)
    model = AnthropicChatModel(settings, client=_Client(), spend_file=tmp_path / "m.json", ledger=led)
    with pytest.raises(ModelUnavailable, match="could not be updated"):
        _ = [e async for e in model.stream("S", [{"role": "user", "content": "hi"}], [])]
    events = [e async for e in model.stream("S", [{"role": "user", "content": "hi"}], [])]
    assert events  # the second message was answered
