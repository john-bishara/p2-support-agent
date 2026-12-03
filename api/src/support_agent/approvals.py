"""Approval queue, roles and approval tokens.

Threat model: the role comes from a signed session cookie set at login (auth.py; no SSO). Tokens are minted
ONLY inside approve(), after the role check. A token is random, stored hashed, single-use, expires after the
policy TTL, and is bound to the request kind, the SHA-256 of the canonical payload and the approving role.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from .config import Policy
from .db import Database, now_iso

KINDS = ("refund_request", "return_label_request")


class ApprovalError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def required_role(amount_eur: Any, policy: Policy) -> str:
    amount = Decimal(str(amount_eur)).quantize(Decimal("0.01"))
    return "agent" if amount <= policy.refund_cap_eur else "supervisor"


def canonical_payload(kind: str, payload: dict[str, Any]) -> dict[str, str]:
    if kind not in KINDS:
        raise ApprovalError(f"unknown request kind {kind!r}")
    out = {"order_id": str(payload["order_id"])}
    if kind == "refund_request":
        out["amount_eur"] = f"{Decimal(str(payload['amount_eur'])).quantize(Decimal('0.01'))}"
    return out


def payload_hash(kind: str, payload: dict[str, Any]) -> str:
    body = json.dumps({"kind": kind, "payload": canonical_payload(kind, payload)}, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class ApprovalStore:
    def __init__(self, db: Database, policy: Policy, outbox_dir: Path) -> None:
        self.db = db
        self.policy = policy
        self.outbox_dir = outbox_dir

    # ---- queue ----
    def create_request(self, message_id: str, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        canon = canonical_payload(kind, payload)
        role = "agent"
        if kind == "refund_request":
            # The role follows the CUMULATIVE refund for the order (all non-rejected requests), so splitting
            # or re-ingesting cannot get above-cap refunds past an agent (review finding M4).
            previous = sum((Decimal(r["payload"]["amount_eur"]) for r in self.list_requests()
                            if r["kind"] == "refund_request" and r["status"] != "rejected"
                            and r["payload"]["order_id"] == canon["order_id"]), Decimal("0"))
            role = required_role(previous + Decimal(canon["amount_eur"]), self.policy)
        cur = self.db.execute(
            "INSERT INTO approval_requests(message_id, kind, payload, payload_hash, required_role, status, "
            "created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)",
            (message_id, kind, json.dumps(canon, sort_keys=True), payload_hash(kind, canon), role, now_iso()),
        )
        req = self.get(int(cur.lastrowid or 0))
        assert req is not None
        self.db.audit("approval_requested", {"approval_id": req["id"], "message_id": message_id, "kind": kind,
                                             "required_role": role, **canon})
        return req

    def clear_pending_for(self, message_id: str) -> None:
        self.db.execute("DELETE FROM approval_requests WHERE message_id = ? AND status = 'pending'", (message_id,))

    @staticmethod
    def _row(r: dict[str, Any]) -> dict[str, Any]:
        return {"id": r["id"], "message_id": r["message_id"], "kind": r["kind"],
                "payload": json.loads(r["payload"]), "required_role": r["required_role"], "status": r["status"],
                "decided_by_role": r["decided_by_role"], "created_at": r["created_at"]}

    def get(self, approval_id: int) -> dict[str, Any] | None:
        rows = self.db.query("SELECT * FROM approval_requests WHERE id = ?", (approval_id,))
        return self._row(rows[0]) if rows else None

    def list_requests(self) -> list[dict[str, Any]]:
        return [self._row(r) for r in self.db.query("SELECT * FROM approval_requests ORDER BY id")]

    # ---- roles ----
    def role_rank(self, role: str | None) -> int:
        if role is None:
            raise ApprovalError("missing role", 401)
        if role not in self.policy.roles:
            raise ApprovalError("unknown role", 403)
        return self.policy.roles[role]

    # ---- tokens ----
    def mint_token(self, approval_id: int, role: str) -> str:
        req = self.get(approval_id)
        if req is None:
            raise ApprovalError("approval request not found", 404)
        if req["status"] != "pending":
            raise ApprovalError(f"approval request is {req['status']}", 409)
        if self.role_rank(role) < self.policy.roles[req["required_role"]]:
            raise ApprovalError(f"role {role} may not approve; requires {req['required_role']}", 403)
        token = secrets.token_urlsafe(32)
        expires = datetime.now(UTC) + timedelta(minutes=self.policy.token_ttl_minutes)
        self.db.execute(
            "INSERT INTO tokens(token_hash, approval_id, kind, payload_hash, role, expires_at) VALUES (?,?,?,?,?,?)",
            (_token_hash(token), approval_id, req["kind"], payload_hash(req["kind"], req["payload"]), role,
             expires.isoformat()),
        )
        return token

    def verify_and_consume(self, token: str, kind: str, payload: dict[str, Any]) -> tuple[int, str] | None:
        """Return (approval_id, role) if the token is valid for exactly this kind+payload; consume it."""
        if not isinstance(token, str) or not 20 <= len(token) <= 200:
            return None
        with self.db.lock:
            rows = self.db.query("SELECT * FROM tokens WHERE token_hash = ?", (_token_hash(token),))
            if not rows:
                return None
            t = rows[0]
            self.db.execute("UPDATE tokens SET used = 1 WHERE token_hash = ?", (t["token_hash"],))
            if t["used"] or datetime.fromisoformat(t["expires_at"]) < datetime.now(UTC) or t["kind"] != kind:
                return None
            try:
                if t["payload_hash"] != payload_hash(kind, payload):
                    return None
            except (KeyError, ArithmeticError, ValueError):
                return None
            req = self.get(int(t["approval_id"]))
            if req is None or req["status"] not in ("pending", "executing"):
                return None
            if self.role_rank(t["role"]) < self.policy.roles[req["required_role"]]:
                return None
            return int(t["approval_id"]), str(t["role"])

    # ---- decisions ----
    def approve(self, approval_id: int, role: str | None,
                execute: Callable[[dict[str, Any], str], dict[str, Any]]) -> dict[str, Any]:
        req = self.get(approval_id)
        if req is None:
            raise ApprovalError("approval request not found", 404)
        try:
            rank = self.role_rank(role)
        except ApprovalError:
            self.db.audit("approval_denied", {"approval_id": approval_id, "role": role, "reason": "invalid role"})
            raise
        if req["status"] != "pending":
            raise ApprovalError(f"approval request is {req['status']}", 409)
        assert role is not None
        if rank < self.policy.roles[req["required_role"]]:
            self.db.audit("approval_denied", {"approval_id": approval_id, "role": role,
                                              "required_role": req["required_role"]})
            raise ApprovalError(f"role {role} may not approve; requires {req['required_role']}", 403)
        token = self.mint_token(approval_id, role)
        # Claim the request atomically so concurrent approve/reject calls cannot both act (review finding).
        with self.db.lock:
            claimed = self.db.execute("UPDATE approval_requests SET status = 'executing' WHERE id = ? AND "
                                      "status = 'pending'", (approval_id,)).rowcount
        if claimed != 1:
            self.db.execute("DELETE FROM tokens WHERE token_hash = ?", (_token_hash(token),))  # no orphan tokens
            raise ApprovalError("approval request is no longer pending", 409)
        self.db.audit("approval_granted", {"approval_id": approval_id, "role": role})
        release = "UPDATE approval_requests SET status = 'pending' WHERE id = ? AND status = 'executing'"
        try:
            result = execute(req, token)
        except Exception:
            self.db.execute(release, (approval_id,))  # never leave a request stuck in 'executing'
            raise
        if not result.get("ok"):
            self.db.execute(release, (approval_id,))
            raise ApprovalError(f"action rejected: {result.get('error')}", 409)
        return result

    def mark_executed(self, approval_id: int, role: str) -> None:
        self.db.execute("UPDATE approval_requests SET status = 'approved', decided_by_role = ? WHERE id = ?",
                        (role, approval_id))

    def reject(self, approval_id: int, role: str | None, reason: str = "") -> dict[str, Any]:
        req = self.get(approval_id)
        if req is None:
            raise ApprovalError("approval request not found", 404)
        self.role_rank(role)
        if req["status"] != "pending":
            raise ApprovalError(f"approval request is {req['status']}", 409)
        changed = self.db.execute("UPDATE approval_requests SET status = 'rejected', decided_by_role = ? "
                                  "WHERE id = ? AND status = 'pending'", (role, approval_id)).rowcount
        if changed != 1:
            raise ApprovalError("approval request is no longer pending", 409)
        self.db.audit("approval_rejected", {"approval_id": approval_id, "role": role, "reason": reason[:500]})
        return {"ok": True}

    # ---- outbox (the only "external" effect: a local file; nothing is sent or paid) ----
    def write_outbox(self, name: str, record: dict[str, Any]) -> Path:
        self.outbox_dir.mkdir(parents=True, exist_ok=True)
        path = self.outbox_dir / f"{name}.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
