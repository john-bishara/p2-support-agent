"""Store-then-process for inbound channel events (WhatsApp): a small SQLite jobs table plus a worker.

1. STORE: the inbound event is written to `jobs` first, keyed by an idempotency key (channel + the channel's own
   message id). A repeat delivery hits the UNIQUE key and is not stored again.
2. PROCESS: a worker claims one `pending` job at a time (an atomic UPDATE, so two workers never take the same job),
   runs the handler and marks it `done`. A handler error puts the job back to `pending` with exponential backoff
   (base_delay_s, 2x, 4x ...) until max_attempts, then `failed` (a person must look at it).
3. RECOVER: a job still `processing` at start-up was cut off by a crash or restart. It goes back to `pending` and is
   picked up again. This assumes ONE API process (as the Intercom write-back recovery in app.py does). While the
   process runs, a lease does the same: a job `processing` for more than LEASE_S (10 min) is claimed again. A job
   that has used up max_attempts (e.g. it crashed the process each time) becomes `failed` instead.
4. Once `done`, the stored message is dropped from the job (payload '{}'); the key and the result stay.

This is at-least-once execution: a crash after the handler finished but before `done` was written runs the handler
again. The handler must therefore be idempotent; the WhatsApp handler (app.py) skips a message that is already
stored, so the ticket's result is produced once.

Statuses: pending -> processing -> done | pending (retry) | failed.
"""

from __future__ import annotations

import json
import logging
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
log = logging.getLogger(__name__)
LEASE_S = 600.0  # a `processing` job untouched this long is taken again (its status write was lost)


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
    def __init__(self, db: Database, max_attempts: int = 3, base_delay_s: float = 2.0, lease_s: float = LEASE_S,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.db = db
        self.max_attempts = max_attempts
        self.base_delay_s = base_delay_s
        self.lease_s = lease_s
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
        """Atomically move one ready job (or the given one) to `processing`. Ready = `pending` and due, or
        `processing` for longer than the lease (its status write was lost). A job that has used up max_attempts is
        marked `failed` instead of being run again."""
        now = self._clock()
        now_s, stale_s = _iso(now), _iso(now - timedelta(seconds=self.lease_s))
        ready = ("((status = 'pending' AND next_attempt_at <= ?) OR (status = 'processing' AND updated_at <= ?))")
        with self.db.lock:
            while True:
                if job_id is None:
                    rows = self.db.query(f"SELECT id, attempts, idempotency_key FROM jobs WHERE {ready} "  # noqa: S608
                                         "ORDER BY next_attempt_at, id LIMIT 1", (now_s, stale_s))
                else:
                    rows = self.db.query(f"SELECT id, attempts, idempotency_key FROM jobs WHERE id = ? "  # noqa: S608
                                         f"AND {ready}", (job_id, now_s, stale_s))
                if not rows:
                    return None
                row = rows[0]
                if int(row["attempts"]) >= self.max_attempts:  # e.g. it crashed the process every time
                    self._give_up(int(row["id"]), str(row["idempotency_key"]), int(row["attempts"]),
                                  "interrupted too often")
                    if job_id is not None:
                        return None
                    continue
                cur = self.db.execute(f"UPDATE jobs SET status = 'processing', attempts = attempts + 1, "  # noqa: S608
                                      f"updated_at = ? WHERE id = ? AND {ready}", (now_s, row["id"], now_s, stale_s))
                return self.get(int(row["id"])) if cur.rowcount == 1 else None

    def complete(self, job: Job, result: dict[str, Any]) -> bool:
        """Done: keep the key and the result, drop the stored message (it lives on in the message record). Only the
        run that holds the claim may write (status processing, same attempt): a late run whose lease expired and
        was handed on is ignored. Returns False for such a stale write."""
        cur = self.db.execute("UPDATE jobs SET status = 'done', payload = '{}', result = ?, last_error = NULL, "
                              "updated_at = ? WHERE id = ? AND status = 'processing' AND attempts = ?",
                              (json.dumps(result, ensure_ascii=False), _iso(self._clock()), job.id, job.attempts))
        if cur.rowcount != 1:
            self._stale(job, "complete")
            return False
        self.db.audit("job_done", {"job_id": job.id, "key": job.key, "attempts": job.attempts, **result})
        return True

    def fail(self, job: Job, error_type: str, detail: str = "") -> str:
        """Record a handler error: retry later with exponential backoff, or give up after max_attempts. The audit log
        gets the exception type only (a message can carry customer data); the job row keeps the detail. Like
        complete(), only the run holding the claim may write; returns "stale" otherwise."""
        now = self._clock()
        if job.attempts >= self.max_attempts:
            status, next_at = "failed", now
        else:
            status, next_at = "pending", now + timedelta(seconds=self.base_delay_s * 2 ** (job.attempts - 1))
        error = f"{error_type}: {detail}" if detail else error_type
        cur = self.db.execute("UPDATE jobs SET status = ?, last_error = ?, next_attempt_at = ?, updated_at = ? "
                              "WHERE id = ? AND status = 'processing' AND attempts = ?",
                              (status, error[:500], _iso(next_at), _iso(now), job.id, job.attempts))
        if cur.rowcount != 1:  # a late run: the lease handed the job to another run, which owns it now
            self._stale(job, "fail")
            return "stale"
        self.db.audit("job_failed" if status == "failed" else "job_retry_scheduled",
                      {"job_id": job.id, "key": job.key, "attempts": job.attempts, "error": error_type})
        return status

    def _stale(self, job: Job, write: str) -> None:
        self.db.audit("job_stale_write_ignored", {"job_id": job.id, "key": job.key, "attempts": job.attempts,
                                                  "write": write})

    def _give_up(self, job_id: int, key: str, attempts: int, reason: str) -> None:
        now = _iso(self._clock())
        self.db.execute("UPDATE jobs SET status = 'failed', last_error = ?, updated_at = ? WHERE id = ?",
                        (reason, now, job_id))
        self.db.audit("job_failed", {"job_id": job_id, "key": key, "attempts": attempts, "error": reason})

    def recover_interrupted(self) -> int:
        """Start-up only (one API process): a job left `processing` was cut off. It becomes pending again, or
        `failed` once it has used up max_attempts (a message that crashes the process must not loop forever)."""
        now = _iso(self._clock())
        with self.db.lock:
            rows = self.db.query("SELECT id, idempotency_key, attempts FROM jobs WHERE status = 'processing'")
            for r in rows:
                if int(r["attempts"]) >= self.max_attempts:
                    self._give_up(int(r["id"]), str(r["idempotency_key"]), int(r["attempts"]),
                                  "interrupted too often")
                    continue
                self.db.execute("UPDATE jobs SET status = 'pending', next_attempt_at = ?, updated_at = ?, "
                                "last_error = 'interrupted by a restart' WHERE id = ?", (now, now, r["id"]))
                self.db.audit("job_recovered", {"job_id": r["id"], "key": r["idempotency_key"]})
        return len(rows)

    def run(self, job: Job, handler: Handler) -> Job:
        """Run the handler for a claimed job. Exceptions become a retry or a failure; a BaseException (process
        killed, interpreter exit) is not caught, so the job stays `processing` and is recovered on restart or by the
        lease. If recording the outcome itself fails (e.g. a database error), the job is released for a retry; if
        even that fails, the lease reclaims it."""
        try:
            result = handler(job.payload)
        except Exception as exc:
            error_type, detail = type(exc).__name__, str(exc)
            self._record(job, lambda: self.fail(job, error_type, detail))
        else:
            self._record(job, lambda: self.complete(job, result))
        after = self.get(job.id)
        assert after is not None
        return after

    def _record(self, job: Job, write: Callable[[], object]) -> None:
        try:
            write()
        except Exception as exc:
            log.warning("job %s: recording the outcome failed (%s); releasing it", job.id, type(exc).__name__)
            try:
                now = _iso(self._clock())
                self.db.execute("UPDATE jobs SET status = 'pending', next_attempt_at = ?, updated_at = ?, "
                                "last_error = ? WHERE id = ? AND status = 'processing' AND attempts = ?",
                                (now, now, f"outcome not recorded ({type(exc).__name__})", job.id, job.attempts))
            except Exception:
                log.exception("job %s: release failed too; the lease will reclaim it", job.id)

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
            except Exception as exc:  # never let the loop die: it ends only through stop()
                try:
                    self.queue.db.audit("job_worker_error", {"error": type(exc).__name__})
                except Exception:
                    log.exception("jobs worker: %s, and the audit log could not be written", type(exc).__name__)
            self._stop.wait(self.interval_s)
