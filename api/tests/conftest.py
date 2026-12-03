from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

# The synthetic fixtures are dated around 2026-12-01: pin "today" for every test (and every subprocess a test
# starts), so the suite does not depend on the real date (review finding 11).
os.environ["SUPPORT_AGENT_REFERENCE_DATE"] = "2026-12-01"

from support_agent.auth import COOKIE_NAME, make_session
from support_agent.config import PROJECT_ROOT, Settings

TEST_SECRET = "test-session-secret"  # pragma: allowlist secret - fixed test value, not a real secret

FIXTURES = PROJECT_ROOT / "fixtures"


def load_inbox() -> list[dict[str, Any]]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((FIXTURES / "inbox").glob("msg-*.json"))]


def load_orders() -> dict[str, dict[str, Any]]:
    orders = json.loads((FIXTURES / "orders.json").read_text(encoding="utf-8"))
    return {o["order_id"]: o for o in orders}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox", session_secret=TEST_SECRET,
                    demo_logins=True,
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


def session_headers(user: str) -> dict[str, str]:
    """A signed session cookie for `user`, as the login endpoint would set it (long expiry for the tests)."""
    return {"Cookie": f"{COOKIE_NAME}={make_session(user, TEST_SECRET, ttl=10**8)}"}


AGENT = session_headers("agent")
SUPERVISOR = session_headers("supervisor")
