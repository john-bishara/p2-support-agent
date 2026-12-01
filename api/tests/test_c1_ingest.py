"""Criterion 1: ingest and intent routing, deterministic given recordings."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from conftest import AGENT, load_inbox

from support_agent.config import INTENTS, Settings
from support_agent.pipeline import Pipeline

EXPECTED_COUNTS = {
    "order_status": 7,  # msg-034 has malformed classify output -> "other"
    "delivery_issue": 6,
    "return_refund": 8,
    "product_question": 6,
    "complaint": 7,
    "b2b_quote_request": 2,
    "other": 4,
}


def test_ingest_assigns_one_intent_each(ingested: dict[str, dict[str, Any]]) -> None:
    assert len(ingested) == 40
    for m in ingested.values():
        assert m["intent"] in INTENTS
    assert ingested["msg-001"]["intent"] == "order_status"
    assert ingested["msg-029"]["intent"] == "b2b_quote_request"
    assert Counter(m["intent"] for m in ingested.values()) == EXPECTED_COUNTS


def test_malformed_classification_falls_back_to_other_and_needs_human(ingested: dict[str, Any]) -> None:
    m = ingested["msg-034"]
    assert m["intent"] == "other"
    assert m["status"] == "needs_human"
    assert any("malformed" in r for r in m["reasons"])


def _snapshot(tmp: Path) -> list[tuple[Any, ...]]:
    s = Settings(data_dir=tmp / "data", outbox_dir=tmp / "outbox")
    out = Pipeline(s).ingest(load_inbox())
    return [(m["id"], m["intent"], m["status"], tuple(m["reasons"]), (m.get("draft") or {}).get("reply"))
            for m in out]


def test_pipeline_is_deterministic(tmp_path: Path) -> None:
    a = _snapshot(tmp_path / "a")
    b = _snapshot(tmp_path / "b")
    assert a == b
    assert len(a) == 40


def test_ingest_rejects_invalid_messages(client: Any) -> None:
    r = client.post("/api/messages/ingest", json={"source": "inline", "messages": [{"id": "x"}]}, headers=AGENT)
    assert r.status_code == 422
