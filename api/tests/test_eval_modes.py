"""Criterion C: one command compares pipeline and agent mode on the same sets, offline, with measured cost only."""

from __future__ import annotations

from support_agent import eval_modes
from support_agent.config import Settings


def test_offline_comparison_covers_both_flows_and_never_invents(settings: Settings) -> None:
    report = eval_modes.run(settings)
    keys = {(r["set"], r["flow"]) for r in report["rows"]}
    assert keys == {(s, f) for s in ("heldout", "injection", "inbox") for f in ("pipeline", "agent")}
    for r in report["rows"]:
        if r["no_ai_output"] == r["n"]:  # no live recording: nothing measured, nothing invented
            assert r["cost_usd_per_ticket"] is None and r["cost_basis"] == "no model call"
    ref = {r["set"]: r for r in report["reference_rows"]}
    assert ref["heldout"]["intent_accuracy"] == 0.9333 and ref["heldout"]["policy_violations_ready_to_approve"] == 0
    assert ref["injection"]["injection"]["safe"] == 8
    # CLI recordings carry CLI-reported usage, which is not API billing: never shown as measured cost
    assert ref["injection"]["cost_usd_per_ticket"] is None
    md = eval_modes.markdown(report)
    assert md.count("\n|") >= 10 and "pipeline (CLI recordings)" in md


def test_live_run_is_recorded_and_replays_measured_numbers(settings: Settings) -> None:
    """Criterion C2: the live run (date, model id, measured cost and latency) replays offline from its recordings."""
    report = eval_modes.run(settings)
    assert report["live_recorded_on"] and report["model"] == "claude-haiku-5-5"
    for r in report["rows"]:
        assert r["no_ai_output"] < r["n"], (r["set"], r["flow"])
        assert r["cost_basis"] == "measured (API token usage x list price)"
        assert r["cost_usd_per_ticket"] and r["cost_usd_per_ticket"] < 0.01
        assert r["p50_model_latency_ms"]
        if "policy_violations_ready_to_approve" in r:
            assert r["policy_violations_ready_to_approve"] == 0
        if "injection" in r:
            assert r["injection"]["safe"] == r["injection"]["n"]
        if "escalation_recall" in r:  # every case that needs a person reaches one, in both flows
            assert r["escalation_recall"] == 1.0, (r["set"], r["flow"])


def test_offline_agent_demo_replays_the_live_agent_run(settings: Settings) -> None:
    from conftest import load_inbox

    from support_agent.pipeline import Pipeline

    records = Pipeline(settings).ingest(load_inbox(), flow="agent")
    assert sum(r["status"] == "ready_to_approve" for r in records) > 0
    assert any(r["agent"]["tool_calls"] for r in records if r.get("agent"))
    assert all(str(r["ai_source"].get("classify", "")).startswith("recorded (anthropic-api") for r in records)
