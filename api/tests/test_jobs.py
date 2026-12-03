"""Store-then-process ingestion (jobs.py): WhatsApp messages are stored before processing, retried with backoff,
recovered after a crash, and a ticket's result is produced once even across a crash and a duplicate delivery."""

from __future__ import annotations

import json
import secrets
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import AGENT, FIXTURES, TEST_SECRET

from support_agent import whatsapp
from support_agent.config import Settings
from support_agent.db import Database
from support_agent.jobs import JobQueue, Worker

PATH = "/api/channels/whatsapp/webhook"


class SimulatedCrash(BaseException):
    """Stands for the process dying (kill, power loss): not an Exception, so nothing in the app catches it."""


def post_until_crash(client: Any, raw: bytes, secret: str) -> None:
    """The crash surfaces through the ASGI stack (possibly wrapped in an exception group)."""

    def is_crash(exc: BaseException) -> bool:
        return isinstance(exc, SimulatedCrash) or (
            isinstance(exc, BaseExceptionGroup) and any(is_crash(e) for e in exc.exceptions))

    with pytest.raises(BaseException) as info:
        post(client, raw, secret)
    assert is_crash(info.value)


@pytest.fixture
def secret() -> str:
    return secrets.token_hex(16)


@pytest.fixture
def wa_settings(tmp_path: Path, secret: str) -> Settings:
    return Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox", whatsapp_app_secret=secret,
                    session_secret=TEST_SECRET,
                    host_allowlist=("127.0.0.1:8002", "localhost:8002", "api:8002", "testserver"))


def make_client(settings: Settings) -> Any:
    from fastapi.testclient import TestClient

    from support_agent.app import create_app

    return TestClient(create_app(settings))


def payload(name: str = "01-order-status") -> bytes:
    data = json.loads((FIXTURES / "whatsapp" / f"{name}.json").read_text(encoding="utf-8"))
    for e in data["entry"]:
        for c in e["changes"]:
            for m in c["value"].get("messages", []):
                m["timestamp"] = str(int(time.time()))
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def post(client: Any, raw: bytes, secret: str) -> Any:
    return client.post(PATH, content=raw, headers={whatsapp.SIGNATURE_HEADER: whatsapp.sign(raw, secret),
                                                   "content-type": "application/json"})


def processed_events(client: Any, message_id: str) -> int:
    rows = client.app.state.pipeline.db.query("SELECT detail FROM audit_log WHERE event = 'message_processed'")
    return sum(json.loads(r["detail"])["message_id"] == message_id for r in rows)


MESSAGE_ID = "wa-d3b626810039"  # internal id of the 01-order-status wamid


# ---- through the webhook ----
def test_message_is_stored_before_it_is_processed_and_duplicates_are_not_stored(wa_settings: Settings,
                                                                                 secret: str) -> None:
    client = make_client(wa_settings)
    raw = payload()
    first = post(client, raw, secret).json()
    assert first["processed"] == [{"message_id": MESSAGE_ID, "status": "ready_to_approve"}]
    again = post(client, raw, secret).json()  # Meta re-delivers
    assert again["processed"] == [] and again["duplicates"] == 1
    jobs = client.app.state.jobs.all_jobs()
    assert len(jobs) == 1 and jobs[0].status == "done" and jobs[0].attempts == 1
    assert jobs[0].key.startswith("whatsapp:wamid.")
    events = [e["event"] for e in client.get("/api/audit", headers=AGENT).json()["events"]]
    assert events.index("job_stored") < events.index("message_processed") < events.index("job_done")
    assert processed_events(client, MESSAGE_ID) == 1


def test_crash_mid_ticket_is_processed_exactly_once_after_restart(wa_settings: Settings, secret: str,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    client = make_client(wa_settings)
    pipeline = client.app.state.pipeline

    def crash(*_: Any, **__: Any) -> Any:
        raise SimulatedCrash

    monkeypatch.setattr(pipeline, "tool_calls", crash)  # dies after classify, before the draft is stored
    raw = payload()
    post_until_crash(client, raw, secret)
    job = client.app.state.jobs.all_jobs()[0]
    assert job.status == "processing" and job.attempts == 1  # stored, cut off mid-ticket
    assert pipeline.db.get_message(MESSAGE_ID) is None

    restarted = make_client(wa_settings)  # a new process on the same database
    assert restarted.app.state.jobs.get(job.id).status == "pending"  # recovered at start-up
    assert post(restarted, raw, secret).json()["duplicates"] == 1  # Meta's retry: stored already, not run again
    assert restarted.app.state.jobs.drain(restarted.app.state.whatsapp_handler) == 1
    done = restarted.app.state.jobs.get(job.id)
    assert done.status == "done" and done.attempts == 2
    assert restarted.app.state.pipeline.db.get_message(MESSAGE_ID)["status"] == "ready_to_approve"
    assert processed_events(restarted, MESSAGE_ID) == 1
    assert restarted.app.state.jobs.drain(restarted.app.state.whatsapp_handler) == 0  # nothing left


def test_crash_after_the_ticket_was_stored_does_not_process_it_again(wa_settings: Settings, secret: str,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    client = make_client(wa_settings)

    def crash(*_: Any, **__: Any) -> None:
        raise SimulatedCrash

    monkeypatch.setattr(client.app.state.jobs, "complete", crash)  # result stored, "done" never written
    post_until_crash(client, payload(), secret)
    assert client.app.state.pipeline.db.get_message(MESSAGE_ID) is not None
    approvals_before = client.app.state.pipeline.store.list_requests()

    restarted = make_client(wa_settings)
    assert restarted.app.state.jobs.drain(restarted.app.state.whatsapp_handler) == 1
    assert restarted.app.state.jobs.all_jobs()[0].status == "done"
    assert processed_events(restarted, MESSAGE_ID) == 1  # the pipeline ran once in total
    assert restarted.app.state.pipeline.store.list_requests() == approvals_before


def test_handler_error_is_retried_and_reported_as_queued(wa_settings: Settings, secret: str,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    client = make_client(wa_settings)
    pipeline = client.app.state.pipeline

    def broken_db(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(pipeline, "ingest", broken_db)
    body = post(client, payload(), secret).json()
    assert body["processed"] == [] and body["queued"] == [{"message_id": MESSAGE_ID, "job_status": "pending"}]
    job = client.app.state.jobs.all_jobs()[0]
    assert job.status == "pending" and job.last_error == "OSError: disk full"
    monkeypatch.undo()
    client.app.state.jobs._clock = lambda: datetime.now(UTC) + timedelta(seconds=5)  # past the 2 s backoff
    assert client.app.state.jobs.drain(client.app.state.whatsapp_handler) == 1
    assert client.app.state.jobs.get(job.id).status == "done"
    assert client.app.state.pipeline.db.get_message(MESSAGE_ID)["status"] == "ready_to_approve"


# ---- the queue itself ----
class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def test_backoff_doubles_and_gives_up_after_max_attempts(tmp_path: Path) -> None:
    clock = Clock()
    queue = JobQueue(Database(tmp_path / "q.sqlite3"), max_attempts=3, base_delay_s=2.0, clock=clock)
    job, created = queue.enqueue("test", "m1", {"x": 1})
    assert created and queue.enqueue("test", "m1", {"x": 2}) == (queue.get(job.id), False)
    calls: list[datetime] = []

    def always_fails(_: dict[str, Any]) -> dict[str, Any]:
        calls.append(clock.now)
        raise RuntimeError("shop API down")

    assert queue.drain(always_fails) == 1  # first attempt fails, the retry is not due yet
    clock.now += timedelta(seconds=1.9)
    assert queue.drain(always_fails) == 0
    clock.now += timedelta(seconds=0.1)  # 2 s after the first attempt
    assert queue.drain(always_fails) == 1
    clock.now += timedelta(seconds=3.9)
    assert queue.drain(always_fails) == 0
    clock.now += timedelta(seconds=0.1)  # 4 s after the second attempt
    assert queue.drain(always_fails) == 1
    failed = queue.get(job.id)
    assert failed.status == "failed" and failed.attempts == 3 and failed.last_error == "RuntimeError: shop API down"
    assert len(calls) == 3
    clock.now += timedelta(hours=1)
    assert queue.drain(always_fails) == 0  # failed jobs wait for a person


def test_two_claims_never_take_the_same_job(tmp_path: Path) -> None:
    queue = JobQueue(Database(tmp_path / "q.sqlite3"))
    job, _ = queue.enqueue("test", "m1", {})
    assert queue.claim(job.id) is not None
    assert queue.claim(job.id) is None and queue.claim() is None


def test_background_worker_processes_pending_jobs(tmp_path: Path) -> None:
    queue = JobQueue(Database(tmp_path / "q.sqlite3"))
    job, _ = queue.enqueue("test", "m1", {"n": 2})
    worker = Worker(queue, lambda p: {"double": p["n"] * 2}, interval_s=0.05)
    worker.start()
    try:
        for _ in range(100):
            if queue.get(job.id).status == "done":
                break
            time.sleep(0.05)
    finally:
        worker.stop()
    assert queue.get(job.id).result == {"double": 4}


# ---- review fixes: poison jobs, stuck jobs, a worker that never dies ----
def raises(exc: Exception) -> Any:
    def handler(_: dict[str, Any]) -> dict[str, Any]:
        raise exc

    return handler


def test_a_job_that_keeps_crashing_the_process_is_failed_not_retried_forever(tmp_path: Path) -> None:
    db = Database(tmp_path / "q.sqlite3")
    queue = JobQueue(db, max_attempts=3)
    job, _ = queue.enqueue("test", "poison", {"x": 1})
    for _ in range(3):  # claimed, then the process dies (no fail/complete), then a restart recovers it
        assert queue.claim() is not None
        queue.recover_interrupted()
    final = queue.get(job.id)
    assert final.status == "failed" and final.attempts == 3
    assert queue.claim() is None
    events = [e for e in db.list_audit() if e["event"] == "job_failed"]
    assert events and events[-1]["detail"]["job_id"] == job.id
    assert events[-1]["detail"]["error"] == "interrupted too often"


def test_a_lease_reclaims_a_job_stuck_in_processing(tmp_path: Path) -> None:
    clock = Clock()
    queue = JobQueue(Database(tmp_path / "q.sqlite3"), clock=clock)
    job, _ = queue.enqueue("test", "m1", {})
    assert queue.claim() is not None  # then its status write is lost: it stays `processing`
    clock.now += timedelta(minutes=9)
    assert queue.claim() is None  # still leased
    clock.now += timedelta(minutes=2)
    again = queue.claim()
    assert again is not None and again.id == job.id and again.attempts == 2


def test_a_stuck_job_over_max_attempts_is_failed_by_the_lease(tmp_path: Path) -> None:
    clock = Clock()
    queue = JobQueue(Database(tmp_path / "q.sqlite3"), max_attempts=1, clock=clock)
    job, _ = queue.enqueue("test", "m1", {})
    assert queue.claim() is not None
    clock.now += timedelta(minutes=11)
    assert queue.claim() is None and queue.get(job.id).status == "failed"


def test_when_recording_the_result_raises_the_job_is_released_not_stuck(tmp_path: Path,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    queue = JobQueue(Database(tmp_path / "q.sqlite3"), clock=clock)
    job, _ = queue.enqueue("test", "m1", {})

    def db_error(*_: Any, **__: Any) -> str:
        raise OSError("database is locked")

    monkeypatch.setattr(queue, "fail", db_error)
    claimed = queue.claim()
    assert claimed is not None
    assert queue.run(claimed, raises(RuntimeError("handler broke"))).status == "pending"  # not stuck
    monkeypatch.setattr(queue, "complete", db_error)
    clock.now += timedelta(seconds=1)
    claimed = queue.claim()
    assert claimed is not None and queue.run(claimed, lambda _: {"ok": True}).status == "pending"
    assert queue.get(job.id).attempts == 2


def test_done_jobs_keep_key_and_result_but_not_the_message(tmp_path: Path) -> None:
    queue = JobQueue(Database(tmp_path / "q.sqlite3"))
    job, _ = queue.enqueue("whatsapp", "wamid.X", {"message": {"body": "Hallo, meine Nummer ist 0151 ..."}})
    assert queue.drain(lambda _: {"message_id": "wa-1", "status": "needs_human"}) == 1
    done = queue.get(job.id)
    assert done.payload == {} and done.key == "whatsapp:wamid.X"
    assert done.result == {"message_id": "wa-1", "status": "needs_human"}
    raw = queue.db.query("SELECT payload FROM jobs WHERE id = ?", (job.id,))[0]["payload"]
    assert "Hallo" not in raw


def test_audit_records_only_the_exception_type(tmp_path: Path) -> None:
    db = Database(tmp_path / "q.sqlite3")
    queue = JobQueue(db)
    queue.enqueue("test", "m1", {})
    queue.drain(raises(ValueError("customer anna@example.org not found")))
    details = [e["detail"] for e in db.list_audit() if e["event"].startswith("job_")]
    assert "anna@example.org" not in json.dumps(details)
    assert any(d.get("error") == "ValueError" for d in details)


def test_worker_loop_survives_a_failing_audit_and_stops_only_on_stop(tmp_path: Path) -> None:
    queue = JobQueue(Database(tmp_path / "q.sqlite3"))
    calls = {"drain": 0}

    def broken_drain(_: Any) -> int:
        calls["drain"] += 1
        raise RuntimeError("disk gone")

    def broken_audit(*_: Any) -> None:
        raise OSError("audit table gone too")

    queue.drain = broken_drain  # type: ignore[method-assign]
    queue.db.audit = broken_audit  # type: ignore[method-assign]
    worker = Worker(queue, lambda p: p, interval_s=0.01)
    worker.start()
    try:
        for _ in range(300):
            if calls["drain"] >= 3:
                break
            time.sleep(0.01)
        assert calls["drain"] >= 3 and worker._thread is not None and worker._thread.is_alive()
    finally:
        worker.stop()
    assert worker._thread is not None and not worker._thread.is_alive()


def test_app_lifespan_worker_processes_a_stored_job(wa_settings: Settings) -> None:
    from fastapi.testclient import TestClient

    from support_agent.app import create_app

    inbound, _ = whatsapp.parse_webhook(json.loads(payload("01-order-status")))
    message = whatsapp.to_pipeline_message(inbound[0], {})
    with TestClient(create_app(wa_settings)) as client:  # runs the lifespan: the background worker starts
        jobs = client.app.state.jobs
        job, _ = jobs.enqueue("whatsapp", inbound[0].wamid, {"type": "image", "message": message})
        for _ in range(100):
            if jobs.get(job.id).status == "done":
                break
            time.sleep(0.1)
        assert jobs.get(job.id).status == "done"
        assert client.app.state.pipeline.db.get_message(message["id"])["status"] == "needs_human"


def test_a_late_first_run_cannot_overwrite_the_reclaiming_run(tmp_path: Path) -> None:
    """Run 1 is slow (over the lease), the lease hands the job to run 2, then run 1 finishes: its write must not
    overwrite run 2's outcome, whether run 1 completes or fails."""
    clock = Clock()
    queue = JobQueue(Database(tmp_path / "q.sqlite3"), clock=clock)
    job, _ = queue.enqueue("test", "m1", {"n": 1})
    first = queue.claim()
    assert first is not None and first.attempts == 1
    clock.now += timedelta(minutes=11)
    second = queue.claim()
    assert second is not None and second.attempts == 2
    assert queue.run(second, lambda _: {"run": 2}).status == "done"
    queue.complete(first, {"run": 1})  # the late first run finishes
    queue.fail(first, "RuntimeError", "late")
    final = queue.get(job.id)
    assert final.status == "done" and final.result == {"run": 2} and final.last_error is None


def test_a_late_failure_does_not_reset_a_job_the_lease_handed_on(tmp_path: Path) -> None:
    clock = Clock()
    queue = JobQueue(Database(tmp_path / "q.sqlite3"), clock=clock)
    queue.enqueue("test", "m1", {})
    first = queue.claim()
    clock.now += timedelta(minutes=11)
    second = queue.claim()
    assert first is not None and second is not None
    queue.fail(first, "RuntimeError", "late")  # run 1 gives up while run 2 is still working
    still = queue.get(second.id)
    assert still.status == "processing" and still.attempts == 2
    assert queue.run(second, lambda _: {"run": 2}).result == {"run": 2}
