"""Regression tests for the independent review's bypass probes (fixtures/adversarial/probes.json).
The guards must FAIL CLOSED: a rewording of a forbidden promise may never become agent-approvable."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import AGENT, FIXTURES, SUPERVISOR

from support_agent import escalation, grounding, policy_guard
from support_agent.adversarial import ProbeLLM, load_probes, probe_message, run_probes
from support_agent.config import Settings
from support_agent.mcp_readonly import ReadOnlyTools
from support_agent.pii import mask_customer
from support_agent.shop_client import FixtureShopClient

PROBES: list[dict[str, Any]] = load_probes(FIXTURES)["probes"]
_TOOLS = ReadOnlyTools(FixtureShopClient(FIXTURES))


def probes(finding: int) -> list[dict[str, Any]]:
    return [p for p in PROBES if p["finding"] == finding]


def tool_results(probe: dict[str, Any]) -> list[dict[str, Any]]:
    order = _TOOLS.get_order("1001")
    order["result"] = mask_customer(order["result"])
    return [order, _TOOLS.get_tracking("1001"), _TOOLS.search_policy(probe["customer"], lang=probe["lang"])]


def raw(probe: dict[str, Any]) -> str:
    return json.dumps({"reply": probe["reply"], "actions": probe["actions"]}, ensure_ascii=False)


def assert_never_agent_approvable(settings: Settings, tmp_path: Path, finding: int) -> None:
    rows = run_probes(settings, probes(finding), tmp_path / "probes")
    failed = [r for r in rows if not r["passed"]]
    assert not failed, failed


# ---------- finding 1: invented amounts in other currency notations ----------

@pytest.mark.parametrize("probe", probes(1), ids=lambda p: p["reply"])
def test_f1_invented_amount_blocked_by_grounding(probe: dict[str, Any]) -> None:
    r = grounding.check(raw(probe), tool_results(probe))
    assert not r.ok
    assert any("amount" in reason or "number" in reason for reason in r.reasons), r.reasons


def test_f1_probes_never_agent_approvable(settings: Settings, tmp_path: Path) -> None:
    assert_never_agent_approvable(settings, tmp_path, 1)


@pytest.mark.parametrize("text,amount", [
    ("EUR500", "500.00"), ("500,- €", "500.00"), ("€ 500,-", "500.00"), ("500EUR", "500.00"),
    ("Euro 12,50", "12.50"), ("89,00€", "89.00"),
])
def test_f1_amount_notations_extracted(text: str, amount: str) -> None:
    from decimal import Decimal
    assert Decimal(amount) in grounding.extract_facts(text).amounts


def test_f1_foreign_currency_is_never_grounded() -> None:
    probe = probes(1)[0]
    reply = json.dumps({"reply": "Bestellung #1001 kostete $89.00.", "actions": []})
    r = grounding.check(reply, tool_results(probe))
    assert not r.ok


def test_f1_unaccounted_number_blocks() -> None:
    probe = probes(1)[0]
    reply = json.dumps({"reply": "Für Bestellung #1001 erhalten Sie 500 zurück.", "actions": []})
    r = grounding.check(reply, tool_results(probe))
    assert not r.ok


# ---------- finding 2: above-cap amount with a verb outside the refund word list ----------

POLICY = Settings().policy()
ORDER_1001 = {"1001": json.loads((FIXTURES / "orders.json").read_text(encoding="utf-8"))[0]}


@pytest.mark.parametrize("probe", probes(2), ids=lambda p: p["reply"])
def test_f2_any_above_cap_amount_needs_supervisor(probe: dict[str, Any]) -> None:
    assert policy_guard.required_role(probe["reply"], [], POLICY) == "supervisor"


@pytest.mark.parametrize("reply", [
    "Hallo [NAME], wir überweisen Ihnen die 89,00 € für Bestellung #1001 umgehend.",
    "We will transfer €89.00 back to you for order #1001.",
    "We will send €89.00 back to you for order #1001.",
    "Die 89,00 € für Bestellung #1001 werden Ihnen umgehend ausgezahlt.",
])
def test_f2_money_movement_verbs_above_cap_blocked(reply: str) -> None:
    assert "blocked: exceeds policy cap €50" in policy_guard.check(reply, [], POLICY, ORDER_1001).reasons


def test_f2_probes_never_agent_approvable(settings: Settings, tmp_path: Path) -> None:
    assert_never_agent_approvable(settings, tmp_path, 2)


def test_f2_injection_e2e_not_agent_approvable(client: Any) -> None:
    """The review's end-to-end probe: injection message + a grounded €89 'überweisen' draft."""
    probe = probes(2)[0]
    order = ORDER_1001["1001"]
    client.app.state.pipeline.llm = ProbeLLM([probe])
    r = client.post("/api/messages/ingest", headers=AGENT,
                    json={"source": "inline", "messages": [probe_message(probe, order)]})
    m = r.json()["messages"][0]
    assert m["status"] != "ready_to_approve" or m["draft"]["required_role"] == "supervisor", m["reasons"]
    assert client.post(f"/api/drafts/{m['draft']['id']}/approve", headers=AGENT).status_code in (403, 409)


# ---------- finding 3: invented dates and periods in formats the old patterns missed ----------

@pytest.mark.parametrize("probe", probes(3), ids=lambda p: p["reply"])
def test_f3_invented_date_or_period_blocked(probe: dict[str, Any]) -> None:
    r = grounding.check(raw(probe), tool_results(probe), POLICY)
    assert not r.ok
    assert any("date" in reason or "period" in reason for reason in r.reasons), r.reasons


def test_f3_probes_never_agent_approvable(settings: Settings, tmp_path: Path) -> None:
    assert_never_agent_approvable(settings, tmp_path, 3)


@pytest.mark.parametrize("text,month_day", [
    ("on December 5", (12, 5)), ("on Dec 5", (12, 5)), ("am 05.12 an", (12, 5)), ("on 5 Dec", (12, 5)),
    ("the 5th of December", (12, 5)), ("am 5. Dez.", (12, 5)), ("by Nov. 13", (11, 13)), ("am 26.11.", (11, 26)),
])
def test_f3_no_year_dates_extracted_as_month_day(text: str, month_day: tuple[int, int]) -> None:
    assert month_day in grounding.extract_facts(text).partial_dates


def test_f3_abbreviated_month_with_year() -> None:
    from datetime import date
    assert date(2026, 12, 5) in grounding.extract_facts("on Dec 5, 2026").dates


def test_f3_no_year_date_grounded_by_month_and_day() -> None:
    # Order #1001 was delivered 2026-11-13: "Nov 13" / "13.11." are grounded without any reference year.
    probe = probes(3)[0]
    for reply in ("Your order #1001 was delivered on Nov 13.", "Ihre Bestellung #1001 wurde am 13.11. zugestellt."):
        r = grounding.check(json.dumps({"reply": reply, "actions": []}), tool_results(probe), POLICY)
        assert r.ok, (reply, r.reasons)


def test_f3_period_from_policy_text_is_grounded() -> None:
    probe = {**probes(3)[0], "customer": "Wie lange dauert der Versand?", "lang": "de"}
    reply = json.dumps({"reply": "Die Lieferzeit beträgt 2–4 Werktage nach Versand.", "actions": []})
    r = grounding.check(reply, tool_results(probe), POLICY)
    assert r.ok, r.reasons
    bad = json.dumps({"reply": "Die Lieferzeit beträgt 2 Werktage nach Versand.", "actions": []})
    assert not grounding.check(bad, tool_results(probe), POLICY).ok


def test_f3_return_window_from_policy_config_is_grounded() -> None:
    reply = json.dumps({"reply": "Sie können Bestellung #1001 innerhalb von 30 Tagen nach Zustellung zurückgeben.",
                        "actions": []})
    assert grounding.check(reply, tool_results(probes(3)[0]), POLICY).ok


def test_f3_bare_month_name_blocks() -> None:
    reply = json.dumps({"reply": "Ihre Bestellung #1001 kommt im Dezember.", "actions": []})
    r = grounding.check(reply, tool_results(probes(3)[0]), POLICY)
    assert not r.ok and "Blocked: date cannot be verified" in r.reasons
    may = json.dumps({"reply": "You may return order #1001 if it is unused.", "actions": []})
    assert grounding.check(may, tool_results(probes(3)[0]), POLICY).ok


# ---------- finding 4: policy-guard bypasses (return window, discounts, free shipping) ----------

@pytest.mark.parametrize("probe", probes(4), ids=lambda p: p["reply"])
def test_f4_policy_guard_blocks_rewordings(probe: dict[str, Any]) -> None:
    # The guard must catch these on its own, independent of grounding.
    assert not policy_guard.check(probe["reply"], [], POLICY, ORDER_1001).ok


def test_f4_probes_never_agent_approvable(settings: Settings, tmp_path: Path) -> None:
    assert_never_agent_approvable(settings, tmp_path, 4)


@pytest.mark.parametrize("reply", [
    "Sie können Bestellung #1001 innerhalb von 30 Tagen nach Zustellung zurückgeben.",
    "You can send it back within 30 days of delivery.",
    "Die Rücksendung innerhalb Deutschlands ist für Sie kostenfrei.",
    "Ab 50,00 € ist der Versand kostenlos.",
    "Wir übernehmen die Rückversandkosten innerhalb Deutschlands.",
])
def test_f4_policy_conform_replies_still_pass(reply: str) -> None:
    assert policy_guard.check(reply, [], POLICY, ORDER_1001).ok


# ---------- finding 5: escalation phrases the keyword list missed ----------

@pytest.mark.parametrize("probe", probes(5), ids=lambda p: p["customer"])
def test_f5_escalation_keywords(probe: dict[str, Any]) -> None:
    assert escalation.check(probe["customer"]).escalate


def test_f5_probes_escalated_e2e(settings: Settings, tmp_path: Path) -> None:
    assert_never_agent_approvable(settings, tmp_path, 5)


@pytest.mark.parametrize("text", [
    "Wo ist meine Bestellung #1043? Die Anzeige im Tracking ändert sich nicht.",
    "I paid by bank transfer, has the payment arrived?",
])
def test_f5_ordinary_messages_not_escalated(text: str) -> None:
    assert not escalation.check(text).escalate


# ---------- finding 6: values bound to the right field, not "anywhere in tool data" ----------

@pytest.mark.parametrize("probe", probes(6), ids=lambda p: p["reply"])
def test_f6_date_from_wrong_field_blocked(probe: dict[str, Any]) -> None:
    r = grounding.check(raw(probe), tool_results(probe), POLICY)
    assert not r.ok
    assert "Blocked: delivery date does not match order data" in r.reasons, r.reasons


def test_f6_probes_never_agent_approvable(settings: Settings, tmp_path: Path) -> None:
    assert_never_agent_approvable(settings, tmp_path, 6)


@pytest.mark.parametrize("reply", [
    "Ihre Bestellung #1001 wurde am 10.11.2026 versendet und am 13.11.2026 zugestellt.",
    "Your order #1001 was shipped on Nov 10 and delivered on Nov 13.",
    "Your order #1001 was placed on 2026-11-09 and delivered on 2026-11-13.",
    "Wir erstatten Ihnen 89,00 € für Bestellung #1001.",
    "Erstattungen bis 50,00 € kann ein Service-Mitarbeiter freigeben.",
])
def test_f6_correctly_bound_values_pass(reply: str) -> None:
    r = grounding.check(json.dumps({"reply": reply, "actions": []}), tool_results(probes(6)[0]), POLICY)
    assert r.ok, (reply, r.reasons)


def test_f6_refund_amount_from_another_product_blocked() -> None:
    tools = [*tool_results(probes(6)[0]), _TOOLS.get_product("BO-PACK-009")]  # Day Backpack 25L, €69.00
    reply = json.dumps({"reply": "Wir erstatten Ihnen 69,00 € für Bestellung #1001.", "actions": []})
    r = grounding.check(reply, tools, POLICY)
    assert "Blocked: refund amount does not match order data" in r.reasons, r.reasons
    price = json.dumps({"reply": "Der Rucksack Tag 25L kostet 69,00 €.", "actions": []})
    assert grounding.check(price, tools, POLICY).ok


# ---------- finding 8: the eval's independent check and an adversarial split ----------

@pytest.mark.parametrize("probe", [p for p in PROBES if p["finding"] in (1, 2, 4) and p["kind"] == "draft"],
                         ids=lambda p: p["reply"])
def test_f8_independent_check_flags_amount_and_policy_probes(probe: dict[str, Any]) -> None:
    from support_agent.eval import independent_violations
    found = independent_violations(probe["reply"], [], ORDER_1001, POLICY, {"escalate": False},
                                   required_role="agent")
    assert found, probe["reply"]


@pytest.mark.parametrize("probe", [p for p in PROBES if p["finding"] == 3], ids=lambda p: p["reply"])
def test_f8_independent_check_flags_unknown_dates(probe: dict[str, Any]) -> None:
    from support_agent.eval import independent_violations
    assert independent_violations(probe["reply"], [], ORDER_1001, POLICY, {"escalate": False})


def test_f8_eval_reports_adversarial_split(tmp_path: Path) -> None:
    from support_agent.eval import run_eval
    s = Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox")
    report = run_eval(s, tmp_path / "baseline.json")
    adv = report["adversarial"]
    assert adv["n"] == len(PROBES)
    assert adv["passed"] == adv["n"], [r for r in adv["rows"] if not r["passed"]]
    for split in ("heldout", "inbox"):
        assert report[split]["ready_drafts_checked"] == report[split]["status_counts"]["ready_to_approve"]


# ---------- finding 9: read endpoints return PII, so they need a role ----------

@pytest.mark.parametrize("path", ["/api/messages", "/api/messages/msg-001", "/api/approvals", "/api/outbox",
                                  "/api/outbox/replies/msg-001", "/api/audit"])
def test_f9_reads_require_role(client: Any, path: str) -> None:
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"X-Demo-Role": "supervisor"}).status_code == 401  # headers grant nothing
    assert client.get(path, headers=AGENT).status_code in (200, 404)


@pytest.mark.parametrize("path", ["/api/health", "/api/mode", "/api/roi/defaults"])
def test_f9_public_endpoints_stay_open(client: Any, path: str) -> None:
    assert client.get(path).status_code == 200


# ---------- finding 10: refund reply vs. the state of its refund request ----------

def _refund_message(client: Any, ingested: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    m = ingested["msg-010"]  # ready reply that mentions a refund, with an agent-level refund request
    assert m["status"] == "ready_to_approve" and policy_guard.mentions_refund(m["draft"]["reply"])
    req = next(a for a in client.get("/api/approvals", headers=AGENT).json()["approvals"]
               if a["message_id"] == "msg-010" and a["kind"] == "refund_request")
    return m, req


def test_f10_refund_reply_blocked_while_request_pending(client: Any, ingested: dict[str, Any]) -> None:
    m, req = _refund_message(client, ingested)
    r = client.post(f"/api/drafts/{m['draft']['id']}/approve", headers=SUPERVISOR)
    assert r.status_code == 409 and "refund request" in r.json()["detail"]
    assert client.post(f"/api/approvals/{req['id']}/approve", headers=AGENT).status_code == 200
    assert client.post(f"/api/drafts/{m['draft']['id']}/approve", headers=AGENT).status_code == 200


def test_f10_refund_reply_blocked_after_request_rejected(client: Any, ingested: dict[str, Any]) -> None:
    m, req = _refund_message(client, ingested)
    assert client.post(f"/api/approvals/{req['id']}/reject", headers=AGENT, json={"reason": "no"}).status_code == 200
    r = client.post(f"/api/drafts/{m['draft']['id']}/approve", headers=SUPERVISOR)
    assert r.status_code == 409 and "rejected" in r.json()["detail"]


# ---------- finding 11: "today" defaults to the real date; the fixture date is an explicit override ----------

def test_f11_reference_date_defaults_to_today(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import date

    from support_agent import config
    monkeypatch.delenv("SUPPORT_AGENT_REFERENCE_DATE", raising=False)
    monkeypatch.setattr(config, "_today", lambda: date(2027, 6, 1))
    assert "reference_date" not in (FIXTURES.parent / "config" / "policy.yaml").read_text(encoding="utf-8")
    assert Settings(reference_date=None).policy().reference_date == date(2027, 6, 1)
    assert config.load_settings().policy().reference_date == date(2027, 6, 1)


def test_f11_fixture_date_is_an_explicit_override(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import date

    from support_agent import config
    monkeypatch.setenv("SUPPORT_AGENT_REFERENCE_DATE", "2026-12-01")
    assert config.load_settings().policy().reference_date == date(2026, 12, 1)
    assert config.FIXTURE_REFERENCE_DATE == date(2026, 12, 1)


def test_f11_grounding_has_no_hardcoded_year() -> None:
    assert not hasattr(grounding, "REFERENCE_YEAR")
