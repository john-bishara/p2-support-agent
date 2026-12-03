"""SQLite storage (stdlib sqlite3): messages (with their draft), approval requests, tokens, audit log."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    position INTEGER NOT NULL,
    status TEXT NOT NULL,
    record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approval_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    required_role TEXT NOT NULL,
    status TEXT NOT NULL,
    decided_by_role TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY,
    approval_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS channel_events (
    channel TEXT NOT NULL,
    external_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    received_at TEXT NOT NULL,
    PRIMARY KEY (channel, external_id)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self.lock:
            self._conn.close()

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        with self.lock:
            return self._conn.execute(sql, params)

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # ---- messages ----
    def save_message(self, position: int, record: dict[str, Any]) -> None:
        self.execute(
            "INSERT INTO messages(id, position, status, record) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET position=excluded.position, status=excluded.status, "
            "record=excluded.record",
            (record["id"], position, record["status"], json.dumps(record, ensure_ascii=False)),
        )

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        rows = self.query("SELECT record FROM messages WHERE id = ?", (message_id,))
        return json.loads(rows[0]["record"]) if rows else None

    def list_messages(self) -> list[dict[str, Any]]:
        return [json.loads(r["record"]) for r in self.query("SELECT record FROM messages ORDER BY position, id")]

    # ---- channel idempotency ----
    def claim_channel_event(self, channel: str, external_id: str, message_id: str) -> bool:
        """Claim an inbound channel event (e.g. a WhatsApp message id) once. False = already seen (duplicate
        delivery): the caller must not process it again. The UNIQUE key makes the claim atomic."""
        cur = self.execute("INSERT OR IGNORE INTO channel_events(channel, external_id, message_id, received_at) "
                           "VALUES (?, ?, ?, ?)", (channel, external_id, message_id, now_iso()))
        return cur.rowcount == 1

    # ---- audit ----
    def audit(self, event: str, detail: dict[str, Any]) -> None:
        self.execute("INSERT INTO audit_log(ts, event, detail) VALUES (?, ?, ?)",
                     (now_iso(), event, json.dumps(detail, ensure_ascii=False, sort_keys=True)))

    def list_audit(self) -> list[dict[str, Any]]:
        rows = self.query("SELECT id, ts, event, detail FROM audit_log ORDER BY id")
        return [{**r, "detail": json.loads(r["detail"])} for r in rows]
