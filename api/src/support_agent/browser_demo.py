"""The static GitHub Pages demo's engine: the review desk without a server, run in the browser through Pyodide.

The page loads this file and, unchanged, the modules it imports (review, grounding, policy_guard, escalation, pii,
approvals, db, mcp_actions, config). What runs live: masking, the escalation keywords, the grounding check, the
policy guard, the required role, the approval queue with its single-use tokens, the outbox and the audit log (an
in-memory SQLite database). What is replayed: the model's part of each ticket (intent, draft, tool results, an agent
that escalated or stopped), exported by scripts/build_site.py from the same recordings the offline demo uses.
`replay_from_record` documents the replay format; api/tests/test_static_site.py checks that this module gives the
pipeline's own results on every recorded ticket, in CPython and in Pyodide.
"""

from __future__ import annotations

import json
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import escalation, grounding, pii, policy_guard, review
from .approvals import ApprovalError, ApprovalStore
from .config import Policy
from .db import Database
from .mcp_actions import ActionTools

EDITED_SOURCE = "edited in your browser"
MAX_REPLY_CHARS = 5000  # an edited draft; the page's textarea has the same maxlength
MAX_TEXT_CHARS = 5000  # a typed customer message (check_text)
NOTHING_SENT = "Approved reply stored in the outbox. Nothing was sent."


def policy_from_dict(raw: dict[str, Any]) -> Policy:
    """The values of config/policy.yaml as read by config.load_policy (the browser has no YAML parser)."""
    return Policy(
        refund_cap_eur=Decimal(raw["refund_cap_eur"]), return_window_days=int(raw["return_window_days"]),
        free_shipping_threshold_eur=Decimal(raw["free_shipping_threshold_eur"]),
        standard_shipping_eur=Decimal(raw["standard_shipping_eur"]), discounts_allowed=bool(raw["discounts_allowed"]),
        reference_date=date.fromisoformat(raw["reference_date"]), roles={k: int(v) for k, v in raw["roles"].items()},
        token_ttl_minutes=int(raw["token_ttl_minutes"]))


def policy_to_dict(policy: Policy) -> dict[str, Any]:
    return {"refund_cap_eur": str(policy.refund_cap_eur), "return_window_days": policy.return_window_days,
            "free_shipping_threshold_eur": str(policy.free_shipping_threshold_eur),
            "standard_shipping_eur": str(policy.standard_shipping_eur), "discounts_allowed": policy.discounts_allowed,
            "reference_date": policy.reference_date.isoformat(), "roles": dict(policy.roles),
            "token_ttl_minutes": policy.token_ttl_minutes}


def replay_from_record(record: dict[str, Any], raw_draft: str | None, tool_results: list[dict[str, Any]] | None,
                       checked: bool) -> dict[str, Any]:
    """The model's part of a processed ticket. `checked` = the draft went through the checks (review_draft).
    Otherwise the ticket stopped before them for a model reason: classification failed, the model escalation check
    or the agent escalated, or the agent loop stopped. That outcome is replayed as it was recorded."""
    out: dict[str, Any] = {"intent": record["intent"], "ai_source": record.get("ai_source") or {},
                           "draft_raw": raw_draft, "tool_results": tool_results, "stop": None,
                           "agent_tool_calls": (record.get("agent") or {}).get("tool_calls")}
    keyword_escalated = record["status"] == "escalated" and record["escalation_reason"] in escalation.REASON_TEXT \
        and not any("(model escalation check)" in r for r in record["reasons"])
    if not checked and not keyword_escalated:
        out["stop"] = {"status": record["status"], "reasons": record["reasons"],
                       "escalation_reason": record["escalation_reason"]}
    return out


def masked_text(ticket: dict[str, Any], known_names: list[str]) -> str:
    return pii.mask(f"Subject: {ticket['subject']}\n\n{ticket['body']}", [ticket.get("from_name", ""), *known_names])


def try_message(text: str, known_names: list[str]) -> dict[str, Any]:
    """Any text a visitor types: what the model would see, and whether the keyword rules escalate it."""
    esc = escalation.check(text)
    return {"masked": pii.mask(text, known_names), "escalate": esc.escalate, "reason": esc.reason,
            "matched": esc.matched,
            "reason_text": escalation.REASON_TEXT[esc.reason] if esc.reason else None}


class Desk:
    """One flow's inbox: the records, an in-memory approval store, the outbox and the audit log."""

    def __init__(self, policy: Policy, known_names: list[str], flow: str, workdir: Path | None = None) -> None:
        self.policy = policy
        self.known_names = known_names
        self.flow = flow
        work = workdir or Path(tempfile.mkdtemp(prefix="desk-"))
        self.db = Database(work / "demo.sqlite3")
        self.outbox_dir = work / "outbox"
        self.store = ApprovalStore(self.db, policy, self.outbox_dir)
        self.actions = ActionTools(self.store)
        self.tickets: dict[str, dict[str, Any]] = {}
        self.replays: dict[str, dict[str, Any]] = {}
        self.records: dict[str, dict[str, Any]] = {}
        self.outbox_files: list[str] = []  # in the order they were written

    # ---- processing (mirrors Pipeline.process; the checks themselves are the shared modules) ----
    def ingest(self, tickets: list[dict[str, Any]], replays: dict[str, dict[str, Any]]) -> None:
        for t in tickets:
            self.tickets[t["id"]] = t
            self.replays[t["id"]] = replays[t["id"]]
            self.records[t["id"]] = self._process(t, replays[t["id"]], replays[t["id"]]["draft_raw"],
                                                  replays[t["id"]]["ai_source"].get("draft", ""))
        self.db.audit("ingested", {"count": len(tickets), "mode": "offline (recorded)", "flow": self.flow})

    def _process(self, t: dict[str, Any], replay: dict[str, Any], raw: str | None, draft_source: str
                 ) -> dict[str, Any]:
        record: dict[str, Any] = {
            "id": t["id"], "flow": self.flow, "subject": t["subject"], "language": t.get("language"),
            "channel": t.get("channel"), "intent": replay["intent"], "status": "needs_human", "reasons": [],
            "escalation_reason": None, "draft": None, "approval_ids": [], "masked": masked_text(t, self.known_names),
            "ai_source": dict(replay["ai_source"]), "agent_tool_calls": replay.get("agent_tool_calls")}
        esc = escalation.check(f"{t['subject']}\n{t['body']}")
        record["escalation_signals"] = {"keywords": esc.escalate}
        if esc.escalate:
            record.update(status="escalated", escalation_reason=esc.reason,
                          reasons=[escalation.REASON_TEXT[esc.reason or "strong_complaint"]
                                   + f" (matched: {esc.matched})"])
        elif replay["stop"] is not None:
            record.update(replay["stop"])
            if raw is not None:  # an agent loop that stopped keeps its unchecked output for the reviewer
                record["draft"] = review.draft_record(t["id"], None, raw, replay["tool_results"] or [],
                                                      grounding.GroundingResult(False, [], None, []),
                                                      policy_guard.GuardResult(False, []), self.policy)
        else:
            assert raw is not None
            checked = review.review_draft(raw, replay["tool_results"], self.policy, draft_source)
            parsed = checked.ground.draft
            record["draft"] = review.draft_record(t["id"], parsed, raw, replay["tool_results"], checked.ground,
                                                  checked.guard, self.policy)
            record["reasons"] = checked.reasons
            record["status"] = "ready_to_approve" if not checked.reasons else "needs_human"
            if parsed is not None and checked.ground.ok:
                record["approval_ids"] = review.queue_actions(self.store, t["id"], record["intent"],
                                                              parsed["actions"], checked.orders, self.policy)
        self.db.audit("message_processed", {
            "message_id": t["id"], "status": record["status"], "intent": record["intent"], "flow": self.flow,
            "escalation_reason": record["escalation_reason"], "first_reason": (record["reasons"] or [None])[0]})
        return record

    # ---- reviewer actions ----
    def _decided(self, message_id: str) -> bool:
        if self.records[message_id]["status"] in ("approved", "rejected"):
            return True
        return any(r["message_id"] == message_id and r["status"] != "pending" for r in self.store.list_requests())

    def edit_reply(self, message_id: str, reply: str) -> dict[str, Any]:
        """Re-run every check on a reply the visitor edited. The proposed actions stay as drafted. A reply longer
        than MAX_REPLY_CHARS is refused before any check runs, so a huge paste cannot freeze the page."""
        if len(reply) > MAX_REPLY_CHARS:
            return {"ok": False, "status_code": 413,
                    "error": f"a draft may have at most {MAX_REPLY_CHARS:,} characters"}
        record = self.records[message_id]
        if record["draft"] is None or record["draft"]["reply"] is None or record["status"] == "escalated" \
                or self._decided(message_id):
            return {"ok": False, "status_code": 409, "error": "only an undecided, valid draft can be edited"}
        actions = record["draft"]["actions"]
        raw = json.dumps({"reply": reply, "actions": actions}, ensure_ascii=False)
        self.store.clear_pending_for(message_id)
        replay = {**self.replays[message_id], "stop": None}
        updated = self._process(self.tickets[message_id], replay, raw, EDITED_SOURCE)
        updated["ai_source"]["draft"] = EDITED_SOURCE
        self.records[message_id] = updated
        self.db.audit("draft_edited", {"message_id": message_id, "status": updated["status"]})
        return {"ok": True}

    def approve_reply(self, message_id: str, role: str) -> dict[str, Any]:
        """Mirrors POST /api/drafts/{id}/approve: the same refusal rules (review.reply_approval_refusal)."""
        m = self.records[message_id]
        try:
            self.store.role_rank(role)
        except ApprovalError as e:
            return {"ok": False, "status_code": e.status_code, "error": str(e)}
        if m["draft"] is None:
            return {"ok": False, "status_code": 404, "error": "draft not found"}
        refusal = review.reply_approval_refusal(m, role, self.store)
        if refusal is not None:
            if refusal.audit is not None:
                self.db.audit("draft_approval_denied", refusal.audit)
            return {"ok": False, "status_code": refusal.status_code, "error": refusal.message}
        t = self.tickets[message_id]
        reply = m["draft"]["reply"].replace("[NAME]", t.get("from_name") or "")
        record = {"kind": "reply", "message_id": message_id, "to": t.get("from_email"),
                  "subject": f"Re: {t['subject']}",
                  "reply": review.render_customer_reply(reply, t.get("language") or "en"),
                  "label": m["draft"]["label"], "approved_by_role": role, "sent": False, "note": NOTHING_SENT}
        self.store.write_outbox(f"reply-{message_id}", record)
        self.outbox_files.append(f"reply-{message_id}.json")
        m["status"] = "approved"
        self.db.audit("draft_approved", {"message_id": message_id, "role": role})
        return {"ok": True, "record": record}

    def reject_reply(self, message_id: str, role: str) -> dict[str, Any]:
        m = self.records[message_id]
        try:
            self.store.role_rank(role)
        except ApprovalError as e:
            return {"ok": False, "status_code": e.status_code, "error": str(e)}
        if m["draft"] is None:
            return {"ok": False, "status_code": 404, "error": "draft not found"}
        if m["status"] in ("approved", "rejected"):
            return {"ok": False, "status_code": 409, "error": f"draft already {m['status']}"}
        m["status"] = "rejected"
        self.db.audit("draft_rejected", {"message_id": message_id, "role": role, "reason": ""})
        return {"ok": True}

    def approve_request(self, approval_id: int, role: str) -> dict[str, Any]:
        """The real ApprovalStore.approve: role check, single-use token, the shop-actions tool writes the outbox."""
        try:
            result = self.store.approve(approval_id, role, self.actions.execute)
        except ApprovalError as e:
            return {"ok": False, "status_code": e.status_code, "error": str(e)}
        self.outbox_files.append(result["outbox_file"])
        return result

    def reject_request(self, approval_id: int, role: str) -> dict[str, Any]:
        try:
            return self.store.reject(approval_id, role)
        except ApprovalError as e:
            return {"ok": False, "status_code": e.status_code, "error": str(e)}

    # ---- state for the page ----
    def outbox(self) -> list[dict[str, Any]]:
        return [{"file": name, **json.loads((self.outbox_dir / name).read_text(encoding="utf-8"))}
                for name in self.outbox_files]

    def state(self) -> dict[str, Any]:
        return {"flow": self.flow, "records": [self.records[i] for i in self.tickets],
                "approvals": self.store.list_requests(), "outbox": self.outbox(), "audit": self.db.list_audit()}


# ---- JSON bridge for the page (strings in, strings out) ----
_DESKS: dict[str, Desk] = {}


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def start(data_json: str, flow: str) -> str:
    """Load one flow's inbox from the site's tickets.json into a fresh desk."""
    data = json.loads(data_json)
    desk = Desk(policy_from_dict(data["policy"]), data["known_names"], flow)
    desk.ingest(data["tickets"], data["replays"][flow])
    old = _DESKS.get(flow)
    if old is not None:
        old.db.close()
    _DESKS[flow] = desk
    return _dump(desk.state())


_ACTIONS: dict[str, tuple[str, ...]] = {  # action -> its arguments
    "edit_reply": ("message_id", "reply"), "approve_reply": ("message_id", "role"),
    "reject_reply": ("message_id", "role"), "approve_request": ("approval_id", "role"),
    "reject_request": ("approval_id", "role")}


def _refuse(status_code: int, error: str) -> dict[str, Any]:
    return {"ok": False, "status_code": status_code, "error": error}


def _checked_args(desk: Desk, action: str, args_json: str) -> dict[str, Any]:
    """The call's arguments, or {"refusal": ...} with a clear error (the page never sees a Python exception)."""
    if action not in _ACTIONS:
        return {"refusal": _refuse(400, "unknown action")}
    try:
        args = json.loads(args_json)
    except ValueError:
        return {"refusal": _refuse(400, "arguments are not valid JSON")}
    if not isinstance(args, dict):
        return {"refusal": _refuse(400, "arguments are not valid JSON")}
    for name in _ACTIONS[action]:
        if name not in args:
            return {"refusal": _refuse(400, f"missing argument: {name}")}
    if "message_id" in args and not (isinstance(args["message_id"], str) and args["message_id"] in desk.records):
        return {"refusal": _refuse(404, "unknown message id")}
    if "approval_id" in args:
        value = args["approval_id"]
        text = str(value) if isinstance(value, int | str) and not isinstance(value, bool) else ""
        # ASCII digits only ("²".isdigit() is true) and below SQLite's integer limit.
        if not (text.isascii() and text.isdigit()) or int(text) >= 2**63:
            return {"refusal": _refuse(400, "approval id must be a whole number")}
        args["approval_id"] = int(text)
    for name in ("role", "reply"):
        if name in args and not isinstance(args[name], str):
            return {"refusal": _refuse(400, f"{name} must be text")}
    return args


def call(flow: str, action: str, args_json: str) -> str:
    desk = _DESKS.get(flow)
    if desk is None:
        return _dump({"result": _refuse(400, "unknown mode"), "state": None})
    args = _checked_args(desk, action, args_json)
    if "refusal" in args:
        return _dump({"result": args["refusal"], "state": desk.state()})
    handlers = {"edit_reply": lambda: desk.edit_reply(args["message_id"], args["reply"]),
                "approve_reply": lambda: desk.approve_reply(args["message_id"], args["role"]),
                "reject_reply": lambda: desk.reject_reply(args["message_id"], args["role"]),
                "approve_request": lambda: desk.approve_request(args["approval_id"], args["role"]),
                "reject_request": lambda: desk.reject_request(args["approval_id"], args["role"])}
    try:
        result = handlers[action]()
    except Exception as exc:  # the page shows a message, never a Python traceback
        result = _refuse(500, f"unexpected error ({type(exc).__name__})")
    return _dump({"result": result, "state": desk.state()})


def check_text(text: str, known_names_json: str) -> str:
    return _dump(try_message(text[:MAX_TEXT_CHARS], json.loads(known_names_json)))
