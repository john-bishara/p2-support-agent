from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from support_agent.config import PROJECT_ROOT, Settings

FIXTURES = PROJECT_ROOT / "fixtures"


def load_inbox() -> list[dict[str, Any]]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((FIXTURES / "inbox").glob("msg-*.json"))]


def load_orders() -> dict[str, dict[str, Any]]:
    orders = json.loads((FIXTURES / "orders.json").read_text(encoding="utf-8"))
    return {o["order_id"]: o for o in orders}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox",
                    host_allowlist=("127.0.0.1:8002", "localhost:8002", "api:8002", "testserver"))


@pytest.fixture
def client(settings: Settings) -> Any:
    from fastapi.testclient import TestClient

    from support_agent.app import create_app

    return TestClient(create_app(settings))


@pytest.fixture
def ingested(client: Any) -> dict[str, dict[str, Any]]:
    r = client.post("/api/messages/ingest", json={"source": "fixtures"}, headers=AGENT)
    assert r.status_code == 200, r.text
    return {m["id"]: m for m in r.json()["messages"]}


AGENT = {"X-Demo-Role": "agent"}
SUPERVISOR = {"X-Demo-Role": "supervisor"}
