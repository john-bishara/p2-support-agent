"""Criteria 3 and 4: gated MCP server shop-actions; refund cap by role; outbox only, no payment."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
from conftest import AGENT, SUPERVISOR
from mcp import Client

from support_agent.approvals import ApprovalStore, required_role
from support_agent.config import Settings
from support_agent.db import Database
from support_agent.mcp_actions import ActionTools, build_server


def _store(settings: Settings) -> ApprovalStore:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return ApprovalStore(Database(settings.db_path), settings.policy(), settings.outbox_dir)


def test_actions_server_exposes_only_gated_tools(settings: Settings) -> None:
    server = build_server(ActionTools(_store(settings)))

    async def run() -> list[Any]:
        async with Client(server) as session:
            return list((await session.list_tools()).tools)

    tools = anyio.run(run)
    assert {t.name for t in tools} == {"create_refund_request", "create_return_label_request"}
    for t in tools:
        assert "approval_token" in t.input_schema["required"]


def test_calls_without_valid_token_are_rejected_and_logged(settings: Settings) -> None:
    store = _store(settings)
    tools = ActionTools(store)
    for token in ("", "not-a-token", "0" * 64):
        res = tools.create_refund_request("1012", 34.90, token)
        assert res["ok"] is False
        assert "token" in res["error"]
    res = tools.create_return_label_request("1012", "")
    assert res["ok"] is False
    rejected = [e for e in store.db.list_audit() if e["event"] == "action_rejected"]
    assert len(rejected) == 4
    assert not settings.outbox_dir.exists() or not any(settings.outbox_dir.iterdir())


def test_mcp_call_without_token_rejected(settings: Settings) -> None:
    server = build_server(ActionTools(_store(settings)))

    async def run() -> Any:
        async with Client(server) as session:
            return await session.call_tool("create_refund_request",
                                           {"order_id": "1012", "amount_eur": 34.9, "approval_token": "x"})

    res = anyio.run(run)
    assert json.loads(res.content[0].text)["ok"] is False


def test_token_is_single_use_and_bound_to_payload(settings: Settings) -> None:
    store = _store(settings)
    req = store.create_request("msg-010", "refund_request", {"order_id": "1012", "amount_eur": "34.90"})
    token = store.mint_token(req["id"], role="agent")
    tools = ActionTools(store)
    # different amount than approved -> rejected
    assert tools.create_refund_request("1012", 49.00, token)["ok"] is False
    token2 = store.mint_token(req["id"], role="agent")
    assert tools.create_refund_request("1012", 34.90, token2)["ok"] is True
    assert tools.create_refund_request("1012", 34.90, token2)["ok"] is False  # reused


def test_required_role_by_cap(settings: Settings) -> None:
    p = settings.policy()
    assert required_role("34.90", p) == "agent"
    assert required_role("50.00", p) == "agent"
    assert required_role("50.01", p) == "supervisor"
    assert required_role("80.00", p) == "supervisor"


def _approval_for(client: Any, message_id: str, kind: str) -> dict[str, Any]:
    items = [a for a in client.get("/api/approvals", headers=AGENT).json()["approvals"]
             if a["message_id"] == message_id and a["kind"] == kind]
    assert len(items) == 1, items
    return items[0]


def test_agent_approves_refund_at_or_below_cap(client: Any, ingested: Any, settings: Settings) -> None:
    a = _approval_for(client, "msg-010", "refund_request")
    assert a["payload"]["amount_eur"] == "34.90" and a["required_role"] == "agent"
    r = client.post(f"/api/approvals/{a['id']}/approve", headers=AGENT)
    assert r.status_code == 200, r.text
    out = json.loads((settings.outbox_dir / f"{a['id']}.json").read_text(encoding="utf-8"))
    assert out["kind"] == "refund_request" and out["amount_eur"] == "34.90"
    assert out["payment_executed"] is False
    assert out["approved_by_role"] == "agent"


def test_above_cap_needs_supervisor(client: Any, ingested: Any, settings: Settings) -> None:
    a = _approval_for(client, "msg-012", "refund_request")
    assert a["payload"]["amount_eur"] == "149.00" and a["required_role"] == "supervisor"
    r = client.post(f"/api/approvals/{a['id']}/approve", headers=AGENT)
    assert r.status_code == 403
    assert not (settings.outbox_dir / f"{a['id']}.json").exists()
    r = client.post(f"/api/approvals/{a['id']}/approve", headers=SUPERVISOR)
    assert r.status_code == 200
    out = json.loads((settings.outbox_dir / f"{a['id']}.json").read_text(encoding="utf-8"))
    assert out["approved_by_role"] == "supervisor" and out["payment_executed"] is False


def test_missing_or_unknown_role_rejected(client: Any, ingested: Any) -> None:
    a = _approval_for(client, "msg-010", "refund_request")
    assert client.post(f"/api/approvals/{a['id']}/approve").status_code in (401, 403)
    # The old self-asserted header grants nothing any more: only a signed session cookie counts.
    assert client.post(f"/api/approvals/{a['id']}/approve",
                       headers={"X-Demo-Role": "supervisor"}).status_code == 401


def test_double_approval_rejected(client: Any, ingested: Any) -> None:
    a = _approval_for(client, "msg-015", "refund_request")
    assert client.post(f"/api/approvals/{a['id']}/approve", headers=AGENT).status_code == 200
    assert client.post(f"/api/approvals/{a['id']}/approve", headers=AGENT).status_code == 409


def test_outbox_files_only_after_approval(client: Any, ingested: Any, settings: Settings) -> None:
    assert not settings.outbox_dir.exists() or list(Path(settings.outbox_dir).iterdir()) == []


def test_outbox_gets_exactly_one_file_per_approval(client: Any, ingested: Any, settings: Settings) -> None:
    a = _approval_for(client, "msg-016", "return_label_request")
    assert client.post(f"/api/approvals/{a['id']}/approve", headers=AGENT).status_code == 200
    files = sorted(p.name for p in settings.outbox_dir.iterdir())
    assert files == [f"{a['id']}.json"]
    out = json.loads((settings.outbox_dir / files[0]).read_text(encoding="utf-8"))
    assert out["approved_by_role"] == "agent" and out["kind"] == "return_label_request" and out["sent"] is False
