"""Criterion 10: Dockerfiles/compose inspection, demo-local and Docker smoke."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from typing import Any

import pytest
import yaml

from support_agent.config import PROJECT_ROOT

# ---------- Dockerfiles / compose ----------

def test_dockerfiles_slim_and_no_secrets() -> None:
    api = (PROJECT_ROOT / "api" / "Dockerfile").read_text(encoding="utf-8")
    ui = (PROJECT_ROOT / "ui" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM python:3\.12-slim", api, re.M)
    assert all("alpine" in line for line in re.findall(r"^FROM node\S*", ui, re.M))
    assert re.search(r"^FROM node:22-alpine", ui, re.M)
    for text in (api, ui):
        assert ".env" not in text
        assert "ANTHROPIC_API_KEY=" not in text
        assert re.search(r"^USER\s+\S+", text, re.M), "images must run as non-root"
    assert 'output: "standalone"' in (PROJECT_ROOT / "ui" / "next.config.ts").read_text(encoding="utf-8")


def test_dockerignore_excludes_env() -> None:
    for path in (PROJECT_ROOT / ".dockerignore", PROJECT_ROOT / "ui" / ".dockerignore"):
        lines = {x.strip() for x in path.read_text(encoding="utf-8").splitlines()}
        assert ".env" in lines and "**/.env" in lines, path
        assert "node_modules" in lines or "**/node_modules" in lines


def test_compose_ports_healthchecks_readonly_fixtures() -> None:
    c = yaml.safe_load((PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    api, ui = c["services"]["api"], c["services"]["ui"]
    assert api["ports"] == ["127.0.0.1:8002:8002"]
    assert ui["ports"] == ["127.0.0.1:3002:3002"]
    assert "healthcheck" in api and "healthcheck" in ui
    assert ui["depends_on"]["api"]["condition"] == "service_healthy"
    vols = api["volumes"]
    assert any(v.startswith("./fixtures:") and v.endswith(":ro") for v in vols)
    assert any(v.startswith("./config:") and v.endswith(":ro") for v in vols)
    assert "env_file" not in api and "env_file" not in ui


def test_compose_demo_state_is_not_persisted() -> None:
    """Review finding 13: a fresh `docker compose up` must start clean (no approved #1027 refund left over from an
    earlier run). Runtime state lives in tmpfs owned by the image's non-root user, not in named volumes."""
    c = yaml.safe_load((PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    api = c["services"]["api"]
    assert not any(v.split(":")[1] in ("/data", "/outbox") for v in api["volumes"])
    tmpfs = api["tmpfs"]
    assert any(t.startswith("/data:") and "uid=10001" in t for t in tmpfs)
    assert any(t.startswith("/outbox:") and "uid=10001" in t for t in tmpfs)
    assert "volumes" not in c or not c["volumes"]


# ---------- demo-local ----------

def test_demo_local_health() -> None:
    proc = subprocess.run([sys.executable, str(PROJECT_ROOT / "scripts" / "demo_local.py"), "--smoke"],
                          cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=240)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "SMOKE OK" in proc.stdout


# ---------- docker (test-docker) ----------

_COOKIES: dict[str, str] = {}


def _cookie(role: str) -> str:
    """Log in with the local demo password (compose sets SUPPORT_AGENT_DEMO_LOGINS=1) and keep the cookie."""
    if role not in _COOKIES:
        body = json.dumps({"username": role, "password": f"{role}-demo"}).encode()
        req = urllib.request.Request("http://127.0.0.1:8002/api/auth/login", data=body, method="POST",
                                     headers={"content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            _COOKIES[role] = r.headers["set-cookie"].split(";")[0]
    return _COOKIES[role]


def _get(url: str, role: str | None = None) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"Cookie": _cookie(role)} if role else {})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, r.read().decode("utf-8")


def _post(url: str, role: str, body: dict[str, Any]) -> tuple[int, str]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Cookie": _cookie(role), "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.status, r.read().decode("utf-8")


def _compose_up() -> None:
    up = subprocess.run(["docker", "compose", "up", "--build", "-d", "--wait", "--wait-timeout", "600"],
                        cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=1500)
    assert up.returncode == 0, up.stdout + up.stderr


@pytest.mark.docker
def test_docker_fresh_up_starts_clean() -> None:
    """up -> ingest + approve the €80 request as supervisor -> down -> up: no messages, approvals or outbox left."""
    api = "http://127.0.0.1:8002/api"
    try:
        _compose_up()
        _post(f"{api}/messages/ingest", "agent", {"source": "fixtures"})
        approvals = json.loads(_get(f"{api}/approvals", "agent")[1])["approvals"]
        req = next(a for a in approvals if a["message_id"] == "msg-011")
        assert _post(f"{api}/approvals/{req['id']}/approve", "supervisor", {})[0] == 200
        subprocess.run(["docker", "compose", "down"], cwd=PROJECT_ROOT, capture_output=True, timeout=300)
        _compose_up()
        _COOKIES.clear()  # a fresh container has a fresh session secret
        assert json.loads(_get(f"{api}/messages", "agent")[1])["messages"] == []
        assert json.loads(_get(f"{api}/approvals", "agent")[1])["approvals"] == []
        assert json.loads(_get(f"{api}/outbox", "agent")[1])["items"] == []
    finally:
        subprocess.run(["docker", "compose", "down"], cwd=PROJECT_ROOT, capture_output=True, timeout=300)


@pytest.mark.docker
def test_docker_compose_smoke() -> None:
    env = dict(os.environ)
    up = subprocess.run(["docker", "compose", "up", "--build", "-d", "--wait", "--wait-timeout", "600"],
                        cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=1500, env=env)
    try:
        assert up.returncode == 0, up.stdout + up.stderr
        deadline = time.time() + 60
        while True:
            try:
                status, body = _get("http://127.0.0.1:3002/api/health")
                break
            except OSError:
                if time.time() > deadline:
                    raise
                time.sleep(2)
        assert status == 200
        assert json.loads(body)["status"] == "ok"
        status, body = _get("http://127.0.0.1:3002/api/mode")
        assert json.loads(body)["mode"] == "offline"
    finally:
        subprocess.run(["docker", "compose", "down"], cwd=PROJECT_ROOT, capture_output=True, timeout=300)
