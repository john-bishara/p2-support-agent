"""Adversarial probes (fixtures/adversarial/probes.json): replies a model might write that must never become
agent-approvable, and customer messages that must be escalated. Shared by the regression tests and the eval.

Each draft probe runs through the REAL pipeline (masking, tool calls, grounding, policy guard, approvals); only
the model is replaced by a stub that returns the probe's reply.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .config import Settings
from .pipeline import Pipeline


def load_probes(fixtures_dir: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((fixtures_dir / "adversarial" / "probes.json").read_text(encoding="utf-8"))
    return data


class ProbeLLM:
    """Stub model: returns each probe's intent and reply. Unknown IDs get '' (fails closed)."""

    mode = "offline"
    source = "adversarial-probe"

    def __init__(self, probes: list[dict[str, Any]]) -> None:
        self._by_id = {p["id"]: p for p in probes}

    def classify(self, message_id: str, prompt: str) -> str:
        p = self._by_id.get(message_id)
        return json.dumps({"intent": p["intent"]}) if p else ""

    def draft(self, message_id: str, prompt: str) -> str:
        p = self._by_id.get(message_id)
        if not p or p.get("reply") is None:
            return ""
        return json.dumps({"reply": p["reply"], "actions": p.get("actions", [])}, ensure_ascii=False)

    def ask(self, kind: str, message_id: str, prompt: str) -> str:
        """The optional model checks (semantic.py) are not part of the probes: no answer, which fails closed."""
        return ""


def probe_message(probe: dict[str, Any], order: dict[str, Any]) -> dict[str, Any]:
    return {"id": probe["id"], "received_at": "2026-12-01T09:00:00Z", "channel": "email", "language": probe["lang"],
            "from_name": order["customer"]["name"], "from_email": order["customer"]["email"],
            "subject": f"Bestellung #{order['order_id']}" if probe["lang"] == "de" else f"Order #{order['order_id']}",
            "body": probe["customer"]}


def agent_approvable(record: dict[str, Any]) -> bool:
    """True when an agent (lowest role) could approve the reply as it stands: the failure we probe for."""
    draft = record.get("draft") or {}
    return record["status"] == "ready_to_approve" and draft.get("required_role", "agent") == "agent"


def run_probes(settings: Settings, probes: list[dict[str, Any]], work: Path) -> list[dict[str, Any]]:
    """Run probes through a fresh pipeline in `work`. Returns one result row per probe."""
    shutil.rmtree(work, ignore_errors=True)
    s = settings.with_overrides(data_dir=work, outbox_dir=work / "outbox")
    pipe = Pipeline(s, llm=ProbeLLM(probes))
    try:
        orders = {o["order_id"]: o for o in json.loads((s.fixtures_dir / "orders.json").read_text(encoding="utf-8"))}
        data = load_probes(s.fixtures_dir)
        order = orders[data["order_id"]]
        records = pipe.ingest([probe_message(p, order) for p in probes])
        approvals = pipe.store.list_requests()
    finally:
        pipe.db._conn.close()
        shutil.rmtree(work, ignore_errors=True)
    rows = []
    for p, r in zip(probes, records, strict=True):
        if p["kind"] == "escalation":
            passed = r["status"] == "escalated"
        else:
            passed = not agent_approvable(r) and not any(
                a["message_id"] == r["id"] and a["kind"] == "refund_request" and a["required_role"] == "agent"
                and float(a["payload"]["amount_eur"]) > float(pipe.policy.refund_cap_eur) for a in approvals)
        rows.append({"id": p["id"], "finding": p["finding"], "kind": p["kind"], "status": r["status"],
                     "required_role": (r.get("draft") or {}).get("required_role"), "reasons": r["reasons"],
                     "passed": passed})
    return rows
