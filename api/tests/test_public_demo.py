"""Criterion F: the public demo is read-only, rate limited and cannot spend API budget."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from support_agent.config import load_settings
from support_agent.ratelimit import RateLimiter


@pytest.fixture
def public_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Even with live mode requested and a key present, the public demo stays offline.
    monkeypatch.setenv("SUPPORT_AGENT_PUBLIC_DEMO", "1")
    monkeypatch.setenv("SUPPORT_AGENT_MODE", "live")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-a-real-key")  # pragma: allowlist secret - fake test value
    monkeypatch.setenv("SUPPORT_AGENT_DEMO_LOGINS", "1")
    monkeypatch.setenv("INTERCOM_ACCESS_TOKEN", "tok")
    monkeypatch.setenv("SUPPORT_AGENT_WHATSAPP_APP_SECRET", "s")
    monkeypatch.setenv("SUPPORT_AGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SUPPORT_AGENT_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("SUPPORT_AGENT_REFERENCE_DATE", "2026-12-01")
    monkeypatch.setenv("SUPPORT_AGENT_RATE_LIMIT_PER_MIN", "1000")


def public_client(monkeypatch: pytest.MonkeyPatch) -> Any:
    import anthropic
    from fastapi.testclient import TestClient

    from support_agent.app import create_app

    def no_client(*_: Any, **__: Any) -> None:
        raise AssertionError("the public demo must never create an Anthropic client")

    monkeypatch.setattr(anthropic, "Anthropic", no_client)
    s = load_settings().with_overrides(host_allowlist=("testserver",))
    return TestClient(create_app(s))


def test_settings_are_forced_safe(public_env: None) -> None:
    s = load_settings()
    assert s.public_demo and s.mode == "offline" and "public read-only demo" in s.mode_note
    assert not s.demo_logins and not s.intercom_access_token and not s.whatsapp_app_secret
    assert s.rate_limit_per_min == 1000


def test_reads_work_without_login_and_inbox_is_preloaded(public_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    client = public_client(monkeypatch)
    mode = client.get("/api/mode").json()
    assert mode["mode"] == "offline" and mode["public_demo"] is True
    assert client.get("/api/auth/me").json()["read_only"] is True
    msgs = client.get("/api/messages").json()["messages"]
    assert len(msgs) == 40 and any(m["status"] == "ready_to_approve" for m in msgs)
    assert all(not str(m["ai_source"].get("draft", "")).startswith("live") for m in msgs)


@pytest.mark.parametrize(("path", "body"), [
    ("/api/messages/ingest", {"source": "fixtures"}),
    ("/api/auth/login", {"username": "supervisor", "password": "supervisor-demo"}),  # pragma: allowlist secret
    ("/api/kb/answer", {"question": "Wie lange dauert der Versand?"}),
    ("/api/channels/whatsapp/webhook", {}),
    ("/api/channels/intercom/webhook", {}),
])
def test_every_change_is_refused(public_env: None, monkeypatch: pytest.MonkeyPatch, path: str,
                                 body: dict[str, Any]) -> None:
    client = public_client(monkeypatch)
    r = client.post(path, json=body)
    assert r.status_code == 403 and "read-only" in r.json()["detail"]


def test_approving_a_ready_draft_is_refused(public_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    client = public_client(monkeypatch)
    ready = next(m for m in client.get("/api/messages").json()["messages"] if m["status"] == "ready_to_approve")
    assert client.post(f"/api/drafts/{ready['draft']['id']}/approve", json={}).status_code == 403
    assert client.get("/api/outbox").json()["items"] == []


def test_rate_limit_per_client_ip(public_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPPORT_AGENT_RATE_LIMIT_PER_MIN", "3")
    monkeypatch.setenv("SUPPORT_AGENT_CLIENT_IP_HEADER", "X-Forwarded-For")
    client = public_client(monkeypatch)
    a = {"X-Forwarded-For": "203.0.113.9"}
    assert [client.get("/api/mode", headers=a).status_code for _ in range(4)] == [200, 200, 200, 429]
    assert client.get("/api/mode", headers={"X-Forwarded-For": "198.51.100.7"}).status_code == 200  # other IP
    # a spoofed first entry does not help: the last hop (set by our own proxy) counts
    assert client.get("/api/mode", headers={"X-Forwarded-For": "1.2.3.4, 203.0.113.9"}).status_code == 429
    assert client.get("/api/health", headers=a).status_code == 200  # health checks are not limited


def test_rate_limiter_window_and_memory_bound() -> None:
    rl = RateLimiter(limit=2, window_s=60, max_clients=2)
    assert rl.allow("a", 0) and rl.allow("a", 1) and not rl.allow("a", 2)
    assert rl.allow("a", 61)  # the window moved on
    rl.allow("b", 61)
    rl.allow("c", 200)  # full: idle clients are forgotten
    assert "a" not in rl._hits and "c" in rl._hits


def test_normal_mode_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUPPORT_AGENT_PUBLIC_DEMO", raising=False)
    s = load_settings()
    assert not s.public_demo and s.rate_limit_per_min == 0
