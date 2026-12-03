"""Criterion D, the hand-written piece: the Intercom webhook receiver (intercom_webhook.handle).

These tests FAIL until John writes the receiver. They carry the `handwritten` marker, which .claude/checks.json and
CI exclude for now. Once they pass: remove `and not handwritten` from .claude/checks.json and the CI workflow.
    uv run --project api python -m pytest api/tests/test_intercom_webhook.py -m handwritten
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

import pytest
from conftest import AGENT, FIXTURES, TEST_SECRET

from support_agent import intercom
from support_agent.config import Settings

pytestmark = pytest.mark.handwritten

PATH = "/api/channels/intercom/webhook"


@pytest.fixture
def secret() -> str:
    return secrets.token_hex(16)  # generated per test: no secret literal in the repository


@pytest.fixture
def client(tmp_path: Path, secret: str) -> Any:
    from fastapi.testclient import TestClient

    from support_agent.app import create_app

    s = Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox", session_secret=TEST_SECRET,
                 demo_logins=True, intercom_client_secret=secret, host_allowlist=("testserver",))
    return TestClient(create_app(s))


def payload(**changes: Any) -> bytes:
    data = json.loads((FIXTURES / "intercom" / "conversation_user_created.json").read_text(encoding="utf-8"))
    data.update(changes)
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def post(client: Any, raw: bytes, signature: str | None) -> Any:
    headers = {"content-type": "application/json"}
    if signature is not None:
        headers[intercom.SIGNATURE_HEADER] = signature
    return client.post(PATH, content=raw, headers=headers)


def events(client: Any, name: str) -> list[dict[str, Any]]:
    return [e["detail"] for e in client.get("/api/audit", headers=AGENT).json()["events"] if e["event"] == name]


def messages(client: Any) -> list[dict[str, Any]]:
    return list(client.get("/api/messages", headers=AGENT).json()["messages"])


@pytest.mark.parametrize("sig", [None, "", "sha1=", "sha1=" + "0" * 40, "sha256=abc"])
def test_bad_signature_is_refused_and_nothing_stored(client: Any, secret: str, sig: str | None) -> None:
    r = post(client, payload(), sig)
    assert r.status_code == 401
    assert messages(client) == []
    assert events(client, "intercom_signature_rejected")


def test_signature_from_another_secret_is_refused(client: Any) -> None:
    raw = payload()
    assert post(client, raw, intercom.sign(raw, "not-the-secret")).status_code == 401


def test_signature_is_over_the_raw_body(client: Any, secret: str) -> None:
    raw = payload()
    tampered = raw.replace(b"1001", b"1002")
    assert post(client, tampered, intercom.sign(raw, secret)).status_code == 401


def test_valid_conversation_is_stored_and_run_through_the_pipeline(client: Any, secret: str) -> None:
    raw = payload()
    r = post(client, raw, intercom.sign(raw, secret))
    assert r.status_code == 200, r.text
    assert r.json()["message_id"] == "ic-215471234567"
    m = client.get("/api/messages/ic-215471234567", headers=AGENT).json()
    assert m["channel"] == "intercom"
    assert m["channel_meta"] == {"channel": "intercom", "conversation_id": "215471234567", "sender_verified": False}
    assert m["from_email"] == "anna.schneider@example.org" and m["from_name"] == "Anna Schneider"
    assert m["body"].startswith("Hallo, wo ist meine Bestellung 1001?") and "<p>" not in m["body"]
    assert "Danke, Anna" in m["body"]
    assert m["language"] == "de"
    assert m["received_at"].endswith("Z")
    assert m["status"] in ("ready_to_approve", "needs_human", "escalated")  # the pipeline decided


def test_html_entities_are_unescaped(client: Any, secret: str) -> None:
    data = json.loads(payload())
    data["data"]["item"]["source"]["body"] = "<p>Fish &amp; chips &lt;3</p>"
    raw = json.dumps(data).encode("utf-8")
    assert post(client, raw, intercom.sign(raw, secret)).status_code == 200
    assert client.get("/api/messages/ic-215471234567", headers=AGENT).json()["body"] == "Fish & chips <3"


def test_duplicate_delivery_is_processed_once(client: Any, secret: str) -> None:
    raw = payload()
    assert post(client, raw, intercom.sign(raw, secret)).status_code == 200
    again = post(client, raw, intercom.sign(raw, secret))
    assert again.status_code == 200 and again.json() == {"duplicate": True}
    assert len(messages(client)) == 1


def test_other_topics_are_acknowledged_and_ignored(client: Any, secret: str) -> None:
    raw = payload(topic="ping")
    r = post(client, raw, intercom.sign(raw, secret))
    assert r.status_code == 200 and r.json() == {"ignored": "ping"}
    assert messages(client) == []


def test_invalid_json_with_a_valid_signature(client: Any, secret: str) -> None:
    raw = b"not json"
    assert post(client, raw, intercom.sign(raw, secret)).status_code == 400


def test_the_webhook_is_logged_without_personal_data(client: Any, secret: str) -> None:
    raw = payload()
    post(client, raw, intercom.sign(raw, secret))
    logged = events(client, "intercom_webhook")
    assert logged and logged[-1]["conversation_id"] == "215471234567"
    assert logged[-1]["message_id"] == "ic-215471234567" and "status" in logged[-1]
    text = json.dumps(logged)
    assert "anna" not in text.lower() and "Bestellung" not in text
