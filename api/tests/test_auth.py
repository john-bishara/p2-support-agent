"""Criterion E: a real login replaces the self-asserted X-Demo-Role header."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from conftest import AGENT, TEST_SECRET

from support_agent import auth
from support_agent.config import Settings


def test_password_hash_roundtrip_and_salting() -> None:
    h = auth.hash_password("correct horse battery")
    assert h.startswith("scrypt$") and auth.verify_password("correct horse battery", h)
    assert not auth.verify_password("wrong", h)
    assert auth.hash_password("same") != auth.hash_password("same")  # random salt
    assert not auth.verify_password("x", "not-a-hash") and not auth.verify_password("x", "md5$aa$bb")


def test_session_cookie_is_signed_and_expires() -> None:
    now = 1_000_000.0
    token = auth.make_session("supervisor", "s3cret", now=now)
    assert auth.read_session(token, "s3cret", now=now + 60) == "supervisor"
    assert auth.read_session(token, "other-secret", now=now) is None  # wrong key
    assert auth.read_session(token, "s3cret", now=now + auth.SESSION_SECONDS + 1) is None  # expired
    payload, sig = token.split(".")
    forged = auth._b64(b'{"u": "supervisor", "exp": 9999999999}')
    assert auth.read_session(f"{forged}.{sig}", "s3cret", now=now) is None  # payload changed, signature not
    assert auth.read_session(auth.make_session("admin", "s3cret", now=now), "s3cret", now=now) is None
    for junk in ("", "abc", "a.b.c", f"{payload}.", None):
        assert auth.read_session(junk, "s3cret", now=now) is None


@pytest.fixture
def real_client(tmp_path: Path) -> Any:
    """An app with real password hashes (no demo logins)."""
    from fastapi.testclient import TestClient

    from support_agent.app import create_app

    s = Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox", session_secret=TEST_SECRET,
                 agent_password_hash=auth.hash_password("agent-pass-123"),
                 supervisor_password_hash=auth.hash_password("super-pass-456"),
                 host_allowlist=("127.0.0.1:8002", "localhost:8002", "api:8002", "testserver"))
    return TestClient(create_app(s))


def login(client: Any, user: str, password: str) -> Any:
    return client.post("/api/auth/login", json={"username": user, "password": password})


def test_login_sets_httponly_strict_cookie_and_me_works(real_client: Any) -> None:
    r = login(real_client, "supervisor", "super-pass-456")
    assert r.status_code == 200 and r.json() == {"user": "supervisor", "role": "supervisor"}
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "max-age=28800" in cookie
    assert real_client.get("/api/auth/me").json()["role"] == "supervisor"
    real_client.post("/api/auth/logout")
    assert real_client.get("/api/auth/me").status_code == 401


def test_wrong_password_and_unknown_user_are_refused(real_client: Any) -> None:
    assert login(real_client, "supervisor", "agent-pass-123").status_code == 401
    assert login(real_client, "admin", "x").status_code == 422
    assert login(real_client, "supervisor", "agent-demo").status_code == 401  # demo passwords off by default
    assert real_client.get("/api/auth/me").status_code == 401


def test_failed_logins_are_throttled(real_client: Any) -> None:
    for _ in range(5):
        assert login(real_client, "supervisor", "guess").status_code == 401
    assert login(real_client, "supervisor", "super-pass-456").status_code == 429


def test_agent_user_cannot_approve_a_supervisor_item(real_client: Any) -> None:
    assert login(real_client, "agent", "agent-pass-123").status_code == 200
    real_client.post("/api/messages/ingest", json={"source": "fixtures"})
    above_cap = next(a for a in real_client.get("/api/approvals").json()["approvals"]
                     if a["required_role"] == "supervisor")
    r = real_client.post(f"/api/approvals/{above_cap['id']}/approve")
    assert r.status_code == 403
    assert real_client.post("/api/drafts/draft-msg-017/approve").status_code == 403  # reply above the cap
    login(real_client, "supervisor", "super-pass-456")
    assert real_client.post(f"/api/approvals/{above_cap['id']}/approve").status_code == 200


def test_header_and_forged_or_expired_cookies_grant_nothing(client: Any, ingested: Any) -> None:
    approval = next(a for a in client.get("/api/approvals", headers=AGENT).json()["approvals"]
                    if a["required_role"] == "supervisor")
    url = f"/api/approvals/{approval['id']}/approve"
    assert client.post(url, headers={"X-Demo-Role": "supervisor"}).status_code == 401
    forged = auth.make_session("supervisor", "attacker-secret", ttl=3600)
    assert client.post(url, headers={"Cookie": f"{auth.COOKIE_NAME}={forged}"}).status_code == 401
    expired = auth.make_session("supervisor", TEST_SECRET, now=time.time() - 10 * auth.SESSION_SECONDS)
    assert client.post(url, headers={"Cookie": f"{auth.COOKIE_NAME}={expired}"}).status_code == 401


def test_demo_logins_only_when_enabled(client: Any) -> None:
    assert client.get("/api/mode").json()["demo_logins"] is True
    assert login(client, "agent", "agent-demo").status_code == 200


def test_non_ascii_cookie_is_refused_not_an_error() -> None:
    good = auth.make_session("agent", TEST_SECRET)
    payload, sig = good.split(".")
    assert auth.read_session(f"{payload}.{sig[:-1]}é", TEST_SECRET) is None
    assert auth.read_session(f"é{payload}.{sig}", TEST_SECRET) is None


def test_throttle_counts_attempts_before_checking_and_is_thread_safe() -> None:
    import threading

    throttle = auth.LoginThrottle(limit=5, window=900)
    allowed: list[bool] = []
    threads = [threading.Thread(target=lambda: allowed.append(throttle.try_attempt("supervisor"))) for _ in range(20)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert allowed.count(True) == 5  # never more than the limit, however many guesses arrive at once
    assert not throttle.try_attempt("supervisor")
    assert throttle.try_attempt("agent")  # per user


def test_a_correct_password_clears_the_count() -> None:
    throttle = auth.LoginThrottle(limit=2, window=900)
    assert throttle.try_attempt("agent", 0) and throttle.try_attempt("agent", 1)
    throttle.succeeded("agent")
    assert throttle.try_attempt("agent", 2)
