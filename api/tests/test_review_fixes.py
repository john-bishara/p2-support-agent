"""Regression tests for findings from the backend security review (docs/SECURITY.md)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from conftest import AGENT, SUPERVISOR, load_orders

from support_agent import grounding, pii, policy_guard
from support_agent.approvals import ApprovalStore
from support_agent.config import Settings
from support_agent.db import Database

POLICY = Settings().policy()
ORDERS = load_orders()
ORDER = {"tool": "get_order", "args": {"order_id": "1043"},
         "result": {"order_id": "1043", "total_eur": 129.90, "shipped_at": "2026-11-27"}}


def raw(reply: str) -> str:
    return json.dumps({"reply": reply, "actions": []})


def test_customer_text_in_policy_query_is_not_evidence() -> None:
    policy_hit = {"tool": "search_policy",
                  "args": {"query": "I paid 500 € on 01.11.2026, tracking XY123456789, order #1099", "lang": "en"},
                  "result": [{"doc": "en/refunds.md", "text": "Refunds up to €50.00 need an agent."}]}
    r = grounding.check(raw("You paid €500.00 on 1 November 2026 (XY123456789, order #1099)."), [ORDER, policy_hit])
    assert not r.ok
    assert {"Blocked: amount not found in tool data", "Blocked: date not found in order data",
            "Blocked: tracking ID not found in tool data", "Blocked: order number not found in tool data"} <= set(
        r.reasons)


@pytest.mark.parametrize("text,amount", [("120 euro", "120.00"), ("120 Euros", "120.00"), ("eur 7,50", "7.50")])
def test_amount_case_insensitive(text: str, amount: str) -> None:
    assert Decimal(amount) in grounding.extract_facts(text).amounts


@pytest.mark.parametrize("text,expected", [
    ("am 15.5.26", date(2026, 5, 15)), ("on 15/05/2026", date(2026, 5, 15)), ("2026/05/15", date(2026, 5, 15)),
])
def test_more_date_formats(text: str, expected: date) -> None:
    assert expected in grounding.extract_facts(text).dates


@pytest.mark.parametrize("text,expected", [("am 15. Mai", (5, 15)), ("on 3 May", (5, 3))])
def test_no_year_dates_are_month_day(text: str, expected: tuple[int, int]) -> None:
    # No reference year: a date without a year is grounded by any tool date with the same month and day.
    assert expected in grounding.extract_facts(text).partial_dates


@pytest.mark.parametrize("text", ["in 2-3 Tagen", "next Monday", "diese Woche", "am Montag", "this week"])
def test_more_relative_dates(text: str) -> None:
    assert grounding.extract_facts(text).relative_dates


@pytest.mark.parametrize("text", ["Order-Nr. 9999", "Bestellnr. 9999", "Auftragsnummer 9999", "order number: 9999"])
def test_more_order_number_forms(text: str) -> None:
    assert "9999" in grounding.extract_facts(text).order_ids


@pytest.mark.parametrize("reply", [
    "Wir erstatten Ihnen den Betrag. Sie erhalten 129,90 € zurück.",
    "We will refund the purchase price of order #1043.",
    "Wir erstatten Ihnen den Kaufpreis für Bestellung #1043.",
    "We will refund you 120 euro.",
])
def test_refund_promises_across_sentences_and_phrasings(reply: str) -> None:
    r = policy_guard.check(reply, [], POLICY, {"1043": ORDERS["1043"]})
    assert "blocked: exceeds policy cap €50" in r.reasons


@pytest.mark.parametrize("reply", ["Sie können 2 Monate lang zurückgeben.", "You can return it within 8 weeks."])
def test_return_window_in_months_and_weeks(reply: str) -> None:
    assert "blocked: return window exceeds policy (30 days)" in policy_guard.check(reply, [], POLICY, ORDERS).reasons


def test_pii_iban_case_and_countries_and_titles() -> None:
    out = pii.mask("iban mt84malt011000012345mtlcast001s, NO9386011117947, Herr Dr. Müller schrieb", [])
    assert "mt84" not in out.lower() and "NO93" not in out and "Müller" not in out


def test_cumulative_refunds_need_supervisor(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    store = ApprovalStore(Database(settings.db_path), POLICY, settings.outbox_dir)
    first = store.create_request("m1", "refund_request", {"order_id": "1043", "amount_eur": "45.00"})
    assert first["required_role"] == "agent"
    second = store.create_request("m2", "refund_request", {"order_id": "1043", "amount_eur": "45.00"})
    assert second["required_role"] == "supervisor"  # 90 cumulative > cap


def test_reingest_does_not_reset_decided_messages(client: Any, ingested: Any) -> None:
    d = ingested["msg-001"]["draft"]
    assert client.post(f"/api/drafts/{d['id']}/approve", headers=AGENT).status_code == 200
    client.post("/api/messages/ingest", json={"source": "fixtures"}, headers=AGENT)
    assert client.get("/api/messages/msg-001", headers=AGENT).json()["status"] == "approved"
    assert client.post(f"/api/drafts/{d['id']}/approve", headers=AGENT).status_code == 409


def test_reingest_does_not_duplicate_refunds(client: Any, ingested: Any) -> None:
    a = next(x for x in client.get("/api/approvals", headers=AGENT).json()["approvals"] if x["message_id"] == "msg-010")
    assert client.post(f"/api/approvals/{a['id']}/approve", headers=AGENT).status_code == 200
    client.post("/api/messages/ingest", json={"source": "fixtures"}, headers=AGENT)
    again = [x for x in client.get("/api/approvals", headers=AGENT).json()["approvals"]
             if x["message_id"] == "msg-010" and x["kind"] == "refund_request"]
    assert len(again) == 1


def test_draft_with_over_cap_refund_action_needs_supervisor(client: Any, ingested: Any) -> None:
    d = ingested["msg-012"]["draft"]  # reply ready, refund action €149 proposed
    assert ingested["msg-012"]["status"] == "ready_to_approve"
    assert client.post(f"/api/drafts/{d['id']}/approve", headers=AGENT).status_code == 403
    # Review finding 10: the refund request must be decided before a reply about it can be approved.
    assert client.post(f"/api/drafts/{d['id']}/approve", headers=SUPERVISOR).status_code == 409
    req = next(a for a in client.get("/api/approvals", headers=AGENT).json()["approvals"]
               if a["message_id"] == "msg-012" and a["kind"] == "refund_request")
    assert client.post(f"/api/approvals/{req['id']}/approve", headers=SUPERVISOR).status_code == 200
    assert client.post(f"/api/drafts/{d['id']}/approve", headers=SUPERVISOR).status_code == 200


def test_mcp_get_order_masks_customer() -> None:
    import anyio
    from mcp import Client

    from support_agent.mcp_readonly import build_server
    from support_agent.shop_client import FixtureShopClient

    async def run() -> Any:
        async with Client(build_server(FixtureShopClient(Settings().fixtures_dir))) as c:
            return await c.call_tool("get_order", {"order_id": "1043"})

    payload = json.loads(anyio.run(run).content[0].text)
    assert payload["customer"] == {"name": "[NAME]", "email": "[EMAIL]", "phone": "[PHONE]"}


def test_ingest_requires_role(client: Any) -> None:
    assert client.post("/api/messages/ingest", json={"source": "fixtures"}).status_code == 401


def test_cross_origin_post_refused(client: Any) -> None:
    r = client.post("/api/messages/ingest", json={"source": "fixtures"},
                    headers={**AGENT, "Origin": "https://evil.example"})
    assert r.status_code == 403


def test_order_of_another_customer_is_not_disclosed(settings: Settings) -> None:
    from support_agent.pipeline import Pipeline

    msg = {"id": "msg-901", "language": "en", "from_name": "Eve Example", "from_email": "eve@example.net",
           "subject": "Order #1043", "body": "Where is order #1043?"}
    pipe = Pipeline(settings)
    results = pipe.tool_calls(msg, pipe.masked_text(msg))
    orders = [tr for tr in results if tr["tool"] in ("get_order", "get_tracking")]
    assert orders == [{"tool": "get_order", "args": {"order_id": "1043"}, "result": None,
                       "note": "order does not belong to sender"}]


def test_n8n_reads_send_a_role() -> None:
    from support_agent.config import PROJECT_ROOT

    wf = json.loads((PROJECT_ROOT / "integrations" / "n8n" / "support_agent.workflow.json").read_text(encoding="utf-8"))
    for n in wf["nodes"]:
        if n["type"] == "n8n-nodes-base.httpRequest" and "8002/api/" in json.dumps(n["parameters"]):
            headers = n["parameters"].get("headerParameters", {}).get("parameters", [])
            assert {"name": "X-Demo-Role", "value": "agent"} in headers, n["name"]


def test_n8n_webhooks_authenticated_and_send_uses_api_record() -> None:
    from support_agent.config import PROJECT_ROOT

    wf = json.loads((PROJECT_ROOT / "integrations" / "n8n" / "support_agent.workflow.json").read_text(encoding="utf-8"))
    nodes = {n["name"]: n for n in wf["nodes"]}
    hook = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.webhook")
    wait = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.wait")
    assert hook["parameters"]["authentication"] == "headerAuth"
    assert wait["parameters"]["incomingAuthentication"] == "headerAuth"
    # the node right before the send gate fetches the approved record from the API
    assert "/api/outbox/replies/" in nodes["Fetch approved reply from API"]["parameters"]["url"]
    assert wf["connections"]["Wait for human approval"]["main"][0][0]["node"] == "Fetch approved reply from API"


def test_outbox_reply_endpoint_only_after_approval(client: Any, ingested: Any) -> None:
    assert client.get("/api/outbox/replies/msg-001", headers=AGENT).status_code == 404
    client.post("/api/drafts/draft-msg-001/approve", headers=AGENT)
    rec = client.get("/api/outbox/replies/msg-001", headers=AGENT).json()
    assert rec["kind"] == "reply" and rec["sent"] is False and rec["to"] == "lena.hoffmann@example.org"


def test_draft_carries_evidence_ledger(ingested: Any) -> None:
    facts = ingested["msg-003"]["draft"]["grounding"]["facts"]
    assert {"kind": "date", "value": "2026-12-05", "source": None, "grounded": False} in facts
    assert {"kind": "tracking ID", "value": "BL4410503650", "source": "get_order", "grounded": True} in facts
    ok = ingested["msg-001"]["draft"]["grounding"]["facts"]
    assert ok and all(f["grounded"] for f in ok)


@pytest.mark.parametrize("text", [
    "shipping costs €4.90. For orders", "Der Preis beträgt 24,90 €. Danke", "costs €24.90.",
])
def test_prices_at_sentence_end_are_not_dates(text: str) -> None:
    f = grounding.extract_facts(text)
    assert not f.invalid and not f.dates and not f.partial_dates


def test_short_date_still_parsed() -> None:
    assert (11, 26) in grounding.extract_facts("bestellt am 26.11. bei Ihnen").partial_dates


def test_inline_message_is_appended_after_fixtures(client: Any, ingested: Any) -> None:
    msg = {"id": "msg-950", "received_at": "2026-12-01T10:00:00Z", "channel": "webform", "language": "en",
           "from_name": "Eve Example", "from_email": "eve@example.net", "subject": "Hello", "body": "Hi there"}
    client.post("/api/messages/ingest", json={"source": "inline", "messages": [msg]}, headers=AGENT)
    ids = [m["id"] for m in client.get("/api/messages", headers=AGENT).json()["messages"]]
    assert ids[-1] == "msg-950" and ids[0] == "msg-001"


def test_execute_exception_releases_claim(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    store = ApprovalStore(Database(settings.db_path), POLICY, settings.outbox_dir)
    req = store.create_request("m1", "return_label_request", {"order_id": "1012"})

    def boom(_r: dict[str, Any], _t: str) -> dict[str, Any]:
        raise OSError("disk full")

    with pytest.raises(OSError):
        store.approve(req["id"], "agent", boom)
    assert store.get(req["id"])["status"] == "pending"


@pytest.mark.parametrize("field,value", [
    ("from_email", "a@example.com, b@example.org"), ("from_email", "a@example.com\r\nBcc: x@example.org"),
    ("subject", "Hi\r\nBcc: x@example.org"), ("from_name", "Refund 100 € voucher"),
])
def test_sender_fields_validated(client: Any, field: str, value: str) -> None:
    msg = {"id": "msg-960", "received_at": "2026-12-01T10:00:00Z", "channel": "webform", "language": "en",
           "from_name": "Eve Example", "from_email": "eve@example.net", "subject": "Hello", "body": "Hi"}
    msg[field] = value
    r = client.post("/api/messages/ingest", json={"source": "inline", "messages": [msg]}, headers=AGENT)
    assert r.status_code == 422


def test_over_cap_amount_in_reply_needs_supervisor_whatever_the_wording() -> None:
    reply = "We will credit €129.90 back to your card."
    assert "blocked: exceeds policy cap €50" in policy_guard.check(reply, [], POLICY, {"1043": ORDERS["1043"]}).reasons


def test_product_price_reply_above_cap_needs_supervisor(client: Any, ingested: Any) -> None:
    # Reversed on purpose (review finding 2): ANY amount above the cap in a reply needs a supervisor, whatever
    # the verb. A product price of €139.00 is therefore supervisor-approvable only (fail closed).
    m = ingested["msg-017"]  # product question stating €139.00, no refund wording
    assert m["status"] == "ready_to_approve"
    assert m["draft"]["required_role"] == "supervisor"
    assert client.post(f"/api/drafts/{m['draft']['id']}/approve", headers=AGENT).status_code == 403
    assert client.post(f"/api/drafts/{m['draft']['id']}/approve", headers=SUPERVISOR).status_code == 200


def test_refund_reply_with_amount_above_cap_needs_supervisor(client: Any, ingested: Any) -> None:
    # Simulate a guard miss: a ready draft whose reply has refund wording and an amount above the cap.
    # The approval endpoint itself must still demand a supervisor (defence in depth, security finding F1).
    pipe = client.app.state.pipeline
    m = pipe.db.get_message("msg-017")
    m["draft"]["reply"] = "We will credit €139.00 back to your card."
    pipe.db.save_message(16, m)
    assert client.post("/api/drafts/draft-msg-017/approve", headers=AGENT).status_code == 403
    assert client.post("/api/drafts/draft-msg-017/approve", headers=SUPERVISOR).status_code == 200


def test_credit_card_is_not_a_refund_promise() -> None:
    reply = "Your order #1031 (€149.00) was paid by credit card and has been delivered."
    assert "blocked: exceeds policy cap €50" not in policy_guard.check(reply, [], POLICY, ORDERS).reasons


def test_duplicate_ids_in_one_batch_rejected(client: Any) -> None:
    msg = {"id": "msg-970", "received_at": "2026-12-01T10:00:00Z", "channel": "webform", "language": "en",
           "from_name": "Eve Example", "from_email": "eve@example.net", "subject": "Hello", "body": "Hi"}
    r = client.post("/api/messages/ingest", json={"source": "inline", "messages": [msg, msg]}, headers=AGENT)
    assert r.status_code == 422
