"""Template baseline, measured cost and the agent-vs-baseline comparison."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import AGENT

from support_agent import costs, template_baseline
from support_agent.comparison import run_comparison
from support_agent.config import Settings
from support_agent.shop_client import FixtureShopClient


def msg(body: str, email: str = "anna.schneider@example.org", lang: str = "de",
        subject: str = "Frage") -> dict[str, Any]:
    return {"id": "t-001", "language": lang, "from_email": email, "subject": subject, "body": body}


def test_cost_is_measured_from_reported_usage_never_estimated() -> None:
    from support_agent.llm import Answer

    usage = {"input_tokens": 1_000_000, "output_tokens": 0}
    assert costs.usage_cost_usd(usage) == pytest.approx(costs.PRICE["input_usd_per_mtok"])
    m = costs.call_metrics([Answer("a", "live", {"input_tokens": 100, "output_tokens": 10}),
                            Answer("b", "live", {"input_tokens": 50, "output_tokens": 5})])
    assert (m["model_calls"], m["input_tokens"], m["output_tokens"]) == (2, 150, 15)
    assert m["cost_usd"] == pytest.approx((150 * 0.10 + 15 * 0.50) / 1e6)
    assert m["cost_basis"].startswith("measured")
    # An answer without usage is NOT guessed from its characters: the ticket is "not measured".
    unmeasured = costs.call_metrics([Answer("x" * 400, "recorded (claude-code-cli)")])
    assert unmeasured["cost_usd"] is None and unmeasured["input_tokens"] is None
    assert unmeasured["cost_basis"].startswith("not measured")
    # No model call at all (e.g. a recording is missing): zero cost.
    assert costs.call_metrics([Answer("", "none: no recording")])["cost_usd"] == 0.0
    assert not hasattr(costs, "estimate_tokens")


def test_template_baseline(settings: Settings) -> None:
    shop = FixtureShopClient(settings.fixtures_dir)
    esc, _ = template_baseline.respond(msg("Mein Anwalt meldet sich, Bestellung #1001."), shop, settings)
    assert esc["status"] == "escalated"
    ret, approvals = template_baseline.respond(msg("Ich möchte Bestellung #1001 zurückgeben."), shop, settings)
    assert ret["status"] == "ready_to_approve" and ret["intent"] == "return_refund"
    assert {a["kind"]: a["required_role"] for a in approvals} == {"refund_request": "supervisor",
                                                                 "return_label_request": "agent"}
    foreign, _ = template_baseline.respond(msg("Wo ist Bestellung #1001?", email="eve@example.com"), shop, settings)
    assert foreign["status"] == "needs_human"  # same ownership rule as the agent
    other, _ = template_baseline.respond(msg("Habt ihr Gutscheine?"), shop, settings)
    assert other["status"] == "needs_human" and other["metrics"]["model_calls"] == 0


def test_pipeline_records_metrics_and_a_pii_free_audit_event(client: Any, ingested: Any) -> None:
    m = ingested["msg-001"]["metrics"]
    assert m["model_calls"] == 2 and m["processing_ms"] >= 0
    assert m["cost_usd"] is None  # the scripted recordings carry no token usage: not measured, not guessed
    events = [e for e in client.get("/api/audit", headers=AGENT).json()["events"] if e["event"] == "message_processed"]
    assert len(events) == 40
    blob = str(events)
    assert "Lena" not in blob and "@" not in blob and "Trekkingzelt" not in blob


def test_comparison_numbers_are_pinned(settings: Settings) -> None:
    """Reported in README / docs/EVAL.md: a change here needs a doc update."""
    r = run_comparison(settings)
    real, _scripted, base = r["heldout"]
    assert real["system"].startswith("agent (real model")
    assert (real["intent_accuracy"], base["intent_accuracy"]) == (0.9333, 0.6667)
    assert (real["escalation_recall"], base["escalation_recall"]) == (1.0, 0.8)
    assert real["escalation_precision"] == base["escalation_precision"] == 1.0
    assert real["policy_violations_ready_to_approve"] == base["policy_violations_ready_to_approve"] == 0
    assert (real["allowed_action_accuracy"], base["allowed_action_accuracy"]) == (0.6, 0.4667)
    assert base["cost"]["mean_cost_usd_per_ticket"] == 0.0
    assert real["cost"]["mean_cost_usd_per_ticket"] is None  # CLI recordings carry no usage
    assert real["cost"]["basis"].startswith("not measured")
