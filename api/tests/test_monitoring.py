"""Monitoring endpoint: recent runs from the audit log, role-gated, no message content."""

from __future__ import annotations

from typing import Any

from conftest import AGENT


def test_monitoring_requires_a_role(client: Any) -> None:
    assert client.get("/api/monitoring").status_code == 401


def test_monitoring_lists_runs_without_content(client: Any, ingested: Any) -> None:
    data = client.get("/api/monitoring", headers=AGENT).json()
    runs = data["runs"]
    assert len(runs) == 40
    statuses = {r["status"] for r in runs}
    assert statuses <= {"ready_to_approve", "needs_human", "escalated"}
    assert sum(r["status"] == "escalated" for r in runs) == 4
    first = runs[0]
    assert {"message_id", "channel", "processing_ms", "cost_usd", "first_reason", "ai_output"} <= set(first)
    blob = str(data)
    assert "@" not in blob and "Lena" not in blob and "Bestellung #1043" not in blob
    assert data["cost_note"].startswith("measured") and "replay time" in data["latency_note"]


def test_monitoring_counts_every_run(client: Any, ingested: Any) -> None:
    client.post("/api/messages/ingest", json={"source": "fixtures"}, headers=AGENT)
    runs = client.get("/api/monitoring", headers=AGENT).json()["runs"]
    assert len(runs) == 80  # every processing run is an event; the view shows the latest 500
