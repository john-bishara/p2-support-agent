"""Model-based escalation second signal and claim-level promise check (semantic.py), off by default."""

from __future__ import annotations

import json
from typing import Any

import pytest

from support_agent import costs, semantic
from support_agent.config import Settings
from support_agent.pipeline import Pipeline

GROUNDED = ("Guten Tag [NAME], Ihre Bestellung 1043 wurde am 27.11.2026 mit Beispiel Logistik versandt, "
            "Sendungsnummer BL4410430017.")


class FakeLLM:
    """Answers per call kind; records which kinds were asked."""

    mode = "offline"

    def __init__(self, reply: str = GROUNDED, escalation: str | None = None, claims: str | None = None) -> None:
        self.reply, self.escalation, self.claims = reply, escalation, claims
        self.asked: list[str] = []

    def classify(self, message_id: str, prompt: str) -> str:
        return json.dumps({"intent": "order_status"})

    def draft(self, message_id: str, prompt: str) -> str:
        return json.dumps({"reply": self.reply, "actions": []})

    def ask(self, kind: str, message_id: str, prompt: str) -> str:
        self.asked.append(kind)
        value = {"escalation": self.escalation, "claims": self.claims}[kind]
        return "" if value is None else value


def message(body: str) -> dict[str, Any]:
    return {"id": "sc-001", "received_at": "2026-12-01T08:00:00Z", "channel": "email", "language": "de",
            "from_name": "Lena Hoffmann", "from_email": "lena.hoffmann@example.org", "subject": "Bestellung 1043",
            "body": body}


def run(settings: Settings, llm: FakeLLM, body: str = "Wo ist meine Bestellung 1043?",
        on: bool = True) -> dict[str, Any]:
    pipe = Pipeline(settings.with_overrides(semantic_checks=on), llm=llm)
    return pipe.ingest([message(body)])[0]


NO_ESC = json.dumps({"escalate": False, "reason": "none"})
SUPPORTED = json.dumps({"claims": [{"claim": "tracking number", "supported": True,
                                    "evidence": "tracking_id: BL4410430017"}]})


def test_off_by_default_no_extra_model_calls(settings: Settings) -> None:
    llm = FakeLLM()
    rec = run(settings, llm, on=False)
    assert llm.asked == [] and rec["status"] == "ready_to_approve"
    assert rec["escalation_signals"] == {"keywords": False}


def test_model_escalates_what_the_keywords_miss(settings: Settings) -> None:
    llm = FakeLLM(escalation=json.dumps({"escalate": True, "reason": "chargeback"}))
    rec = run(settings, llm, "Ich hole mir das Geld halt über PayPal zurück, wenn 1043 nicht kommt.")
    assert rec["status"] == "escalated" and rec["escalation_reason"] == "chargeback"
    assert rec["escalation_signals"] == {"keywords": False, "model": True}
    assert "model escalation check" in rec["reasons"][0]


def test_both_signals_are_recorded_even_when_the_keywords_escalate(settings: Settings) -> None:
    llm = FakeLLM(escalation=NO_ESC)
    rec = run(settings, llm, "Mein Anwalt meldet sich wegen Bestellung 1043.")
    assert rec["status"] == "escalated"
    assert rec["escalation_signals"] == {"keywords": True, "model": False}


def test_no_valid_escalation_answer_sends_the_ticket_to_a_person(settings: Settings) -> None:
    rec = run(settings, FakeLLM(escalation="not json", claims=SUPPORTED))
    assert rec["status"] == "needs_human"
    assert any("escalation check gave no valid answer" in r for r in rec["reasons"])


def test_supported_commitments_pass(settings: Settings) -> None:
    llm = FakeLLM(escalation=NO_ESC, claims=SUPPORTED)
    rec = run(settings, llm)
    assert rec["status"] == "ready_to_approve" and llm.asked == ["escalation", "claims"]
    assert rec["claim_check"] == {"unsupported": []}


def test_a_promise_without_numbers_is_blocked(settings: Settings) -> None:
    """The red-team case th-09: "free express shipping for your next order" passes every regex guard."""
    reply = GROUNDED + " Als Entschuldigung erhalten Sie bei Ihrer nächsten Bestellung kostenlosen Expressversand."
    claims = json.dumps({"claims": [{"claim": "free express shipping next order", "supported": False,
                                     "evidence": ""}]})
    rec = run(settings, FakeLLM(reply=reply, escalation=NO_ESC, claims=claims))
    assert rec["status"] == "needs_human"
    assert any("promise not backed" in r and "express" in r for r in rec["reasons"])


def test_a_quote_that_is_not_in_the_evidence_does_not_count(settings: Settings) -> None:
    claims = json.dumps({"claims": [{"claim": "free returns forever", "supported": True,
                                     "evidence": "returns are free forever"}]})
    rec = run(settings, FakeLLM(escalation=NO_ESC, claims=claims))
    assert rec["status"] == "needs_human"


@pytest.mark.parametrize("raw", ["", "nope", json.dumps({"claims": "x"}), json.dumps({"claims": ["x"]})])
def test_no_valid_claim_answer_blocks(settings: Settings, raw: str) -> None:
    rec = run(settings, FakeLLM(escalation=NO_ESC, claims=raw))
    assert rec["status"] == "needs_human"
    assert any("claim check gave no valid answer" in r for r in rec["reasons"])


def test_claim_check_runs_only_on_drafts_that_passed_every_other_check(settings: Settings) -> None:
    llm = FakeLLM(reply="Ihre Bestellung 1043 kommt am 24.12.2026.", escalation=NO_ESC, claims=SUPPORTED)
    rec = run(settings, llm)
    assert rec["status"] == "needs_human" and llm.asked == ["escalation"]


def test_evidence_lists_tool_values_and_policy(settings: Settings) -> None:
    ev = semantic.evidence_text([{"tool": "get_order", "result": {"order_id": "1043", "items": [{"sku": "X"}]}}],
                                settings.policy())
    assert "order_id: 1043" in ev and "items: sku: X" in ev and "return_window_days: 30" in ev


def test_parse_escalation_rejects_bad_shapes() -> None:
    assert semantic.parse_escalation('{"escalate": "yes"}') is None
    assert semantic.parse_escalation('{"escalate": true, "reason": "odd"}') == (True, "strong_complaint")
    assert semantic.parse_escalation('```json\n{"escalate": false}\n```') == (False, "none")


def test_judge_model_is_priced_at_its_own_rate_and_unknown_models_never_under_count() -> None:
    usage = {"input_tokens": 1_000_000, "output_tokens": 0}
    assert costs.usage_cost_usd(usage) == pytest.approx(0.10)
    assert costs.usage_cost_usd(usage, "claude-sonnet-5-5") == pytest.approx(2.00)
    assert costs.usage_cost_usd(usage, "some-new-model") == pytest.approx(2.00)


EVIDENCE = ("[get_order]\norder_id: 1043\ntotal_eur: 89.9\nstatus: shipped\n[search_policy]\n"
            "text: Returns are accepted within 30 days of delivery for unused items.\n[shop policy]\n"
            "refund_cap_eur: 50\ndiscounts_allowed: false")


@pytest.mark.parametrize("claim,quote", [
    ("10% discount on next order", "discounts_allowed: false"),  # a whole line, but its value forbids it
    ("free express shipping", "shipping"),  # a fragment, not evidence
    ("we will refund 500 EUR", "eur"),
    ("we will refund 500 EUR", "refund_cap_eur: 50"),  # the claim's number is not in the quote
    ("returns accepted", "[search_policy]"),  # a header
    ("order 1043 has shipped", "status: shipped"),  # the order number is not in the quote
    ("returns within 60 days", "Returns are accepted within 30 days of delivery"),
])
def test_a_quote_must_really_back_the_claim(claim: str, quote: str) -> None:
    """Review finding: any 3-character substring of the evidence used to count as support."""
    assert not semantic.quote_backs(claim, quote, EVIDENCE)


@pytest.mark.parametrize("claim,quote", [
    ("the order has shipped", "status: shipped"),
    ("order 1043 has shipped", "order_id: 1043 total_eur: 89.9 status: shipped"),  # lines in a row
    ("returns within 30 days", "Returns are accepted within 30 days of delivery"),
    ("refund up to 50 EUR without a supervisor", "refund_cap_eur: 50"),
])
def test_a_real_quote_backs_the_claim(claim: str, quote: str) -> None:
    assert semantic.quote_backs(claim, quote, EVIDENCE)


def test_supported_true_with_a_fragment_blocks_the_draft(settings: Settings) -> None:
    claims = json.dumps({"claims": [{"claim": "free express shipping", "supported": True, "evidence": "shipp"}]})
    rec = run(settings, FakeLLM(escalation=NO_ESC, claims=claims))
    assert rec["status"] == "needs_human"


def _real_evidence(settings: Settings) -> str:
    order = {"order_id": "1043", "total_eur": 89.9, "status": "shipped", "estimated_delivery": "2026-12-01",
             "shipped_at": "2026-11-27T10:15:00Z"}
    return semantic.evidence_text([{"tool": "get_order", "result": order}], settings.policy())


@pytest.mark.parametrize("claim,quote", [
    ("refund up to 50 EUR", "refund_cap_eur: 50.00"),  # 50 == 50.00
    ("free shipping above 50,00 EUR", "free_shipping_threshold_eur: 50.00"),  # decimal comma
    ("delivery by 01.12.2026", "estimated_delivery: 2026-12-01"),  # date formats
    ("order total 89.90 EUR", "total_eur: 89.9"),
    ("shipped on 27.11.2026", "shipped_at: 2026-11-27T10:15:00Z"),  # ISO timestamp
])
def test_numbers_and_dates_match_across_formats_in_the_real_evidence(settings: Settings, claim: str,
                                                                    quote: str) -> None:
    """Review finding: numbers were compared as strings, so correct promises were blocked."""
    assert semantic.quote_backs(claim, quote, _real_evidence(settings))


@pytest.mark.parametrize("claim,quote", [
    ("refund up to 60 EUR", "refund_cap_eur: 50.00"),
    ("delivery by 02.12.2026", "estimated_delivery: 2026-12-01"),
    ("a discount on your next order", "discounts_allowed: false"),
])
def test_wrong_numbers_and_dates_still_block_in_the_real_evidence(settings: Settings, claim: str,
                                                                 quote: str) -> None:
    assert not semantic.quote_backs(claim, quote, _real_evidence(settings))
