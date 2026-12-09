"""Cumulative spend ledger (PLAN-EXT E1, fixes T9 review M7): offline only, every path under tmp_path."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

import pytest

from support_v2.spend import ledger as sl


def _ledger(tmp_path: Path) -> sl.SpendLedger:
    led = sl.SpendLedger(tmp_path / "spend" / "ledger.json", tmp_path / "SPEND.md")
    if not led.path.exists():
        led.init()
    return led


def test_new_ledger_is_seeded_with_the_known_history(tmp_path: Path) -> None:
    led = _ledger(tmp_path)
    data = led.load()
    assert data["lifetime_cap_usd"] == 10.0
    names = [r["run"] for r in data["runs"]]
    assert any("eval_v2" in n for n in names) and any("eval_modes" in n for n in names)
    assert led.total_usd() == pytest.approx(0.087476 + 2.020809)
    assert all(r["status"] == "history" for r in data["runs"])


def test_ledger_never_resets_between_runs(tmp_path: Path) -> None:
    first = _ledger(tmp_path).start_run("run-a", estimate_usd=0.1, max_cost_usd=0.5, johns_ok=True)
    res = first.reserve(0.2)
    first.settle(res, 0.15)
    first.finish()
    before = _ledger(tmp_path).total_usd()  # a new process reads the same file
    second = _ledger(tmp_path).start_run("run-b", estimate_usd=0.1, max_cost_usd=0.5, johns_ok=True)
    second.settle(second.reserve(0.1), 0.05)
    second.finish()
    assert _ledger(tmp_path).total_usd() == pytest.approx(before + 0.05)
    runs = {r["run"]: r for r in _ledger(tmp_path).load()["runs"]}
    assert runs["run-a"]["actual_usd"] == pytest.approx(0.15) and runs["run-a"]["status"] == "done"
    assert runs["run-b"]["actual_usd"] == pytest.approx(0.05)


def test_entry_has_the_required_fields(tmp_path: Path) -> None:
    run = _ledger(tmp_path).start_run("bench", estimate_usd=0.39, max_cost_usd=1.0, johns_ok=True)
    run.finish()
    entry = _ledger(tmp_path).load()["runs"][-1]
    for key in ("date", "run", "estimate_usd", "max_cost_usd", "actual_usd", "johns_ok", "status"):
        assert key in entry
    assert entry["estimate_usd"] == 0.39 and entry["max_cost_usd"] == 1.0 and entry["johns_ok"] is True


def test_refuses_before_the_run_when_the_estimate_is_above_max_cost(tmp_path: Path) -> None:
    with pytest.raises(sl.SpendRefused, match="above --max-cost"):
        _ledger(tmp_path).start_run("p2", estimate_usd=2.5, max_cost_usd=2.0, johns_ok=True)
    entry = _ledger(tmp_path).load()["runs"][-1]
    assert entry["status"] == "refused" and entry["actual_usd"] == 0.0


def test_refuses_when_max_cost_would_cross_the_lifetime_cap(tmp_path: Path) -> None:
    led = _ledger(tmp_path)  # history ~2.11 of the 10.00 lifetime cap
    with pytest.raises(sl.SpendRefused, match="lifetime cap"):
        led.start_run("big", estimate_usd=1.0, max_cost_usd=8.0, johns_ok=True)


def test_refuses_a_non_positive_max_cost(tmp_path: Path) -> None:
    with pytest.raises(sl.SpendRefused):
        _ledger(tmp_path).start_run("zero", estimate_usd=0.0, max_cost_usd=0.0, johns_ok=False)


def test_stops_before_a_call_whose_worst_case_could_cross_the_cap(tmp_path: Path) -> None:
    run = _ledger(tmp_path).start_run("capped", estimate_usd=0.5, max_cost_usd=1.0, johns_ok=True)
    run.settle(run.reserve(0.6), 0.6)
    held = run.reserve(0.3)  # 0.6 spent + 0.3 held = 0.9
    with pytest.raises(sl.CapReached):
        run.reserve(0.2)  # 0.6 + 0.3 + 0.2 = 1.1 > 1.0: no call
    run.settle(held, 0.1)
    run.reserve(0.2)  # 0.7 + 0.2 = 0.9: fits again
    assert _ledger(tmp_path).load()["runs"][-1]["stopped_at_cap"] is True  # recorded even before finish()
    run.finish()
    entry = _ledger(tmp_path).load()["runs"][-1]
    assert entry["status"] == "stopped_at_cap"


def test_pending_reservations_count_as_spent_until_settled(tmp_path: Path) -> None:
    led = _ledger(tmp_path)
    base = led.total_usd()
    run = led.start_run("crash", estimate_usd=0.1, max_cost_usd=1.0, johns_ok=False)
    run.reserve(0.4)  # the process dies here: the worst case stays on the books
    assert _ledger(tmp_path).total_usd() == pytest.approx(base + 0.4)


def test_unreadable_ledger_fails_closed(tmp_path: Path) -> None:
    led = _ledger(tmp_path)
    led.path.parent.mkdir(parents=True, exist_ok=True)
    led.path.write_text("{not json", encoding="utf-8")
    with pytest.raises(sl.SpendRefused, match="unreadable"):
        led.start_run("x", estimate_usd=0.0, max_cost_usd=0.5, johns_ok=False)


def test_resume_keeps_one_cumulative_entry(tmp_path: Path) -> None:
    a = _ledger(tmp_path).start_run("live-chat", estimate_usd=0.0, max_cost_usd=1.0, johns_ok=False, resume=True)
    a.settle(a.reserve(0.5), 0.5)
    b = _ledger(tmp_path).start_run("live-chat", estimate_usd=0.0, max_cost_usd=1.0, johns_ok=False, resume=True)
    with pytest.raises(sl.CapReached):
        b.reserve(0.6)  # 0.5 already spent by the earlier process
    chats = [r for r in _ledger(tmp_path).load()["runs"] if r["run"] == "live-chat"]
    assert len(chats) == 1


def test_spend_md_is_regenerated_from_the_ledger(tmp_path: Path) -> None:
    run = _ledger(tmp_path).start_run("bench --live", estimate_usd=0.39, max_cost_usd=1.0, johns_ok=True)
    run.settle(run.reserve(0.01), 0.004)
    run.finish()
    md = (tmp_path / "SPEND.md").read_text(encoding="utf-8")
    assert "Generated from data/spend/ledger.json" in md
    assert "bench --live" in md and "eval_v2" in md
    assert "Lifetime cap" in md and "10.00" in md


def test_worst_case_prices_every_utf8_byte_as_a_token_plus_max_output() -> None:
    # A BPE token is at least one byte, so the UTF-8 length bounds the input tokens (chars/3 does not: M1)
    text = "ü" * 1500  # 3,000 bytes
    assert sl.worst_case_usd(text, 2000, "claude-haiku-5-5") == pytest.approx((3000 * 0.10 + 2000 * 0.50) / 1e6)


def test_max_cost_argument_is_a_positive_float() -> None:
    parser = argparse.ArgumentParser()
    sl.add_max_cost_argument(parser, required=True)
    assert parser.parse_args(["--max-cost", "4"]).max_cost == 4.0
    with pytest.raises(SystemExit):
        parser.parse_args([])
    with pytest.raises(SystemExit):
        parser.parse_args(["--max-cost", "-1"])


def test_default_ledger_follows_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("P2V2_SPEND_LEDGER_FILE", str(tmp_path / "l.json"))
    monkeypatch.setenv("P2V2_SPEND_REPORT_FILE", str(tmp_path / "S.md"))
    led = sl.default_ledger()
    assert led.path == tmp_path / "l.json" and led.report_path == tmp_path / "S.md"


def test_ledger_file_is_plain_json(tmp_path: Path) -> None:
    _ledger(tmp_path).start_run("j", estimate_usd=0.0, max_cost_usd=0.1, johns_ok=False).finish()
    assert json.loads((tmp_path / "spend" / "ledger.json").read_text(encoding="utf-8"))["version"] == 1


# ---- fix round 1: I1 (cross-process), I3 (no silent re-seed), M2-M4 ----


def test_a_missing_ledger_refuses_instead_of_reseeding(tmp_path: Path) -> None:
    led = sl.SpendLedger(tmp_path / "nope" / "ledger.json", tmp_path / "SPEND.md")
    with pytest.raises(sl.SpendRefused, match="--init"):
        led.start_run("x", estimate_usd=0.0, max_cost_usd=0.5, johns_ok=True)
    assert not led.path.exists()


def test_init_seeds_once_and_never_overwrites(tmp_path: Path) -> None:
    led = sl.SpendLedger(tmp_path / "ledger.json", tmp_path / "SPEND.md")
    led.init()
    assert led.total_usd() == pytest.approx(0.087476 + 2.020809)
    with pytest.raises(sl.SpendRefused, match="exists"):
        led.init()


def test_a_held_lock_fails_closed(tmp_path: Path) -> None:
    led = _ledger(tmp_path)
    led.lock_timeout_s = 0.3
    lock = led.path.with_name(led.path.name + ".lock")
    lock.write_text("other process", encoding="utf-8")
    with pytest.raises(sl.SpendRefused, match="lock") as info:
        led.start_run("x", estimate_usd=0.0, max_cost_usd=0.5, johns_ok=True)
    message = str(info.value)
    assert str(lock) in message and "stale" in message and "no paid run is active" in message
    assert lock.exists()  # never deleted automatically


def test_any_os_error_while_saving_is_a_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    led = _ledger(tmp_path)

    def denied(*a: object) -> None:
        raise PermissionError("file in use")

    monkeypatch.setattr(sl.os, "replace", denied)
    with pytest.raises(sl.SpendRefused, match="PermissionError"):
        led.start_run("x", estimate_usd=0.0, max_cost_usd=0.5, johns_ok=True)
    assert not list(led.path.parent.glob("*.tmp"))  # the unique temp file is cleaned up


_WORKER = """
import sys
from pathlib import Path
from support_v2.spend.ledger import SpendLedger
led = SpendLedger(Path(sys.argv[1]), None)
run = led.start_run("p" + sys.argv[2], estimate_usd=0.0, max_cost_usd=1.0, johns_ok=True)
for _ in range(15):
    run.settle(run.reserve(0.001), 0.001)
run.finish()
"""


def test_concurrent_processes_lose_no_update(tmp_path: Path) -> None:
    led = _ledger(tmp_path)
    before = led.total_usd()
    procs = [subprocess.Popen([sys.executable, "-c", _WORKER, str(led.path), str(i)]) for i in range(4)]
    assert [p.wait(timeout=120) for p in procs] == [0, 0, 0, 0]
    data = led.load()
    assert led.total_usd() == pytest.approx(before + 4 * 15 * 0.001)
    assert sorted(r["calls"] for r in data["runs"] if r["run"].startswith("p")) == [15, 15, 15, 15]


def test_close_settles_a_stale_running_entry(tmp_path: Path) -> None:
    run = _ledger(tmp_path).start_run("crashed", estimate_usd=0.1, max_cost_usd=1.0, johns_ok=True)
    run.reserve(0.4)  # the process died here
    _ledger(tmp_path).close_run(run.entry_id, actual_usd=0.02)
    entry = _ledger(tmp_path).load()["runs"][-1]
    assert entry["status"] == "closed" and entry["reserved_usd"] == 0 and entry["actual_usd"] == pytest.approx(0.02)


def test_spend_md_shows_held_money_and_the_lower_bound_history(tmp_path: Path) -> None:
    run = _ledger(tmp_path).start_run("held", estimate_usd=0.1, max_cost_usd=1.0, johns_ok=True)
    run.reserve(0.25)
    _ledger(tmp_path).write_report()
    md = (tmp_path / "SPEND.md").read_text(encoding="utf-8")
    assert "| Held |" in md and "0.2500" in md
    assert "at least" in md and "v1's own cap" in md


def test_a_repeated_refusal_does_not_grow_the_ledger(tmp_path: Path) -> None:
    led = _ledger(tmp_path)
    for _ in range(3):
        with pytest.raises(sl.SpendRefused):
            led.start_run("live-chat", estimate_usd=0.0, max_cost_usd=9.0, johns_ok=False, resume=True)
    assert sum(r["status"] == "refused" for r in led.load()["runs"]) == 1
