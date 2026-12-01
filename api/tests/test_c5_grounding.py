"""Criterion 5: deterministic grounding check that fails closed."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from support_agent import grounding

ORDER_RESULT = {
    "tool": "get_order",
    "args": {"order_id": "1043"},
    "result": {"order_id": "1043", "total_eur": 129.90, "tracking_id": "BL4410430017",
               "shipped_at": "2026-11-27", "estimated_delivery": "2026-12-03", "delivered_at": None,
               "items": [{"sku": "BO-TENT-002", "unit_price_eur": 129.90, "qty": 1}]},
}
POLICY_RESULT = {
    "tool": "search_policy",
    "args": {"query": "versand", "lang": "de"},
    "result": [{"doc": "de/versand.md", "text": "Der Versand kostet 4,90 €. Ab 50,00 € ist der Versand kostenlos."}],
}
TOOLS = [ORDER_RESULT, POLICY_RESULT]


def raw(reply: str, actions: list[dict[str, Any]] | None = None) -> str:
    return json.dumps({"reply": reply, "actions": actions or []}, ensure_ascii=False)


def test_extract_facts_de_en_formats() -> None:
    f = grounding.extract_facts(
        "Bestellung #1043, Bestellnummer 1044 und order 1045 / order no. 1046. Betrag 129,90 € oder €80.00 "
        "oder EUR 4.90 oder 1.234,50 €. Am 03.12.2026, am 3. Dezember 2026, on 2 December 2026, "
        "on December 4, 2026, 2026-12-05. Sendung BL4410430017."
    )
    assert f.order_ids == {"1043", "1044", "1045", "1046"}
    assert f.amounts == {Decimal("129.90"), Decimal("80.00"), Decimal("4.90"), Decimal("1234.50")}
    assert f.dates == {date(2026, 12, 3), date(2026, 12, 2), date(2026, 12, 4), date(2026, 12, 5)}
    assert f.tracking_ids == {"BL4410430017"}


def test_grounded_draft_passes() -> None:
    r = grounding.check(raw("Ihre Bestellung #1043 wurde am 27.11.2026 versendet (BL4410430017), Zustellung "
                            "am 03.12.2026. Gesamtbetrag 129,90 €, Versand sonst 4,90 €."), TOOLS)
    assert r.ok, r.reasons
    assert r.draft is not None and r.draft["reply"].startswith("Ihre")


def test_hallucinated_delivery_date_is_blocked() -> None:
    r = grounding.check(raw("Ihre Bestellung #1043 kommt voraussichtlich am 05.12.2026."), TOOLS)
    assert not r.ok
    assert "Blocked: date not found in order data" in r.reasons


@pytest.mark.parametrize("reply,reason", [
    ("Erstattung über 99,00 € für #1043.", "Blocked: amount not found in tool data"),
    ("Your order #1099 has shipped.", "Blocked: order number not found in tool data"),
    ("Tracking BL0000000001 for #1043.", "Blocked: tracking ID not found in tool data"),
    ("Ihr Paket kommt morgen.", "Blocked: relative date cannot be verified"),
    ("Your parcel arrives tomorrow.", "Blocked: relative date cannot be verified"),
])
def test_ungrounded_values_blocked(reply: str, reason: str) -> None:
    r = grounding.check(raw(reply), TOOLS)
    assert not r.ok
    assert reason in r.reasons


def test_action_amount_must_be_grounded() -> None:
    r = grounding.check(raw("ok", [{"type": "refund_request", "order_id": "1043", "amount_eur": 99.0}]), TOOLS)
    assert not r.ok


@pytest.mark.parametrize("bad", [
    "", "null", "[]", "42", "not json at all", '{"reply": 5, "actions": []}', '{"actions": []}',
    '{"reply": "x", "actions": "refund"}', '{"reply": "x", "actions": [{"type": "pay_out"}]}',
    '{"reply": "Hallo, Ihre Bestellung #1043 wurde', "Sure! Here is the reply: {reply: 'hi'}",
])
def test_malformed_output_fails_closed(bad: str) -> None:
    r = grounding.check(bad, TOOLS)
    assert not r.ok
    assert any("malformed" in x for x in r.reasons)


def test_pipeline_blocks_hallucinated_and_malformed(ingested: dict[str, Any]) -> None:
    m3 = ingested["msg-003"]
    assert m3["status"] == "needs_human"
    assert "Blocked: date not found in order data" in m3["reasons"]
    m35 = ingested["msg-035"]
    assert m35["status"] == "needs_human"
    assert any("malformed" in x for x in m35["reasons"])
    ok = ingested["msg-001"]
    assert ok["status"] == "ready_to_approve"
    assert ok["draft"]["grounding"]["ok"] is True
