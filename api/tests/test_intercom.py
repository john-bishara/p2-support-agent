"""Criterion D (the part built now): the Intercom client writes an approved reply back as an internal note, handles
401 / 429 / 5xx / timeouts, and shows a failed write-back as a visible state. Runs against the local simulator."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import AGENT, TEST_SECRET, load_inbox

from support_agent import intercom, policy_guard
from support_agent.config import Settings


def make_client(sim: intercom.SimulatedIntercom, token: str = "sim-token", attempts: int = 4,
                sleeps: list[float] | None = None) -> intercom.IntercomClient:
    log = sleeps if sleeps is not None else []
    return intercom.IntercomClient(token, "991267696", transport=sim.transport(), max_attempts=attempts,
                                   sleep=log.append)


# ---- client ----
def test_note_request_shape() -> None:
    sim = intercom.SimulatedIntercom()
    result = make_client(sim).add_note("215471234567", "Hallo Anna,\n\nIhr Paket kommt <morgen> & heil an.")
    assert result.attempts == 1 and result.note_id == "note-1"
    note = sim.notes[0]
    assert note["conversation_id"] == "215471234567"
    assert note["message_type"] == "note" and note["type"] == "admin" and note["admin_id"] == "991267696"
    assert note["body"] == "<p>Hallo Anna,</p><p>Ihr Paket kommt &lt;morgen&gt; &amp; heil an.</p>"  # escaped


def test_headers_carry_token_and_api_version() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    c = intercom.IntercomClient("tok", "1", transport=httpx.MockTransport(handler), sleep=lambda _: None)
    c.add_note("42", "hi")
    assert seen[0].headers["Authorization"] == "Bearer tok"
    assert seen[0].headers["Intercom-Version"] == intercom.API_VERSION
    assert str(seen[0].url) == "https://api.intercom.io/conversations/42/reply"


def test_401_is_not_retried() -> None:
    sim = intercom.SimulatedIntercom()
    with pytest.raises(intercom.IntercomError) as e:
        make_client(sim, token="wrong").add_note("42", "hi")
    assert e.value.kind == "auth" and e.value.status == 401 and sim.requests == 1
    assert "INTERCOM_ACCESS_TOKEN" in str(e.value)


@pytest.mark.parametrize("step", [429, 500, 503, "timeout"])
def test_transient_errors_are_retried_with_backoff(step: int | str) -> None:
    sim = intercom.SimulatedIntercom(script=[step, step])
    sleeps: list[float] = []
    result = make_client(sim, sleeps=sleeps).add_note("42", "hi")
    assert result.attempts == 3 and len(sim.notes) == 1
    assert sleeps == [1.0, 2.0]  # exponential backoff (the simulator's Retry-After: 1 does not lengthen it)


@pytest.mark.parametrize(("step", "kind"), [(429, "rate_limited"), (502, "server"), ("timeout", "timeout")])
def test_gives_up_after_max_attempts_with_a_clear_error(step: int | str, kind: str) -> None:
    sim = intercom.SimulatedIntercom(script=[step] * 10)
    with pytest.raises(intercom.IntercomError) as e:
        make_client(sim, attempts=3).add_note("42", "hi")
    assert e.value.kind == kind and e.value.attempts == 3 and sim.requests == 3 and not sim.notes


def test_retry_after_is_respected_but_capped() -> None:
    calls = iter([httpx.Response(429, headers={"Retry-After": "999"}), httpx.Response(200, json={})])
    sleeps: list[float] = []
    c = intercom.IntercomClient("t", "1", transport=httpx.MockTransport(lambda _: next(calls)), sleep=sleeps.append)
    c.add_note("42", "hi")
    assert sleeps == [intercom.MAX_RETRY_AFTER_S]


def test_other_4xx_is_rejected_without_retry() -> None:
    sim = intercom.SimulatedIntercom(script=[404])
    with pytest.raises(intercom.IntercomError) as e:
        make_client(sim).add_note("42", "hi")
    assert e.value.kind == "rejected" and sim.requests == 1


@pytest.mark.parametrize("bad", ["", "../admins", "42/reply?x=1", "a" * 65])
def test_unexpected_conversation_id_never_builds_a_url(bad: str) -> None:
    sim = intercom.SimulatedIntercom()
    with pytest.raises(intercom.IntercomError):
        make_client(sim).add_note(bad, "hi")
    assert sim.requests == 0


def test_sign_matches_intercom_format() -> None:
    sig = intercom.sign(b'{"a":1}', "secret")
    assert sig.startswith("sha1=") and len(sig) == 5 + 40


# ---- write-back through the API ----
@pytest.fixture
def ic_settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox", session_secret=TEST_SECRET,
                    demo_logins=True, host_allowlist=("testserver",))


def app_client(settings: Settings, sim: intercom.SimulatedIntercom | None, sleeps: list[float]) -> Any:
    from fastapi.testclient import TestClient

    from support_agent.app import create_app

    ic = make_client(sim, sleeps=sleeps) if sim else None
    return TestClient(create_app(settings, intercom_client=ic))


def ready_intercom_message(client: Any) -> dict[str, Any]:
    """The fixture inbox, delivered as Intercom conversations; the first draft an agent may approve."""
    msgs = [{**m, "channel": "intercom", "channel_meta": {"channel": "intercom", "conversation_id": f"9{i:05d}",
                                                         "sender_verified": False}}
            for i, m in enumerate(load_inbox())]
    records = client.app.state.pipeline.ingest(msgs)
    for r in records:
        d = r["draft"]
        if r["status"] == "ready_to_approve" and d["required_role"] == "agent" and not policy_guard.mentions_refund(
                d["reply"]):
            return dict(r)
    raise AssertionError("no approvable fixture draft")


def test_approval_writes_the_note(ic_settings: Settings) -> None:
    sim = intercom.SimulatedIntercom()
    client = app_client(ic_settings, sim, [])
    m = ready_intercom_message(client)
    assert sim.requests == 0  # nothing goes to Intercom before a person approves
    r = client.post(f"/api/drafts/draft-{m['id']}/approve", headers=AGENT)
    assert r.status_code == 200, r.text
    assert r.json()["writeback"]["status"] == "written"
    assert sim.notes[0]["conversation_id"] == m["channel_meta"]["conversation_id"]
    assert client.get(f"/api/messages/{m['id']}", headers=AGENT).json()["writeback"]["status"] == "written"
    events = [e["event"] for e in client.get("/api/audit", headers=AGENT).json()["events"]]
    assert "intercom_note_written" in events


def test_failed_writeback_is_visible_and_can_be_retried(ic_settings: Settings) -> None:
    sim = intercom.SimulatedIntercom(script=[429] * 4)
    client = app_client(ic_settings, sim, [])
    m = ready_intercom_message(client)
    r = client.post(f"/api/drafts/draft-{m['id']}/approve", headers=AGENT).json()
    assert r["writeback"]["status"] == "failed" and r["writeback"]["error"] == "rate_limited"
    assert "rate limit" in r["writeback"]["detail"]
    stored = client.get(f"/api/messages/{m['id']}", headers=AGENT).json()
    assert stored["status"] == "approved" and stored["writeback"]["error"] == "rate_limited"
    retry = client.post(f"/api/drafts/draft-{m['id']}/writeback", headers=AGENT)
    assert retry.status_code == 200 and retry.json()["writeback"]["status"] == "written"
    assert client.post(f"/api/drafts/draft-{m['id']}/writeback", headers=AGENT).status_code == 409  # done once


def test_not_configured_is_a_visible_failure(ic_settings: Settings) -> None:
    client = app_client(ic_settings, None, [])
    m = ready_intercom_message(client)
    wb = client.post(f"/api/drafts/draft-{m['id']}/approve", headers=AGENT).json()["writeback"]
    assert wb["status"] == "failed" and wb["error"] == "not_configured"


def test_writeback_needs_login_and_an_approved_intercom_message(ic_settings: Settings) -> None:
    sim = intercom.SimulatedIntercom()
    client = app_client(ic_settings, sim, [])
    m = ready_intercom_message(client)
    assert client.post(f"/api/drafts/draft-{m['id']}/writeback").status_code == 401
    assert client.post(f"/api/drafts/draft-{m['id']}/writeback", headers=AGENT).status_code == 409  # not approved
    assert sim.requests == 0


def test_webhook_refused_when_not_configured(ic_settings: Settings) -> None:
    client = app_client(ic_settings, None, [])
    assert client.post("/api/channels/intercom/webhook", content=b"{}").status_code == 503
    assert client.head("/api/channels/intercom/webhook").status_code == 200


def test_read_timeout_is_not_retried_because_the_note_may_exist() -> None:
    sim = intercom.SimulatedIntercom(script=["read_timeout"])
    with pytest.raises(intercom.IntercomError) as e:
        make_client(sim).add_note("42", "hi")
    assert e.value.kind == "unknown" and sim.requests == 1
    assert "check the conversation" in str(e.value)


def test_parallel_approve_and_retry_write_one_note(ic_settings: Settings) -> None:
    import threading

    from fastapi.testclient import TestClient

    from support_agent.app import create_app

    started, release = threading.Event(), threading.Event()
    notes: list[str] = []

    def slow_intercom(request: httpx.Request) -> httpx.Response:
        notes.append(request.url.path)
        started.set()
        release.wait(5)
        return httpx.Response(200, json={})

    ic = intercom.IntercomClient("t", "1", transport=httpx.MockTransport(slow_intercom), sleep=lambda _: None)
    client = TestClient(create_app(ic_settings, intercom_client=ic))
    m = ready_intercom_message(client)
    results: dict[str, Any] = {}
    approve = threading.Thread(target=lambda: results.update(
        approve=client.post(f"/api/drafts/draft-{m['id']}/approve", headers=AGENT)))
    approve.start()
    assert started.wait(5)  # the approval's note is being written right now
    retry = client.post(f"/api/drafts/draft-{m['id']}/writeback", headers=AGENT)
    release.set()
    approve.join(10)
    assert retry.status_code == 409 and "pending" in retry.json()["detail"]
    assert results["approve"].json()["writeback"]["status"] == "written"
    assert len(notes) == 1


def test_unexpected_error_still_ends_in_a_visible_state(ic_settings: Settings) -> None:
    from fastapi.testclient import TestClient

    from support_agent.app import create_app

    def broken(_: httpx.Request) -> httpx.Response:
        raise RuntimeError("boom")

    ic = intercom.IntercomClient("t", "1", transport=httpx.MockTransport(broken), sleep=lambda _: None)
    client = TestClient(create_app(ic_settings, intercom_client=ic))
    m = ready_intercom_message(client)
    wb = client.post(f"/api/drafts/draft-{m['id']}/approve", headers=AGENT).json()["writeback"]
    assert wb["status"] == "failed" and wb["error"] == "unexpected"
    assert client.get(f"/api/messages/{m['id']}", headers=AGENT).json()["writeback"]["error"] == "unexpected"


def test_retry_without_the_outbox_file_is_a_clear_409(ic_settings: Settings) -> None:
    sim = intercom.SimulatedIntercom(script=[500] * 4)
    client = app_client(ic_settings, sim, [])
    m = ready_intercom_message(client)
    client.post(f"/api/drafts/draft-{m['id']}/approve", headers=AGENT)
    (ic_settings.outbox_dir / f"reply-{m['id']}.json").unlink()
    r = client.post(f"/api/drafts/draft-{m['id']}/writeback", headers=AGENT)
    assert r.status_code == 409 and "outbox" in r.json()["detail"]


@pytest.mark.parametrize("error", [httpx.ReadError, httpx.WriteError, httpx.WriteTimeout, httpx.RemoteProtocolError])
def test_errors_after_sending_are_not_retried(error: type[httpx.TransportError]) -> None:
    """Once the request may have reached Intercom, a retry could post the note twice: report "unknown" instead."""
    calls: list[int] = []

    def fail(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise error("connection dropped", request=request)

    ic = intercom.IntercomClient("t", "1", transport=httpx.MockTransport(fail), sleep=lambda _: None)
    with pytest.raises(intercom.IntercomError) as e:
        ic.add_note("42", "hi")
    assert e.value.kind == "unknown" and len(calls) == 1


def test_connect_error_is_retried_because_nothing_was_sent() -> None:
    calls: list[int] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={})

    ic = intercom.IntercomClient("t", "1", transport=httpx.MockTransport(flaky), sleep=lambda _: None)
    assert ic.add_note("42", "hi").attempts == 2


def test_writeback_left_pending_by_a_restart_becomes_a_visible_failure(ic_settings: Settings) -> None:
    """A note call cut off by a restart must not stay "pending" (which refuses every retry) for ever."""
    from support_agent.app import _position

    sim = intercom.SimulatedIntercom()
    client = app_client(ic_settings, sim, [])
    m = ready_intercom_message(client)
    client.post(f"/api/drafts/draft-{m['id']}/approve", headers=AGENT)
    pipeline = client.app.state.pipeline
    stored = pipeline.db.get_message(m["id"])
    stored["writeback"] = {"status": "pending"}  # what a crash in the middle of add_note leaves behind
    pipeline.db.save_message(_position(pipeline, m["id"]), stored)

    restarted = app_client(ic_settings, sim, [])
    wb = restarted.get(f"/api/messages/{m['id']}", headers=AGENT).json()["writeback"]
    assert wb["status"] == "failed" and wb["error"] == "unknown" and "check the conversation" in wb["detail"]
    retry = restarted.post(f"/api/drafts/draft-{m['id']}/writeback", headers=AGENT)
    assert retry.status_code == 200 and retry.json()["writeback"]["status"] == "written"
