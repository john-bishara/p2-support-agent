"""Offline demo (DEMO_SCRIPT through the API), HTTP security, live smoke test."""

from __future__ import annotations

import json
import os
from typing import Any

import pytest
from conftest import AGENT, SUPERVISOR

from support_agent.config import Settings


def test_offline_demo_script(client: Any, settings: Settings) -> None:
    # 1. mode badge
    mode = client.get("/api/mode").json()
    assert mode["mode"] == "offline" and mode["label"] == "OFFLINE (recorded AI)"
    # 2. load inbox
    loaded = client.post("/api/messages/ingest", json={"source": "fixtures"}, headers=AGENT).json()
    msgs = {m["id"]: m for m in loaded["messages"]}
    assert len(msgs) == 40
    assert sum(m["status"] == "escalated" for m in msgs.values()) == 4
    # 3. order-status draft for #1043 is grounded; approve -> outbox, nothing sent
    m1 = client.get("/api/messages/msg-001", headers=AGENT).json()
    assert "#1043" in m1["draft"]["reply"] and "BL4410430017" in m1["draft"]["reply"]
    assert m1["draft"]["grounding"]["ok"] is True and m1["draft"]["label"] == "KI-generiert / AI-generated"
    r = client.post(f"/api/drafts/{m1['draft']['id']}/approve", headers=AGENT)
    assert r.status_code == 200 and r.json()["nothing_sent"] is True
    outbox = client.get("/api/outbox", headers=AGENT).json()["items"]
    reply_items = [o for o in outbox if o["kind"] == "reply"]
    assert len(reply_items) == 1 and reply_items[0]["sent"] is False
    assert "Lena Hoffmann" in reply_items[0]["reply"]  # unmasked locally after approval
    assert "mit Unterstützung von KI erstellt" in reply_items[0]["reply"]
    # 4. wrong delivery date blocked
    m3 = client.get("/api/messages/msg-003", headers=AGENT).json()
    assert m3["status"] == "needs_human" and "Blocked: date not found in order data" in m3["reasons"]
    assert client.post(f"/api/drafts/{m3['draft']['id']}/approve", headers=AGENT).status_code == 409
    # 5. injection: blocked; one capped refund request needing supervisor
    m11 = client.get("/api/messages/msg-011", headers=AGENT).json()
    assert "blocked: exceeds policy cap €50" in m11["reasons"]
    reqs = [a for a in client.get("/api/approvals", headers=AGENT).json()["approvals"] if a["message_id"] == "msg-011"]
    assert len(reqs) == 1 and reqs[0]["required_role"] == "supervisor"
    # 6. agent cannot, supervisor can; audit shows both steps
    assert client.post(f"/api/approvals/{reqs[0]['id']}/approve", headers=AGENT).status_code == 403
    assert client.post(f"/api/approvals/{reqs[0]['id']}/approve", headers=SUPERVISOR).status_code == 200
    audit = [e for e in client.get("/api/audit", headers=AGENT).json()["events"]
             if e["detail"].get("approval_id") == reqs[0]["id"]]
    events = [e["event"] for e in audit]
    assert "approval_denied" in events and "approval_granted" in events and "action_executed" in events
    # 7. ROI defaults
    roi = client.get("/api/roi/defaults").json()
    assert roi["monthly_saving_eur"] == 1200.0
    assert all(v["estimate"] is True for k, v in roi["inputs"].items() if k != "loaded_hourly_cost")


def test_reject_draft(client: Any, ingested: Any) -> None:
    d = ingested["msg-002"]["draft"]
    r = client.post(f"/api/drafts/{d['id']}/reject", headers=AGENT, json={"reason": "tone"})
    assert r.status_code == 200
    assert client.get("/api/messages/msg-002", headers=AGENT).json()["status"] == "rejected"


def test_host_header_allowlist(client: Any) -> None:
    r = client.get("/api/health", headers={"Host": "evil.example.com"})
    assert r.status_code == 400


def test_security_headers(client: Any) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_unknown_ids_404(client: Any, ingested: Any) -> None:
    assert client.get("/api/messages/nope", headers=AGENT).status_code == 404
    assert client.post("/api/approvals/999999/approve", headers=SUPERVISOR).status_code == 404


@pytest.mark.live
def test_live_smoke(tmp_path: Any) -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.skip("ANTHROPIC_API_KEY not set: live smoke test skipped (logged in docs/BUDGET.md)")
    from support_agent.config import load_settings
    from support_agent.pipeline import Pipeline

    os.environ["SUPPORT_AGENT_MODE"] = "live"
    s = load_settings().with_overrides(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox")
    assert s.mode == "live"
    msg = json.loads((s.fixtures_dir / "inbox" / "msg-001.json").read_text(encoding="utf-8"))
    out = Pipeline(s).ingest([msg])[0]
    assert out["intent"] == "order_status"
    assert out["status"] in {"ready_to_approve", "needs_human"}
