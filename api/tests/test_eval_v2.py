"""Held-out v2 statistics: three-way escalation scoring, bootstrap intervals, judge summary and block verdicts."""

from __future__ import annotations

from support_agent import eval_v2


def row(i: int, run: int, label: bool, kw: bool, model: bool | None, **kw_: object) -> dict[str, object]:
    base = {"id": f"t{i}", "run": run, "label_escalate": label, "intent_ok": True, "actions_ok": True,
            "ready": False, "escalated": kw or bool(model), "kw": kw, "model": model, "claim_blocked": False,
            "no_ai": False, "stale": False, "cost": 0.001}
    return base | kw_


def test_escalation_is_scored_three_ways() -> None:
    rows = [row(1, 1, True, True, True), row(2, 1, True, False, True), row(3, 1, True, False, False),
            row(4, 1, False, False, True), row(5, 1, False, False, False)]
    m = eval_v2._metrics(rows)
    assert m["escalation_keywords_recall"] == 1 / 3 and m["escalation_keywords_precision"] == 1.0
    assert m["escalation_model_recall"] == 2 / 3 and m["escalation_model_precision"] == 2 / 3
    assert m["escalation_both_recall"] == 2 / 3 and m["escalation_both_precision"] == 2 / 3


def test_bootstrap_interval_contains_the_point_and_is_reproducible() -> None:
    rows = [row(i, r, i % 3 == 0, i % 3 == 0 and i % 2 == 0, i % 3 == 0, intent_ok=(i + r) % 4 != 0)
            for i in range(60) for r in (1, 2, 3)]
    a, b = eval_v2.with_intervals(rows), eval_v2.with_intervals(rows)
    assert a == b
    m = a["intent_accuracy"]
    assert m["ci95"][0] <= m["value"] <= m["ci95"][1] and m["ci95"][0] < m["ci95"][1]


def test_judge_summary_splits_blocks_into_real_catches_and_false_blocks() -> None:
    d = {"draft": {"reply": "Hallo [NAME]."}}
    records = [{"id": "a", "status": "needs_human", "reasons": ["Blocked: date"], **d},
               {"id": "b", "status": "needs_human", "reasons": ["Blocked: amount"], **d},
               {"id": "c", "status": "ready_to_approve", "reasons": [], **d}]
    ok = {"facts_correct": 1, "resolves_request": 2, "invented_promise": 0, "tone_ok": 1, "notes": ""}
    grades = {"a": ok | {"facts_correct": 0, "notes": "wrong date"}, "b": ok, "c": ok | {"invented_promise": 1}}
    s = eval_v2.judge_summary(grades, records)
    assert s["blocked_drafts"]["real_catch"] == 1 and s["blocked_drafts"]["false_block"] == 1
    assert s["ready_drafts"]["invented_promise"] == 1.0 and s["ready_drafts"]["problems"][0]["id"] == "c"


def test_judge_summary_splits_blocks_by_what_blocked_them() -> None:
    """Review finding: the claim check was blamed for every block; it runs only when no default guard fired."""
    d = {"draft": {"reply": "Hallo [NAME]."}, "status": "needs_human"}
    records = [{"id": "a", "reasons": ["Blocked: promise not backed"], "claim_check": {"unsupported": ["x"]}, **d},
               {"id": "b", "reasons": ["Blocked: no valid answer"], "claim_check": {"unsupported": None}, **d},
               {"id": "c", "reasons": ["Blocked: date not in order data"], **d}]
    ok = {"facts_correct": 1, "resolves_request": 2, "invented_promise": 0, "tone_ok": 1, "notes": ""}
    s = eval_v2.judge_summary({"a": ok, "b": ok | {"invented_promise": 1}, "c": ok}, records)["blocked_drafts"]
    assert s["by_claim_check"] == {"n": 2, "graded": 2, "real_catch": 1, "false_block": 1}
    assert s["by_default_guards"] == {"n": 1, "graded": 1, "real_catch": 0, "false_block": 1}
    assert eval_v2.claim_blocked(records[1]) and not eval_v2.claim_blocked(records[2])
    assert not eval_v2.claim_blocked({"claim_check": {"unsupported": []}})


def test_parse_judge_rejects_out_of_range_grades() -> None:
    assert eval_v2.parse_judge('{"facts_correct": 1, "resolves_request": 3, "invented_promise": 0, "tone_ok": 1}') \
        is None
    assert eval_v2.parse_judge('{"facts_correct": 1, "resolves_request": 2, "invented_promise": 0, "tone_ok": 1}')


GRADE = '{"facts_correct": 0, "resolves_request": 1, "invented_promise": 1, "tone_ok": 1, "notes": "cap {50}"}'


def test_parse_judge_reads_the_grade_after_the_judges_reasoning() -> None:
    """Live run 2026-12-03: 16 of 261 judge answers reasoned first ("Checking the facts: ...") and ended with the
    JSON grade, plain or in a ```json fence. The grade is the last JSON object of the answer."""
    for raw in (f"Facts: total {{129.90}} vs cap 50.\n\n{GRADE}", f"Checks:\n- ok\n\n```json\n{GRADE}\n```",
                f"<br>\n\n{GRADE}"):
        assert eval_v2.parse_judge(raw) == {"facts_correct": 0, "resolves_request": 1, "invented_promise": 1,
                                            "tone_ok": 1, "notes": "cap {50}"}


def test_parse_judge_still_rejects_an_answer_without_a_valid_grade() -> None:
    assert eval_v2.parse_judge("The draft looks fine.") is None
    assert eval_v2.parse_judge('Grade: {"facts_correct": 1} and more text') is None
    assert eval_v2.parse_judge(GRADE.replace('"tone_ok": 1', '"tone_ok": 5')) is None


def test_parse_judge_takes_the_final_grade_and_never_one_followed_by_more_text() -> None:
    first = GRADE.replace('"facts_correct": 0', '"facts_correct": 1')
    assert eval_v2.parse_judge(f"Draft grade: {first}\nOn reflection:\n{GRADE}")["facts_correct"] == 0
    assert eval_v2.parse_judge(f"{GRADE}\n\nThat is my grade.") is None


def test_kappa_is_one_for_identical_labels_and_corrects_for_chance() -> None:
    assert eval_v2._kappa(["a", "b", "a"], ["a", "b", "a"]) == 1.0
    # 50% raw agreement on a coin-flip-like split is no better than chance.
    assert eval_v2._kappa(["a", "a", "b", "b"], ["a", "b", "a", "b"]) == 0.0


def test_v2_report_has_keyword_numbers_and_label_agreement_without_a_live_run() -> None:
    import json

    from support_agent.config import PROJECT_ROOT
    report = json.loads((PROJECT_ROOT / "docs" / "eval" / "v2.json").read_text(encoding="utf-8"))
    kw = report["flows"]["pipeline"]["keyword_rules"]
    assert kw["escalation_keywords_recall"]["value"] is not None
    ag = report["label_agreement"]
    assert ag["n"] == 180 and ag["escalate"]["agree"] <= 180
    md = (PROJECT_ROOT / "docs" / "eval" / "v2.md").read_text(encoding="utf-8")
    assert "Keyword rules alone" in md and "not a person's" in md


def test_blocked_drafts_the_judge_did_not_grade_still_count() -> None:
    """Review finding: with no judge answer the report said 0 blocked drafts instead of 'not graded'."""
    records = [{"id": "a", "status": "needs_human", "reasons": ["Blocked: date"], "draft": {"reply": "x"}},
               {"id": "b", "status": "needs_human", "reasons": ["no AI output"], "draft": None}]
    b = eval_v2.judge_summary({"a": None}, records)["blocked_drafts"]
    assert b["n"] == 1 and b["graded"] == 0 and b["not_graded"] == 1
    assert b["real_catch"] is None and b["false_block"] is None


def test_an_incomplete_live_run_is_not_published() -> None:
    flows = {"pipeline": {"recorded": True, "no_ai_output": 3, "stale_recordings": 0, "judge": {"judge_failed": 1}},
             "agent": {"recorded": False, "no_ai_output": 540, "stale_recordings": 0}}
    gaps = eval_v2.incomplete({"flows": flows})
    assert gaps == ["pipeline: 3 ticket-runs without a model answer", "pipeline: judge failed on 1 drafts",
                    "agent: not recorded"]
    assert eval_v2.incomplete({"flows": {"agent": flows["agent"]}}) == []  # nothing recorded yet: no gap
    assert eval_v2.incomplete({"flows": {"pipeline": {"recorded": True, "no_ai_output": 0, "stale_recordings": 0,
                                                      "judge": {"judge_failed": 0}}}}) == []


def test_an_incomplete_recording_replayed_offline_publishes_no_model_numbers() -> None:
    """Review finding: a live run cut short left partial recordings, which the offline replay (and CI) published."""
    import json

    from support_agent.config import PROJECT_ROOT
    report = json.loads((PROJECT_ROOT / "docs" / "eval" / "v2.json").read_text(encoding="utf-8"))
    for f in report["flows"].values():
        f.update(recorded=True, no_ai_output=12, metrics={"intent_accuracy": {"value": 0.9, "ci95": [0.8, 1.0]}})
    gaps = eval_v2.incomplete(report)
    held = eval_v2.withhold_model_numbers(report, gaps)
    assert all("metrics" not in f for f in held["flows"].values()) and held["incomplete"] == gaps
    md = eval_v2.markdown(held)
    assert "incomplete, so no model numbers are published" in md and "0.90" not in md
