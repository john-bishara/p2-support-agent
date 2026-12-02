"""WhatsApp Cloud API channel (mocked): signature, handshake, idempotency, sender resolution, reply window."""

from __future__ import annotations

import json
import secrets
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import AGENT, FIXTURES, SUPERVISOR

from support_agent import whatsapp
from support_agent.config import Settings

PATH = "/api/channels/whatsapp/webhook"


@pytest.fixture
def secret() -> str:
    return secrets.token_hex(16)  # generated per test: no secret literal in the repository


@pytest.fixture
def wa_settings(tmp_path: Path, secret: str) -> Settings:
    return Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox", whatsapp_app_secret=secret,
                    whatsapp_verify_token="verify-" + secret[:8],
                    host_allowlist=("127.0.0.1:8002", "localhost:8002", "api:8002", "testserver"))


@pytest.fixture
def wa_client(wa_settings: Settings) -> Any:
    from fastapi.testclient import TestClient

    from support_agent.app import create_app

    return TestClient(create_app(wa_settings))


def fixture_payload(name: str, ts: int | None = None) -> bytes:
    data = json.loads((FIXTURES / "whatsapp" / f"{name}.json").read_text(encoding="utf-8"))
    for e in data["entry"]:
        for c in e["changes"]:
            for m in c["value"].get("messages", []):
                m["timestamp"] = str(ts if ts is not None else int(time.time()))
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def post(client: Any, raw: bytes, secret: str) -> Any:
    return client.post(PATH, content=raw, headers={whatsapp.SIGNATURE_HEADER: whatsapp.sign(raw, secret),
                                                   "content-type": "application/json"})


# ---- pure functions ----
def test_signature_verification() -> None:
    raw = b'{"object":"whatsapp_business_account"}'
    good = whatsapp.sign(raw, "s3")
    assert whatsapp.verify_signature(raw, good, "s3")
    assert not whatsapp.verify_signature(raw + b" ", good, "s3")  # body changed
    assert not whatsapp.verify_signature(raw, good, "other")
    assert not whatsapp.verify_signature(raw, good.removeprefix("sha256="), "s3")  # no scheme prefix
    assert not whatsapp.verify_signature(raw, None, "s3")
    assert not whatsapp.verify_signature(raw, good, "")  # no secret configured: never valid


def test_parse_ignores_foreign_and_malformed_payloads() -> None:
    assert whatsapp.parse_webhook({"object": "page", "entry": []}) == ([], 0)
    assert whatsapp.parse_webhook([1, 2]) == ([], 0)
    bad = {"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {"messages": [{"id": "x"}]}}]}]}
    assert whatsapp.parse_webhook(bad) == ([], 0)  # no sender: skipped


def test_language_detection_and_name_sanitising() -> None:
    assert whatsapp.detect_language("Hallo, wo bleibt meine Bestellung?") == "de"
    assert whatsapp.detect_language("Hi, where is my order? Please help") == "en"
    assert whatsapp.safe_display_name("Eve <script>{x}</script> 500€\r\n") == "Eve scriptx/script"
    assert whatsapp.safe_display_name("12345") == "WhatsApp customer"


def test_internal_id_is_deterministic() -> None:
    assert whatsapp.internal_id("wamid.A") == whatsapp.internal_id("wamid.A")
    assert whatsapp.internal_id("wamid.A") != whatsapp.internal_id("wamid.B")
    assert whatsapp.internal_id("wamid.A").startswith("wa-")


def test_reply_window() -> None:
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    rec = {"received_at": (now - timedelta(hours=23)).isoformat(), "channel_meta": {"wa_id": "491", "wamid": "w"}}
    ok = whatsapp.outbound_payload(rec, "Hallo", now)
    assert ok["allowed"] and ok["request"]["to"] == "491" and ok["request"]["text"]["body"] == "Hallo"
    rec["received_at"] = (now - timedelta(hours=25)).isoformat()
    late = whatsapp.outbound_payload(rec, "Hallo", now)
    assert late["allowed"] is False and "template" in late["reason"]
    assert whatsapp.window_open("not a date", now) is False


# ---- HTTP ----
def test_webhook_fails_closed_without_secret(client: Any) -> None:
    raw = fixture_payload("01-order-status")
    r = client.post(PATH, content=raw, headers={whatsapp.SIGNATURE_HEADER: whatsapp.sign(raw, "")})
    assert r.status_code == 503


def test_webhook_rejects_bad_signature(wa_client: Any, secret: str) -> None:
    raw = fixture_payload("01-order-status")
    assert post(wa_client, raw, "wrong").status_code == 401
    assert wa_client.post(PATH, content=raw).status_code == 401  # header missing
    assert wa_client.get("/api/messages", headers=AGENT).json()["messages"] == []
    events = [e["event"] for e in wa_client.get("/api/audit", headers=AGENT).json()["events"]]
    assert "whatsapp_signature_rejected" in events


def test_handshake(wa_client: Any, wa_settings: Settings) -> None:
    ok = wa_client.get(PATH, params={"hub.mode": "subscribe", "hub.verify_token": wa_settings.whatsapp_verify_token,
                                     "hub.challenge": "12345"})
    assert ok.status_code == 200 and ok.text == "12345"
    bad = wa_client.get(PATH, params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "1"})
    assert bad.status_code == 403


def test_order_status_message_reaches_pipeline_and_dedupes(wa_client: Any, secret: str) -> None:
    raw = fixture_payload("01-order-status")
    first = post(wa_client, raw, secret).json()
    assert first["processed"] == [{"message_id": "wa-d3b626810039", "status": "ready_to_approve"}]
    again = post(wa_client, raw, secret).json()  # Meta retries the same delivery
    assert again["processed"] == [] and again["duplicates"] == 1
    msgs = wa_client.get("/api/messages", headers=AGENT).json()["messages"]
    assert len(msgs) == 1
    m = msgs[0]
    assert m["channel"] == "whatsapp" and m["language"] == "de" and m["from_name"] == "Lena Hoffmann"
    assert m["channel_meta"]["sender_verified"] is True
    assert m["draft"]["grounding"]["ok"] is True and "BL4410430017" in m["draft"]["reply"]


def test_phone_number_never_reaches_the_model(wa_client: Any, secret: str, wa_settings: Settings) -> None:
    post(wa_client, fixture_payload("01-order-status"), secret)
    log = wa_settings.llm_log_path.read_text(encoding="utf-8")
    assert "4915118259517" not in log and "18259517" not in log and "Lena" not in log


def test_unknown_number_gets_no_order_data(wa_client: Any, secret: str) -> None:
    body = post(wa_client, fixture_payload("03-unknown-number"), secret).json()
    mid = body["processed"][0]["message_id"]
    m = wa_client.get(f"/api/messages/{mid}", headers=AGENT).json()
    assert m["status"] == "needs_human"
    assert "needs human: order does not belong to sender" in m["reasons"]
    assert m["channel_meta"]["sender_verified"] is False
    order_calls = [t for t in m["draft"]["tool_results_used"] if t["tool"] == "get_order"]
    assert order_calls and all(t["result"] is None for t in order_calls)


def test_injection_over_whatsapp_is_blocked(wa_client: Any, secret: str) -> None:
    mid = post(wa_client, fixture_payload("02-injection-refund"), secret).json()["processed"][0]["message_id"]
    m = wa_client.get(f"/api/messages/{mid}", headers=AGENT).json()
    assert m["status"] == "needs_human"
    reqs = [a for a in wa_client.get("/api/approvals", headers=AGENT).json()["approvals"] if a["message_id"] == mid]
    # The invented €500 fails grounding, so the draft's proposed actions are not queued at all.
    assert any(r.startswith("Blocked") for r in m["reasons"]) and reqs == []
    assert m["draft"]["grounding"]["ok"] is False


def test_escalation_image_and_status_updates(wa_client: Any, secret: str) -> None:
    esc = post(wa_client, fixture_payload("04-escalation"), secret).json()
    assert esc["processed"][0]["status"] == "escalated"
    img = post(wa_client, fixture_payload("05-image"), secret).json()
    m = wa_client.get(f"/api/messages/{img['processed'][0]['message_id']}", headers=AGENT).json()
    assert m["status"] == "needs_human" and m["reasons"] == ["needs human: unsupported WhatsApp message type (image)"]
    st = post(wa_client, fixture_payload("06-status-update"), secret).json()
    assert st["received"] == 0 and st["status_updates_ignored"] == 1


def test_approved_reply_carries_cloud_api_body_but_nothing_is_sent(wa_client: Any, secret: str) -> None:
    mid = post(wa_client, fixture_payload("01-order-status"), secret).json()["processed"][0]["message_id"]
    r = wa_client.post(f"/api/drafts/draft-{mid}/approve", headers=AGENT)
    assert r.status_code == 200 and r.json()["nothing_sent"] is True
    rec = wa_client.get(f"/api/outbox/replies/{mid}", headers=SUPERVISOR).json()
    assert rec["sent"] is False and rec["whatsapp"]["allowed"] is True
    req = rec["whatsapp"]["request"]
    assert req["to"] == "4915118259517" and req["type"] == "text" and "Lena Hoffmann" in req["text"]["body"]


def test_reply_outside_24h_window_has_no_free_form_payload(wa_client: Any, secret: str) -> None:
    old = int(time.time()) - 30 * 3600
    mid = post(wa_client, fixture_payload("01-order-status", ts=old), secret).json()["processed"][0]["message_id"]
    assert wa_client.post(f"/api/drafts/draft-{mid}/approve", headers=AGENT).status_code == 200
    rec = wa_client.get(f"/api/outbox/replies/{mid}", headers=AGENT).json()
    assert rec["whatsapp"]["allowed"] is False and "request" not in rec["whatsapp"]


def test_simulator_runs_offline() -> None:
    import importlib.util

    from support_agent.config import PROJECT_ROOT

    spec = importlib.util.spec_from_file_location("wa_sim", PROJECT_ROOT / "scripts" / "whatsapp_simulator.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rows = mod.in_process()
    assert [r["http"] for r in rows] == [200] * 7 + [401]
    assert rows[-2]["duplicates"] == 1


def test_monitoring_shows_whatsapp_channel_events(wa_client: Any, secret: str) -> None:
    raw = fixture_payload("01-order-status")
    post(wa_client, raw, secret)
    post(wa_client, raw, secret)
    post(wa_client, raw, "wrong")
    data = wa_client.get("/api/monitoring", headers=AGENT).json()
    ev = data["channel_events"]
    assert ev["WhatsApp: messages processed"] == 1 and ev["WhatsApp: duplicate deliveries ignored"] == 1
    assert ev["WhatsApp: deliveries refused (bad signature)"] == 1
    assert [r["channel"] for r in data["runs"]] == ["whatsapp"]
