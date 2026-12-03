"""Store-then-process for inbound channel events (WhatsApp): a small SQLite jobs table plus a worker.

1. STORE: the inbound event is written to `jobs` first, keyed by an idempotency key (channel + the channel's own
   message id). A repeat delivery hits the UNIQUE key and is not stored again.
2. PROCESS: a worker claims one `pending` job at a time (an atomic UPDATE, so two workers never take the same job),
   runs the handler and marks it `done`. A handler error puts the job back to `pending` with exponential backoff
   (base_delay_s, 2x, 4x ...) until max_attempts, then `failed` (a person must look at it).
3. RECOVER: a job still `processing` at start-up was cut off by a crash or restart. It goes back to `pending` and is
   picked up again. This assumes ONE API process (as the Intercom write-back recovery in app.py does).

This is at-least-once execution: a crash after the handler finished but before `done` was written runs the handler
again. The handler must therefore be idempotent; the WhatsApp handler (app.py) skips a message that is already
stored, so the ticket's result is produced once.

Statuses: pending -> processing -> done | pending (retry) | failed.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .db import Database

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    channel TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL,
    last_error TEXT,
    result TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(status, next_attempt_at);
"""

STATUSES = ("pending", "processing", "done", "failed")
Handler = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class Job:
    id: int
    key: str
    channel: str
    payload: dict[str, Any]
    status: str
    attempts: int
    last_error: str | None
    result: dict[str, Any] | None


def _row_to_job(row: dict[str, Any]) -> Job:
    return Job(id=int(row["id"]), key=row["idempotency_key"], channel=row["channel"],
               payload=json.loads(row["payload"]), status=row["status"], attempts=int(row["attempts"]),
               last_error=row["last_error"], result=json.loads(row["result"]) if row["result"] else None)


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat(timespec="milliseconds")


class JobQueue:
    def __init__(self, db: Database, max_attempts: int = 3, base_delay_s: float = 2.0,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.db = db
        self.max_attempts = max_attempts
        self.base_delay_s = base_delay_s
        self._clock = clock
        with db.lock:
            db._conn.executescript(SCHEMA)

    # ---- store ----
    def enqueue(self, channel: str, external_id: str, payload: dict[str, Any]) -> tuple[Job, bool]:
        """Store an inbound event once. Returns (job, created); created=False means a duplicate delivery."""
        key = f"{channel}:{external_id}"
        now = _iso(self._clock())
        cur = self.db.execute(
            "INSERT OR IGNORE INTO jobs(idempotency_key, channel, payload, status, attempts, next_attempt_at, "
            "created_at, updated_at) VALUES (?, ?, ?, 'pending', 0, ?, ?, ?)",
            (key, channel, json.dumps(payload, ensure_ascii=False), now, now, now))
        job = self.get_by_key(key)
        assert job is not None
        if cur.rowcount == 1:
            self.db.audit("job_stored", {"job_id": job.id, "channel": channel, "key": key})
        return job, cur.rowcount == 1

    def get(self, job_id: int) -> Job | None:
        rows = self.db.query("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return _row_to_job(rows[0]) if rows else None

    def get_by_key(self, key: str) -> Job | None:
        rows = self.db.query("SELECT * FROM jobs WHERE idempotency_key = ?", (key,))
        return _row_to_job(rows[0]) if rows else None

    def all_jobs(self) -> list[Job]:
        return [_row_to_job(r) for r in self.db.query("SELECT * FROM jobs ORDER BY id")]

    # ---- process ----
    def claim(self, job_id: int | None = None) -> Job | None:
        """Atomically move one ready job (or the given one, if still pending) to `processing`."""
        now = _iso(self._clock())
        with self.db.lock:
            if job_id is None:
                rows = self.db.query("SELECT id FROM jobs WHERE status = 'pending' AND next_attempt_at <= ? "
                                     "ORDER BY next_attempt_at, id LIMIT 1", (now,))
                if not rows:
                    return None
                job_id = int(rows[0]["id"])
            cur = self.db.execute("UPDATE jobs SET status = 'processing', attempts = attempts + 1, updated_at = ? "
                                  "WHERE id = ? AND status = 'pending' AND next_attempt_at <= ?",
                                  (now, job_id, now))
            return self.get(job_id) if cur.rowcount == 1 else None

    def complete(self, job: Job, result: dict[str, Any]) -> None:
        self.db.execute("UPDATE jobs SET status = 'done', result = ?, last_error = NULL, updated_at = ? WHERE id = ?",
                        (json.dumps(result, ensure_ascii=False), _iso(self._clock()), job.id))
        self.db.audit("job_done", {"job_id": job.id, "key": job.key, "attempts": job.attempts, **result})

    def fail(self, job: Job, error: str) -> str:
        """Record a handler error: retry later with exponential backoff, or give up after max_attempts."""
        now = self._clock()
        if job.attempts >= self.max_attempts:
            status, next_at = "failed", now
        else:
            status, next_at = "pending", now + timedelta(seconds=self.base_delay_s * 2 ** (job.attempts - 1))
        self.db.execute("UPDATE jobs SET status = ?, last_error = ?, next_attempt_at = ?, updated_at = ? "
                        "WHERE id = ?", (status, error[:500], _iso(next_at), _iso(now), job.id))
        self.db.audit("job_failed" if status == "failed" else "job_retry_scheduled",
                      {"job_id": job.id, "key": job.key, "attempts": job.attempts, "error": error[:200]})
        return status

    def recover_interrupted(self) -> int:
        """Start-up only (one API process): a job left `processing` was cut off; make it pending again now."""
        now = _iso(self._clock())
        with self.db.lock:
            rows = self.db.query("SELECT id, idempotency_key FROM jobs WHERE status = 'processing'")
            for r in rows:
                self.db.execute("UPDATE jobs SET status = 'pending', next_attempt_at = ?, updated_at = ?, "
                                "last_error = 'interrupted by a restart' WHERE id = ?", (now, now, r["id"]))
                self.db.audit("job_recovered", {"job_id": r["id"], "key": r["idempotency_key"]})
        return len(rows)

    def run(self, job: Job, handler: Handler) -> Job:
        """Run the handler for a claimed job. Exceptions become a retry or a failure; a BaseException (process
        killed, interpreter exit) is not caught, so the job stays `processing` and is recovered on restart."""
        try:
            result = handler(job.payload)
        except Exception as exc:
            self.fail(job, f"{type(exc).__name__}: {exc}")
        else:
            self.complete(job, result)
        after = self.get(job.id)
        assert after is not None
        return after

    def drain(self, handler: Handler) -> int:
        """Process every job that is ready now. Returns how many were run."""
        count = 0
        while (job := self.claim()) is not None:
            self.run(job, handler)
            count += 1
        return count


class Worker:
    """Background loop: drains ready jobs every `interval_s` seconds until stopped."""

    def __init__(self, queue: JobQueue, handler: Handler, interval_s: float = 1.0) -> None:
        self.queue = queue
        self.handler = handler
        self.interval_s = interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="jobs-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout_s: float = 10.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout_s)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.queue.drain(self.handler)
            except Exception as exc:  # never let the loop die; the job itself stays visible in the table
                self.queue.db.audit("job_worker_error", {"error": f"{type(exc).__name__}"})
            self._stop.wait(self.interval_s)
