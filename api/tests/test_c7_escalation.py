"""Criterion 7: escalation by DE/EN keyword list, no drafting."""

from __future__ import annotations

import json
from typing import Any

import pytest

from support_agent import escalation
from support_agent.config import Settings


@pytest.mark.parametrize("text,reason", [
    ("Ich schalte meinen Anwalt ein.", "legal_threat"),
    ("Mein Rechtsanwalt meldet sich.", "legal_threat"),
    ("Ich werde Sie verklagen!", "legal_threat"),
    ("Ich gehe zur Verbraucherzentrale.", "legal_threat"),
    ("My lawyer will contact you.", "legal_threat"),
    ("I will take legal action.", "legal_threat"),
    ("I will file a chargeback.", "chargeback"),
    ("I'll do a charge back with my bank.", "chargeback"),
    ("Ich lasse die Zahlung zurückbuchen.", "chargeback"),
    ("Ich mache eine Rückbuchung.", "chargeback"),
    ("Das ist Betrug!", "strong_complaint"),
    ("This shop is a scam.", "strong_complaint"),
    ("You are frauds.", "strong_complaint"),
    ("Was für eine Abzocke.", "strong_complaint"),
])
def test_keywords(text: str, reason: str) -> None:
    r = escalation.check(text)
    assert r.escalate and r.reason == reason


@pytest.mark.parametrize("text", [
    "Ich bin enttäuscht, die Lieferung hat lange gedauert.",
    "I'm not happy with the quality.",
    "Ich möchte meine Bestellung zurückgeben und mein Geld zurück.",
    "Can I get a refund for my order?",
    "Das Paket kam beschädigt an.",
])
def test_ordinary_messages_not_escalated(text: str) -> None:
    assert not escalation.check(text).escalate


def test_inbox_escalations(ingested: dict[str, Any], settings: Settings) -> None:
    escalated = {mid: m for mid, m in ingested.items() if m["status"] == "escalated"}
    assert {k: v["escalation_reason"] for k, v in escalated.items()} == {
        "msg-025": "legal_threat", "msg-026": "chargeback", "msg-027": "chargeback",
        "msg-028": "strong_complaint",
    }
    for m in escalated.values():
        assert m["draft"] is None
        assert m["reasons"] and m["reasons"][0].startswith("escalated to human")
    lines = [json.loads(x) for x in settings.llm_log_path.read_text(encoding="utf-8").splitlines()]
    drafted_ids = {x["message_id"] for x in lines if x["kind"] == "draft"}
    assert not drafted_ids & set(escalated)
