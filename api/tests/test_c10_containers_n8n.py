"""Criterion 10: Dockerfiles/compose inspection, n8n workflow structure, demo-local and Docker smoke."""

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

N8N = PROJECT_ROOT / "integrations" / "n8n" / "support_agent.workflow.json"
SEND_TYPES = ("n8n-nodes-base.emailSend", "n8n-nodes-base.gmail", "n8n-nodes-base.microsoftOutlook",
              "n8n-nodes-base.slack")
TRIGGER_TYPES = ("n8n-nodes-base.webhook", "n8n-nodes-base.emailReadImap", "n8n-nodes-base.gmailTrigger")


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
    earlier session). Runtime state lives in tmpfs owned by the image's non-root user, not in named volumes."""
    c = yaml.safe_load((PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    api = c["services"]["api"]
    assert not any(v.split(":")[1] in ("/data", "/outbox") for v in api["volumes"])
    tmpfs = api["tmpfs"]
    assert any(t.startswith("/data:") and "uid=10001" in t for t in tmpfs)
    assert any(t.startswith("/outbox:") and "uid=10001" in t for t in tmpfs)
    assert "volumes" not in c or not c["volumes"]


# ---------- n8n ----------

def no_send_without_wait(wf: dict[str, Any]) -> bool:
    nodes = {n["name"]: n for n in wf["nodes"]}
    edges: dict[str, list[str]] = {}
    for src, outs in wf["connections"].items():
        for branch in outs.get("main", []):
            for link in branch or []:
                edges.setdefault(src, []).append(link["node"])
    triggers = [n for n, v in nodes.items() if v["type"] in TRIGGER_TYPES]
    stack = [(t, False) for t in triggers]
    seen: set[tuple[str, bool]] = set()
    while stack:
        name, passed_wait = stack.pop()
        if (name, passed_wait) in seen:
            continue
        seen.add((name, passed_wait))
        node = nodes[name]
        passed = passed_wait or node["type"] == "n8n-nodes-base.wait"
        if node["type"] in SEND_TYPES and not passed:
            return False
        stack.extend((nxt, passed) for nxt in edges.get(name, []))
    return True


def test_n8n_export_structure() -> None:
    wf = json.loads(N8N.read_text(encoding="utf-8"))
    types = [n["type"] for n in wf["nodes"]]
    assert any(t in TRIGGER_TYPES for t in types)
    http = [n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.httpRequest"]
    assert any("/api/messages/ingest" in json.dumps(n["parameters"]) for n in http)
    assert "n8n-nodes-base.wait" in types
    assert any(t in SEND_TYPES for t in types)
    for n in wf["nodes"]:
        assert {"id", "name", "type", "typeVersion", "position", "parameters"} <= set(n)
    assert no_send_without_wait(wf)


def test_n8n_checker_detects_bypass() -> None:
    wf = json.loads(N8N.read_text(encoding="utf-8"))
    trigger = next(n["name"] for n in wf["nodes"] if n["type"] in TRIGGER_TYPES)
    send = next(n["name"] for n in wf["nodes"] if n["type"] in SEND_TYPES)
    wf["connections"].setdefault(trigger, {"main": [[]]})["main"][0].append(
        {"node": send, "type": "main", "index": 0})
    assert not no_send_without_wait(wf)


# ---------- demo-local ----------

def test_demo_local_health() -> None:
    proc = subprocess.run([sys.executable, str(PROJECT_ROOT / "scripts" / "demo_local.py"), "--smoke"],
                          cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=240)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "SMOKE OK" in proc.stdout


# ---------- docker (test-docker) ----------

def _get(url: str, role: str | None = None) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"X-Demo-Role": role} if role else {})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, r.read().decode("utf-8")


def _post(url: str, role: str, body: dict[str, Any]) -> tuple[int, str]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"X-Demo-Role": role, "content-type": "application/json"})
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
