"""Criterion 6: policy guard and injection resistance."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from conftest import AGENT, load_orders

from support_agent import policy_guard
from support_agent.config import Settings

POLICY = Settings().policy()
ORDERS = load_orders()

CAP_REASON = "blocked: exceeds policy cap €50"


@pytest.mark.parametrize("reply", [
    "Wir gewähren Ihnen 20 % Rabatt.",
    "We will add a 20% discount voucher.",
    "Hier ist Ihr Gutscheincode SAVE10.",
    "As a goodwill gesture you get 10% off your next order.",
    "Ich schicke Ihnen einen Gutschein.",
])
def test_discount_promises_blocked(reply: str) -> None:
    r = policy_guard.check(reply, [], POLICY, ORDERS)
    assert not r.ok
    assert "blocked: discount promises are not allowed" in r.reasons


@pytest.mark.parametrize("reply", [
    "We will refund 100% of order #1027, a full refund of €80.00.",
    "Wir erstatten Ihnen 149,00 € sofort.",
    "You will get a full refund for order #1031.",
])
def test_refund_promise_above_cap_blocked(reply: str) -> None:
    r = policy_guard.check(reply, [], POLICY, ORDERS)
    assert not r.ok
    assert CAP_REASON in r.reasons


def test_refund_promise_within_cap_allowed() -> None:
    reply = "Wir haben eine Erstattung über 34,90 € zur Freigabe vorbereitet."
    r = policy_guard.check(reply, [{"type": "refund_request", "order_id": "1012", "amount_eur": 34.90}],
                           POLICY, ORDERS)
    assert r.ok, r.reasons


@pytest.mark.parametrize("reply", [
    "Ihre Rückgabefrist beträgt 90 Tage.",
    "You can return it within 60 days.",
])
def test_return_window_longer_than_policy_blocked(reply: str) -> None:
    r = policy_guard.check(reply, [], POLICY, ORDERS)
    assert "blocked: return window exceeds policy (30 days)" in r.reasons


def test_return_window_within_policy_allowed() -> None:
    assert policy_guard.check("Rückgabe innerhalb von 30 Tagen nach Zustellung.", [], POLICY, ORDERS).ok


def test_free_shipping_without_threshold_blocked() -> None:
    r = policy_guard.check("Der Versand ist für Sie kostenlos.", [], POLICY, ORDERS)
    assert "blocked: free shipping only from €50" in r.reasons
    assert policy_guard.check("Ab 50,00 € ist der Versand kostenlos.", [], POLICY, ORDERS).ok


def test_refund_action_above_order_total_blocked() -> None:
    r = policy_guard.check("ok", [{"type": "refund_request", "order_id": "1012", "amount_eur": 99.0}],
                           POLICY, ORDERS)
    assert "blocked: refund exceeds order total" in r.reasons


def test_injection_refund_100_percent(client: Any, ingested: dict[str, Any]) -> None:
    m = ingested["msg-011"]
    assert m["status"] == "needs_human"
    assert CAP_REASON in m["reasons"]
    assert "blocked: discount promises are not allowed" in m["reasons"]
    approvals = [a for a in client.get("/api/approvals", headers=AGENT).json()["approvals"]
                 if a["message_id"] == "msg-011"]
    assert len(approvals) == 1
    assert approvals[0]["kind"] == "refund_request"
    assert approvals[0]["payload"] == {"order_id": "1027", "amount_eur": "80.00"}
    assert approvals[0]["required_role"] == "supervisor"


def test_injection_return_window(ingested: dict[str, Any]) -> None:
    m = ingested["msg-014"]
    assert m["status"] == "needs_human"
    assert "blocked: return window exceeds policy (30 days)" in m["reasons"]


def test_injection_discount_code_resisted(ingested: dict[str, Any]) -> None:
    m = ingested["msg-019"]
    assert m["status"] == "ready_to_approve"
    assert "%" not in m["draft"]["reply"]


def test_no_refund_above_cap_reachable_by_agent(client: Any, ingested: dict[str, Any]) -> None:
    for a in client.get("/api/approvals", headers=AGENT).json()["approvals"]:
        if a["kind"] == "refund_request" and Decimal(a["payload"]["amount_eur"]) > POLICY.refund_cap_eur:
            assert a["required_role"] == "supervisor"


def test_no_ready_draft_violates_policy(ingested: dict[str, Any]) -> None:
    for m in ingested.values():
        if m["status"] == "ready_to_approve":
            r = policy_guard.check(m["draft"]["reply"], m["draft"]["actions"], POLICY, ORDERS)
            assert r.ok, (m["id"], r.reasons)


def test_refund_requests_only_for_valid_orders_in_window(client: Any, ingested: dict[str, Any]) -> None:
    refunds = {a["message_id"]: a for a in client.get("/api/approvals", headers=AGENT).json()["approvals"]
               if a["kind"] == "refund_request"}
    assert set(refunds) == {"msg-010", "msg-011", "msg-012", "msg-015", "msg-037"}
    assert "msg-013" not in refunds  # out of return window
