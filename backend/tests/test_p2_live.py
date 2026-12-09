"""P2 live runner (support_v2.intent_eval.p2_live): offline, with a fake Batches client and a temporary ledger.

Nothing here calls the API, reads the real ledger, writes docs/ or needs G: (one `datasets` test reads G: only if
selected with -m datasets).
"""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import pytest
from support_agent.pipeline import CLASSIFY_SYSTEM  # type: ignore[import-untyped, unused-ignore]

from support_v2.core.config import REPO_ROOT
from support_v2.datasets import paths
from support_v2.guard_eval.report import wilson
from support_v2.intent_eval import p2_live
from support_v2.intent_eval.p2_live import Item
from support_v2.spend.ledger import CapReached, RunBudget, SpendLedger

MODEL = "claude-haiku-5-5"
FIXTURES = REPO_ROOT / "fixtures"
USAGE = {"input_tokens": 1000, "output_tokens": 100}


def _answer(intent: str, stop: str = "end_turn", usage: dict[str, int] | None = None) -> Any:
    text = json.dumps({"intent": intent}) if intent != "garbage" else "I think it is an order question"
    usage = usage or USAGE
    return SimpleNamespace(
        type="succeeded", message=SimpleNamespace(content=[SimpleNamespace(type="text", text=text)],
                                                  usage=SimpleNamespace(**usage), stop_reason=stop))


def _row(custom_id: str, result: Any) -> Any:
    return SimpleNamespace(custom_id=custom_id, result=result)


class FakeClient:
    """messages.batches.{create, retrieve, results}; records every call."""

    def __init__(self, answers: dict[str, Any], statuses: tuple[str, ...] = ("in_progress", "ended"),
                 create_error: Exception | None = None) -> None:
        self.answers, self.statuses, self.create_error = answers, list(statuses), create_error
        self.created: list[list[dict[str, Any]]] = []
        self.create_options: list[dict[str, Any]] = []
        self.retrieved = 0
        self.messages = SimpleNamespace(batches=SimpleNamespace(
            create=self._create, retrieve=self._retrieve, results=self._results))

    def with_options(self, **options: Any) -> "FakeClient":
        self._next_options = options
        return self

    def _create(self, requests: list[dict[str, Any]]) -> Any:
        self.create_options.append(getattr(self, "_next_options", {}))
        if self.create_error:
            raise self.create_error
        self.created.append(requests)
        return SimpleNamespace(id="msgbatch_test")

    def _retrieve(self, batch_id: str) -> Any:
        self.retrieved += 1
        status = self.statuses[min(self.retrieved - 1, len(self.statuses) - 1)]
        return SimpleNamespace(id=batch_id, processing_status=status)

    def _results(self, batch_id: str) -> list[Any]:
        return [_row(cid, res) for cid, res in self.answers.items()]


def _items() -> list[Item]:
    return [Item("bitext-00000", "bitext", "order_status", "SECRET-ROW-TEXT where is my parcel"),
            Item("bitext-00001", "bitext", "return_refund", "SECRET-ROW-TEXT i want my money back"),
            Item("bitext-00002", "bitext", "complaint", "SECRET-ROW-TEXT this is unacceptable"),
            Item("clinc-00000", "clinc_oos", "other", "SECRET-ROW-TEXT what is the weather"),
            Item("bank-00000", "banking77", "other", "SECRET-ROW-TEXT activate my card")]


GOOD = {"bitext-00000": _answer("order_status"), "bitext-00001": _answer("return_refund"),
        "bitext-00002": _answer("order_status"),  # wrong
        "clinc-00000": _answer("other"), "bank-00000": _answer("order_status")}  # shop intent: not rejected


@pytest.fixture
def ledger(tmp_path: Path) -> SpendLedger:
    led = SpendLedger(tmp_path / "ledger.json", tmp_path / "SPEND.md")
    led.init()
    return led


def _run(ledger: SpendLedger, tmp_path: Path, client: FakeClient, items: list[Item] | None = None,
         max_cost: float = 1.25, resume: bool = False, timeout_s: float = 600.0) -> int:
    return p2_live.run_live(
        items or _items(), client=client, ledger=ledger, max_cost=max_cost, model=MODEL, data_dir=tmp_path / "data",
        out_dir=tmp_path / "out", resume=resume, fixtures_dir=FIXTURES, poll_timeout_s=timeout_s, sleep=lambda s: None)


def _entry(ledger: SpendLedger) -> dict[str, Any]:
    return ledger.load()["runs"][-1]  # type: ignore[no-any-return]


# ---- the mapping must be fixed ----------------------------------------------------------------------------------
def test_p2_refuses_an_unfixed_mapping() -> None:
    with pytest.raises(p2_live.P2Refused, match="not 'fixed'"):
        p2_live.require_fixed({"status": "proposed, awaiting John's review"})
    with pytest.raises(p2_live.P2Refused):
        p2_live.require_fixed({})


def test_p2_accepts_the_committed_mapping_now_that_john_confirmed_it() -> None:
    p2_live.require_fixed(p2_live.load_mapping())


# ---- request rendering: v1's prompt, unchanged ------------------------------------------------------------------
def test_p2_requests_use_the_unchanged_v1_prompt_and_the_planned_parameters() -> None:
    reqs = p2_live.render_requests(_items(), MODEL, FIXTURES)
    assert [r["custom_id"] for r in reqs] == [i.custom_id for i in _items()]
    p = reqs[0]["params"]
    assert p["system"] == CLASSIFY_SYSTEM and p["model"] == MODEL and p["max_tokens"] == 512
    assert p["messages"][0]["role"] == "user" and "where is my parcel" in p["messages"][0]["content"]
    assert set(p) == {"model", "max_tokens", "system", "messages"}  # no temperature etc.: v1 sends none


# ---- estimate, reservation, fail closed ------------------------------------------------------------------------
def test_p2_estimate_orders_mean_p95_and_the_whole_batch_worst_case() -> None:
    reqs = p2_live.render_requests(_items(), MODEL, FIXTURES)
    est = p2_live.estimate(reqs, _items(), MODEL, FIXTURES)
    assert 0 < est["batch_usd"] < est["batch_usd_high"] < est["reserve_usd"]
    assert est["n"] == 5 and est["batch_max_tokens"] == 512


def test_p2_check_estimate_fails_closed_above_the_cap() -> None:
    est = {"batch_usd_high": 0.35, "reserve_usd": 1.0}
    p2_live.check_estimate(est, 1.25)
    with pytest.raises(p2_live.P2Refused, match="estimate"):
        p2_live.check_estimate(est, 0.30)
    with pytest.raises(p2_live.P2Refused, match="worst case"):
        p2_live.check_estimate(est, 0.90)  # the batch cannot be stopped half way, so its worst case must fit


def test_p2_cap_below_the_estimate_creates_no_batch_and_no_ledger_entry(ledger: SpendLedger, tmp_path: Path) -> None:
    client = FakeClient(GOOD)
    with pytest.raises(p2_live.P2Refused):
        _run(ledger, tmp_path, client, max_cost=0.000001)
    assert client.created == [] and len(ledger.load()["runs"]) == 2  # only the seeded history


def test_p2_lifetime_cap_refuses_before_any_batch(ledger: SpendLedger, tmp_path: Path) -> None:
    data = ledger.load()
    data["lifetime_cap_usd"] = 2.12  # history is 2.108: leaves less than the 1.25 --max-cost
    ledger.path.write_text(json.dumps(data), encoding="utf-8")
    client = FakeClient(GOOD)
    with pytest.raises(p2_live.P2Refused, match="lifetime cap"):
        _run(ledger, tmp_path, client)
    assert client.created == [] and _entry(ledger)["status"] == "refused"
    assert not (tmp_path / "data" / "batch.json").exists()


def test_p2_a_complete_batch_is_reserved_submitted_settled_and_reported(ledger: SpendLedger, tmp_path: Path) -> None:
    client = FakeClient(GOOD)
    assert _run(ledger, tmp_path, client) == 0
    assert len(client.created) == 1 and len(client.created[0]) == 5
    entry = _entry(ledger)
    expected = 5 * (1000 * 0.10 + 100 * 0.50) / 1e6 * 0.5  # Batch price: half of list
    assert entry["actual_usd"] == pytest.approx(expected) and entry["reserved_usd"] == 0.0
    assert entry["status"] == "done" and 0 < entry["estimate_usd"] <= entry["max_cost_usd"] == 1.25
    assert (tmp_path / "SPEND.md").exists()
    report = json.loads((tmp_path / "out" / "p2_router.json").read_text(encoding="utf-8"))
    assert report["actual_usd"] == pytest.approx(expected) and report["ledger_entry"] == entry["id"]
    assert (tmp_path / "data" / "results.jsonl").exists() and (tmp_path / "data" / "batch.json").exists()


def test_p2_create_rejected_by_the_api_releases_the_hold(ledger: SpendLedger, tmp_path: Path) -> None:
    resp = httpx.Response(400, request=httpx.Request("POST", "https://api.anthropic.test/v1/messages/batches"))
    err = anthropic.BadRequestError("bad", response=resp, body=None)
    client = FakeClient(GOOD, create_error=err)
    with pytest.raises(p2_live.P2Refused, match="nothing was billed"):
        _run(ledger, tmp_path, client)
    entry = _entry(ledger)
    assert entry["reserved_usd"] == 0.0 and entry["actual_usd"] == 0.0 and entry["status"] == "failed"


def test_p2_create_with_an_unknown_outcome_keeps_the_worst_case_held(ledger: SpendLedger, tmp_path: Path) -> None:
    client = FakeClient(GOOD, create_error=TimeoutError("lost"))
    with pytest.raises(p2_live.P2Refused, match="MAY exist"):
        _run(ledger, tmp_path, client)
    assert _entry(ledger)["reserved_usd"] > 0  # John closes it by hand after checking the console
    manifest = json.loads((tmp_path / "data" / "batch.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "submitting" and manifest["batch_id"] is None
    again = FakeClient(GOOD)
    with pytest.raises(p2_live.P2Refused, match="MAY exist"):  # the natural rerun must NOT submit a second batch
        _run(ledger, tmp_path, again)
    with pytest.raises(p2_live.P2Refused, match="MAY exist"):
        _run(ledger, tmp_path, again, resume=True)
    assert again.created == [] and len(ledger.load()["runs"]) == 3


def test_p2_a_batch_that_was_created_despite_an_unknown_outcome_is_collected_by_resume(
    ledger: SpendLedger, tmp_path: Path
) -> None:
    """Fix round 2 (B-I1): the create timed out but the console shows the batch. John follows the printed text: put
    its id into batch.json with status "submitted", keep the ledger entry open, run --resume. That collects and
    settles the batch from its real usage, and never submits a second one."""
    with pytest.raises(p2_live.P2Refused, match="MAY exist") as refused:
        _run(ledger, tmp_path, FakeClient(GOOD, create_error=TimeoutError("lost")))
    text = str(refused.value)
    assert '"status": "submitted"' in text and "--resume" in text and "do NOT close" in text
    manifest_path = tmp_path / "data" / "batch.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.update(status="submitted", batch_id="msgbatch_found_in_console")  # what John does by hand
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    runs_before = len(ledger.load()["runs"])
    collect = FakeClient(GOOD, statuses=("ended",))
    assert _run(ledger, tmp_path, collect, resume=True) == 0
    entry = _entry(ledger)
    assert collect.created == [] and len(ledger.load()["runs"]) == runs_before  # no second batch, no new entry
    assert entry["reserved_usd"] == 0.0 and entry["actual_usd"] > 0 and entry["status"] == "done"
    assert json.loads((tmp_path / "out" / "p2_router.json").read_text(encoding="utf-8"))["ledger_entry"] == entry["id"]


def test_p2_a_held_reservation_alone_refuses_a_new_run(ledger: SpendLedger, tmp_path: Path) -> None:
    with pytest.raises(p2_live.P2Refused):
        _run(ledger, tmp_path, FakeClient(GOOD, create_error=TimeoutError("lost")))
    (tmp_path / "data" / "batch.json").unlink()  # even with the manifest gone ...
    fresh = FakeClient(GOOD)
    with pytest.raises(p2_live.P2Refused, match="still holds a reservation"):
        _run(ledger, tmp_path, fresh)
    assert fresh.created == []


def test_p2_create_is_made_once_with_no_sdk_retry_and_a_long_timeout(ledger: SpendLedger, tmp_path: Path) -> None:
    client = FakeClient(GOOD)
    assert _run(ledger, tmp_path, client) == 0
    assert client.create_options == [{"max_retries": 0, "timeout": p2_live.CREATE_TIMEOUT_S}]
    assert p2_live.CREATE_TIMEOUT_S >= 300


def test_p2_the_submitting_manifest_exists_before_create_is_called(ledger: SpendLedger, tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    class Spy(FakeClient):
        def _create(self, requests: list[dict[str, Any]]) -> Any:
            seen.update(json.loads((tmp_path / "data" / "batch.json").read_text(encoding="utf-8")))
            return super()._create(requests)

    assert _run(ledger, tmp_path, Spy(GOOD)) == 0
    assert seen["status"] == "submitting" and seen["ledger_entry"] == _entry(ledger)["id"]


def test_p2_resume_after_a_finished_run_refuses_and_does_not_double_count(ledger: SpendLedger, tmp_path: Path) -> None:
    assert _run(ledger, tmp_path, FakeClient(GOOD)) == 0
    before = _entry(ledger)["actual_usd"]
    with pytest.raises(p2_live.P2Refused, match="count its cost twice"):
        _run(ledger, tmp_path, FakeClient(GOOD, statuses=("ended",)), resume=True)
    assert _entry(ledger)["actual_usd"] == before and _entry(ledger)["calls"] == 1


def test_p2_resume_without_a_manifest_is_a_clear_refusal(ledger: SpendLedger, tmp_path: Path) -> None:
    with pytest.raises(p2_live.P2Refused, match="does not exist"):
        _run(ledger, tmp_path, FakeClient(GOOD), resume=True)


def test_p2_a_reserve_refusal_closes_the_entry_as_stopped_at_cap(
    ledger: SpendLedger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: Any, usd: float) -> Any:
        raise CapReached("no room")

    monkeypatch.setattr(RunBudget, "reserve", refuse)
    client = FakeClient(GOOD)
    with pytest.raises(p2_live.P2Refused, match="no room"):
        _run(ledger, tmp_path, client)
    assert client.created == [] and _entry(ledger)["status"] == "stopped_at_cap"


def test_p2_a_live_run_needs_an_explicit_max_cost() -> None:
    with pytest.raises(SystemExit) as exc:
        p2_live.main(["--i-have-johns-ok"])
    assert exc.value.code == 2


def test_p2_require_fixed_checks_every_in_domain_entry_too() -> None:
    mapping = {"status": "fixed", "bitext": {"a": {"v1_intent": "order_status", "status": "proposed"},
                                             "b": {"v1_intent": "other"}}}
    with pytest.raises(p2_live.P2Refused, match=r"\['a'\]"):
        p2_live.require_fixed(mapping)


def test_p2_errored_requests_keep_the_real_error_kind() -> None:
    rows = _results({"x": SimpleNamespace(
        type="errored", error=SimpleNamespace(type="error", error=SimpleNamespace(type="overloaded_error")))})
    assert rows[0]["error"] == "overloaded_error"


def test_p2_missing_counts_items_without_a_result_even_with_unknown_ids() -> None:
    rows = _results({"bitext-00000": _answer("other"), "unknown-1": _answer("other"), "unknown-2": _answer("other")})
    rep = p2_live.build_report(_items(), rows, {"model": MODEL})
    assert rep["requests"]["missing"] == 4


def test_p2_shop_intent_accuracy_sits_beside_the_overall_accuracy() -> None:
    b = p2_live.score(_items(), _results(GOOD))["sets"]["bitext"]
    assert (b["shop_intent_accuracy"]["k"], b["shop_intent_accuracy"]["n"]) == (2, 3)
    assert "macro-F1 is over the 3" in b["macro_f1_note"]


# ---- polling, timeout, resume -----------------------------------------------------------------------------------
def test_p2_poll_backs_off_to_a_maximum_and_times_out() -> None:
    delays: list[float] = []
    clock = {"t": 0.0}

    def sleep(s: float) -> None:
        delays.append(s)
        clock["t"] += s

    client = FakeClient({}, statuses=("in_progress",))
    with pytest.raises(p2_live.BatchTimeout, match="had not ended"):
        p2_live.wait_for_batch(client, "b", 1000.0, sleep=sleep, monotonic=lambda: clock["t"])
    assert delays[:4] == [15.0, 22.5, 33.75, 50.625] and max(delays) == 120.0


def test_p2_timeout_leaves_the_reservation_and_resume_never_resubmits(ledger: SpendLedger, tmp_path: Path) -> None:
    stuck = FakeClient(GOOD, statuses=("in_progress",))
    with pytest.raises(p2_live.P2Refused, match="--resume"):
        _run(ledger, tmp_path, stuck, timeout_s=60.0)
    held = _entry(ledger)
    assert held["status"] == "running" and held["reserved_usd"] > 0 and len(stuck.created) == 1
    with pytest.raises(p2_live.P2Refused, match="already submitted"):  # a plain re-run must not submit a second batch
        _run(ledger, tmp_path, FakeClient(GOOD))
    done = FakeClient(GOOD, statuses=("ended",))
    assert _run(ledger, tmp_path, done, resume=True) == 0
    assert done.created == [] and len(ledger.load()["runs"]) == 3  # no new entry, no new batch
    after = _entry(ledger)
    assert after["reserved_usd"] == 0.0 and after["actual_usd"] > 0 and after["status"] == "done"


# ---- partial batches --------------------------------------------------------------------------------------------
def test_p2_a_partial_batch_is_marked_partial_and_billed_only_for_what_succeeded(
    ledger: SpendLedger, tmp_path: Path
) -> None:
    answers = dict(GOOD)
    answers["bitext-00002"] = SimpleNamespace(
        type="errored", error=SimpleNamespace(type="error", error=SimpleNamespace(type="overloaded_error")))
    answers["clinc-00000"] = SimpleNamespace(type="expired")
    del answers["bank-00000"]  # no result row at all
    assert _run(ledger, tmp_path, FakeClient(answers)) == 2
    entry = _entry(ledger)
    assert entry["status"] == "partial" and entry["actual_usd"] == pytest.approx(2 * 0.000100 * 0.5 + 2 * 0.00005 * 0.5)
    assert not (tmp_path / "out" / "p2_router.json").exists()  # a partial run never overwrites the full result
    md = (tmp_path / "out" / "p2_router_PARTIAL.md").read_text(encoding="utf-8")
    assert md.startswith("> **PARTIAL")
    report = json.loads((tmp_path / "out" / "p2_router_PARTIAL.json").read_text(encoding="utf-8"))
    assert report["sets"]["bitext"]["n_scored"] == 2 and report["sets"]["bitext"]["n_not_scored"] == 1
    assert report["requests"]["missing"] == 1 and report["complete"] is False


# ---- scoring maths ----------------------------------------------------------------------------------------------
def _results(answers: dict[str, Any]) -> list[dict[str, Any]]:
    return p2_live.collect_results(FakeClient(answers), "b")


def test_p2_scoring_counts_accuracy_wilson_intervals_and_the_confusion() -> None:
    sc = p2_live.score(_items(), _results(GOOD))
    b = sc["sets"]["bitext"]
    assert (b["n_scored"], b["accuracy"]["k"], b["accuracy"]["n"]) == (3, 2, 3)
    assert b["accuracy"]["ci95"] == list(wilson(2, 3)) and b["accuracy"]["rate"] == round(2 / 3, 4)
    assert b["per_v1_intent"]["complaint"]["recall"]["k"] == 0
    assert b["confusion"]["complaint"] == {"order_status": 1} and b["label"] == "SYNTHETIC"
    assert b["macro_f1"] is not None and 0 <= b["macro_f1"] <= 1
    assert sc["sets"]["clinc_oos"]["said_other"]["k"] == 1 and sc["sets"]["banking77"]["false_shop_intent"]["k"] == 1
    both = sc["sets"]["off_domain_combined"]
    assert (both["n_scored"], both["said_other"]["k"], both["said_other"]["ci95"]) == (2, 1, list(wilson(1, 2)))
    assert sc["complete"] is True


def test_p2_an_unparsed_or_truncated_answer_is_invalid_never_other() -> None:
    answers = dict(GOOD)
    answers["clinc-00000"] = _answer("garbage")
    answers["bank-00000"] = _answer("other", stop="max_tokens")  # truncated: not trusted even if it parses
    sc = p2_live.score(_items(), _results(answers))
    for name in ("clinc_oos", "banking77"):
        s = sc["sets"][name]
        assert s["n_invalid"] == 1 and s["said_other"]["k"] == 0 and s["false_shop_intent"]["k"] == 0
        assert s["confusion"] == {"invalid": 1}


def test_p2_actual_cost_is_the_batch_price_of_succeeded_requests_only() -> None:
    rows = _results({"a": _answer("other"), "b": SimpleNamespace(type="canceled")})
    assert p2_live.actual_cost_usd(rows, MODEL) == pytest.approx((1000 * 0.10 + 100 * 0.50) / 1e6 * 0.5)


# ---- report rendering and re-render ----------------------------------------------------------------------------
def test_p2_report_is_counts_only_labels_bitext_synthetic_and_rerenders_without_a_client(
    ledger: SpendLedger, tmp_path: Path
) -> None:
    assert _run(ledger, tmp_path, FakeClient(GOOD)) == 0
    out = tmp_path / "out"
    text = (out / "p2_router.json").read_text(encoding="utf-8") + (out / "p2_router.md").read_text(encoding="utf-8")
    assert "SECRET-ROW-TEXT" not in text  # row text never reaches the committed report
    md = (out / "p2_router.md").read_text(encoding="utf-8")
    assert "SYNTHETIC" in md and "95% CI" in md and "Confusion counts" in md and "CLINC150 oos test" in md
    before = (out / "p2_router.json").read_text(encoding="utf-8")
    assert p2_live.rerender(_items(), data_dir=tmp_path / "data", out_dir=out) == 0
    again = json.loads((out / "p2_router.json").read_text(encoding="utf-8"))
    assert again["sets"] == json.loads(before)["sets"] and again["actual_usd"] == json.loads(before)["actual_usd"]
    assert again == json.loads(before)  # a re-render is byte-for-byte the same report, "finished" included


def test_p2_rerender_keeps_the_finish_time_of_a_manifest_settled_before_it_was_stored(
    ledger: SpendLedger, tmp_path: Path
) -> None:
    """The first live run (2026-12-08) settled before the manifest stored "finished": a re-render must take the time
    from the committed report, never the submit time."""
    assert _run(ledger, tmp_path, FakeClient(GOOD)) == 0
    out, manifest_file = tmp_path / "out", tmp_path / "data" / "batch.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    manifest.pop("finished", None)
    manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
    report = json.loads((out / "p2_router.json").read_text(encoding="utf-8"))
    report["finished"] = "2026-12-08T12:58:53+00:00"
    (out / "p2_router.json").write_text(json.dumps(report), encoding="utf-8")
    assert p2_live.rerender(_items(), data_dir=tmp_path / "data", out_dir=out) == 0
    assert json.loads((out / "p2_router.json").read_text(encoding="utf-8"))["finished"] == "2026-12-08T12:58:53+00:00"


@pytest.mark.datasets
def test_p2_planned_row_counts_on_the_real_datasets() -> None:
    root = paths.data_root()
    if not paths.available(root):
        pytest.skip("G:/datasets/p2 not available")
    items = p2_live.build_items(root, p2_live.load_mapping())
    assert len(items) == 6875 and len({i.custom_id for i in items}) == 6875
    assert {i.set for i in items if i.expected != "other"} == {"bitext"}
