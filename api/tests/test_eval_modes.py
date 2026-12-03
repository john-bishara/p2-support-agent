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
