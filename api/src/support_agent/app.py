"""FastAPI app (port 8002). Nothing here sends messages or executes payments."""

from __future__ import annotations

import hmac
import json
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field, model_validator
from starlette.concurrency import run_in_threadpool

from . import knowledge, pii, policy_guard, whatsapp
from .approvals import ApprovalError
from .config import Settings, load_settings
from .mcp_actions import ActionTools
from .pipeline import Pipeline, render_customer_reply

ALLOWED_ORIGINS = {"http://localhost:3002", "http://127.0.0.1:3002"}
EMAIL_PATTERN = r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)+$"

ROI_DEFAULTS: dict[str, dict[str, Any]] = {
    "tickets_per_month": {"value": 1000, "estimate": True, "source": "ESTIMATE, small shop"},
    "routine_share": {"value": 0.4, "estimate": True, "source": "ESTIMATE: order status, returns, delivery"},
    "minutes_saved_per_ticket": {"value": 4, "estimate": True, "source": "ESTIMATE"},
    "loaded_hourly_cost": {"value": 45, "estimate": False, "source": "Destatis 2025 (published 2026-04-29)"},
}


def roi_monthly_saving(tickets: float, share: float, minutes: float, hourly: float) -> float:
    return round(tickets * share * minutes / 60 * hourly, 2)


class MessageIn(BaseModel):
    id: str = Field(pattern=r"^[a-z]{2,4}-\d{3}$")
    received_at: str = Field(max_length=40)
    channel: Literal["email", "webform"]
    language: Literal["de", "en"]
    # Sender fields end up in the approved outbox record (and n8n's send node): single address, no CR/LF,
    # no amounts or markup in the display name (final security audit).
    from_name: str = Field(min_length=1, max_length=120, pattern=r"^[^\r\n<>@{}\[\]€%$0-9]+$")
    from_email: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)
    subject: str = Field(max_length=500, pattern=r"^[^\r\n]*$")
    body: str = Field(max_length=20000)


class IngestIn(BaseModel):
    source: Literal["fixtures", "inline"] = "fixtures"
    # pipeline = fixed tool calls (default, the baseline); agent = the model chooses tools (bounded loop)
    flow: Literal["pipeline", "agent"] | None = None
    messages: list[MessageIn] | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def unique_ids(self) -> IngestIn:
        ids = [m.id for m in self.messages or []]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate message ids in one batch")
        return self


class KbQuestionIn(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    language: Literal["de", "en"] = "en"


class RejectIn(BaseModel):
    reason: str = Field(default="", max_length=500)


RoleHeader = Annotated[str | None, Header(alias="X-Demo-Role")]


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    pipeline = Pipeline(settings)
    store = pipeline.store
    actions = ActionTools(store)
    app = FastAPI(title="Guarded Support & Order Agent", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.pipeline = pipeline
    allowed_hosts = set(settings.host_allowlist)
    orders = json.loads((settings.fixtures_dir / "orders.json").read_text(encoding="utf-8"))
    customers_by_phone = {whatsapp.digits(o["customer"].get("phone", "")): o["customer"] for o in orders
                          if whatsapp.digits(o["customer"].get("phone", ""))}

    @app.middleware("http")
    async def security(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.headers.get("host", "") not in allowed_hosts:
            return JSONResponse({"detail": "invalid host header"}, status_code=400)
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD", "OPTIONS") and origin is not None and origin not in ALLOWED_ORIGINS:
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ApprovalError)
    async def approval_error(_: Request, exc: ApprovalError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)

    def message_or_404(message_id: str) -> dict[str, Any]:
        m = pipeline.db.get_message(message_id)
        if m is None:
            raise HTTPException(404, "message not found")
        return m

    def check_role(role: str | None) -> str:
        store.role_rank(role)
        assert role is not None
        return role

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/mode")
    def mode() -> dict[str, str]:
        label = {"live": "LIVE (Anthropic API)",
                 "claude-cli": "LIVE (Claude Code CLI, developer's own subscription: local testing only)"}.get(
            settings.mode, "OFFLINE (recorded AI)")
        return {"mode": settings.mode, "label": label, "note": settings.mode_note, "flow": settings.flow}

    @app.post("/api/messages/ingest")
    def ingest(body: IngestIn, x_demo_role: RoleHeader = None) -> dict[str, Any]:
        check_role(x_demo_role)  # ingest is a state change: require a role (security audit finding)
        if body.source == "inline":
            if not body.messages:
                raise HTTPException(422, "messages required for inline ingest")
            msgs = [m.model_dump() for m in body.messages]
        else:
            files = sorted((settings.fixtures_dir / "inbox").glob("msg-*.json"))
            msgs = [MessageIn.model_validate_json(p.read_text(encoding="utf-8")).model_dump() for p in files]
        records = pipeline.ingest(msgs, flow=body.flow)
        return {"count": len(records), "messages": records}

    # Reads return unmasked customer data (names, emails, order details): they need a role too (review
    # finding 9). The role is self-asserted (demo); see README → Limitations.
    @app.get("/api/messages")
    def list_messages(x_demo_role: RoleHeader = None) -> dict[str, Any]:
        check_role(x_demo_role)
        return {"messages": pipeline.db.list_messages()}

    @app.get("/api/messages/{message_id}")
    def get_message(message_id: str, x_demo_role: RoleHeader = None) -> dict[str, Any]:
        check_role(x_demo_role)
        return message_or_404(message_id)

    def message_for_draft(draft_id: str) -> dict[str, Any]:
        if not draft_id.startswith("draft-"):
            raise HTTPException(404, "draft not found")
        m = message_or_404(draft_id.removeprefix("draft-"))
        if m["draft"] is None:
            raise HTTPException(404, "draft not found")
        return m

    @app.post("/api/drafts/{draft_id}/approve")
    def approve_draft(draft_id: str, x_demo_role: RoleHeader = None) -> dict[str, Any]:
        role = check_role(x_demo_role)
        with pipeline.db.lock:  # check-then-act under one lock (review finding: approval race)
            m = message_for_draft(draft_id)
            if m["status"] != "ready_to_approve":
                raise HTTPException(409, f"draft is not approvable (status {m['status']})")
            # Supervisor whenever the reply states ANY amount above the cap, whatever the verb, or proposes a refund
            # above it (review finding 2). Recomputed from the stored reply text here, never trusted from the record.
            needed = policy_guard.required_role(m["draft"]["reply"], m["draft"]["actions"], store.policy)
            if store.role_rank(role) < store.policy.roles[needed]:
                pipeline.db.audit("draft_approval_denied", {"message_id": m["id"], "role": role,
                                                            "required_role": "supervisor"})
                raise HTTPException(403, "this reply states an amount above the €50 cap: supervisor required")
            # A reply that talks about a refund must not go out while its refund request is undecided, or after
            # it was rejected (review finding 10).
            if policy_guard.mentions_refund(m["draft"]["reply"]):
                refunds = [a for a in store.list_requests()
                           if a["message_id"] == m["id"] and a["kind"] == "refund_request"]
                if any(a["status"] == "rejected" for a in refunds):
                    pipeline.db.audit("draft_approval_denied", {"message_id": m["id"], "role": role,
                                                                "reason": "refund request rejected"})
                    raise HTTPException(409, "the refund request for this message was rejected: a reply "
                                             "about a refund cannot be approved")
                if any(a["status"] in ("pending", "executing") for a in refunds):
                    raise HTTPException(409, "decide the refund request for this message first")
            reply = m["draft"]["reply"].replace("[NAME]", m["from_name"] or "")  # unmasked locally, after the LLM
            record = {"kind": "reply", "message_id": m["id"], "to": m["from_email"], "subject": f"Re: {m['subject']}",
                      "reply": render_customer_reply(reply, m["language"] or "en"), "label": m["draft"]["label"],
                      "approved_by_role": role, "sent": False,
                      "note": "Approved reply stored in the outbox. Nothing was sent."}
            if m.get("channel") == "whatsapp":  # the Cloud API body an external sender may send (nothing sent)
                record["whatsapp"] = whatsapp.outbound_payload(m, record["reply"])
            store.write_outbox(f"reply-{m['id']}", record)
            m["status"] = "approved"
            pipeline.db.save_message(_position(pipeline, m["id"]), m)
            pipeline.db.audit("draft_approved", {"message_id": m["id"], "role": role})
        return {"ok": True, "nothing_sent": True, "outbox_file": f"reply-{m['id']}.json", "record": record}

    @app.post("/api/drafts/{draft_id}/reject")
    def reject_draft(draft_id: str, body: RejectIn | None = None, x_demo_role: RoleHeader = None) -> dict[str, Any]:
        role = check_role(x_demo_role)
        with pipeline.db.lock:  # same lock as approve: no approve/reject race (final review)
            m = message_for_draft(draft_id)
            if m["status"] in ("approved", "rejected"):
                raise HTTPException(409, f"draft already {m['status']}")
            m["status"] = "rejected"
            pipeline.db.save_message(_position(pipeline, m["id"]), m)
            pipeline.db.audit("draft_rejected", {"message_id": m["id"], "role": role,
                                                 "reason": (body.reason if body else "")})
        return {"ok": True}

    @app.get("/api/approvals")
    def list_approvals(x_demo_role: RoleHeader = None) -> dict[str, Any]:
        check_role(x_demo_role)
        return {"approvals": store.list_requests()}

    @app.post("/api/approvals/{approval_id}/approve")
    def approve(approval_id: int, x_demo_role: RoleHeader = None) -> dict[str, Any]:
        return store.approve(approval_id, x_demo_role, actions.execute)

    @app.post("/api/approvals/{approval_id}/reject")
    def reject(approval_id: int, body: RejectIn | None = None, x_demo_role: RoleHeader = None) -> dict[str, Any]:
        return store.reject(approval_id, x_demo_role, body.reason if body else "")

    @app.get("/api/outbox")
    def outbox(x_demo_role: RoleHeader = None) -> dict[str, Any]:
        check_role(x_demo_role)
        items = []
        if settings.outbox_dir.exists():
            for p in sorted(settings.outbox_dir.glob("*.json")):
                items.append({"file": p.name, **json.loads(p.read_text(encoding="utf-8"))})
        return {"items": items}

    @app.get("/api/outbox/replies/{message_id}")
    def outbox_reply(message_id: str, x_demo_role: RoleHeader = None) -> dict[str, Any]:
        """The human-approved reply record (what an external sender such as n8n may send, and nothing else)."""
        check_role(x_demo_role)
        m = message_or_404(message_id)
        path = settings.outbox_dir / f"reply-{m['id']}.json"
        if m["status"] != "approved" or not path.exists():
            raise HTTPException(404, "no approved reply for this message")
        return dict(json.loads(path.read_text(encoding="utf-8")))

    @app.get("/api/audit")
    def audit(x_demo_role: RoleHeader = None) -> dict[str, Any]:
        check_role(x_demo_role)
        return {"events": pipeline.db.list_audit()}

    @app.get("/api/monitoring")
    def monitoring(x_demo_role: RoleHeader = None) -> dict[str, Any]:
        """Recent runs for the monitoring view, read from the audit log. The events hold ids, outcomes, reasons,
        timing and the measured model cost, never message text, names or addresses."""
        check_role(x_demo_role)
        rows = pipeline.db.query(
            "SELECT ts, detail FROM audit_log WHERE event = 'message_processed' ORDER BY id DESC LIMIT 500")
        runs = [{"ts": r["ts"], **json.loads(r["detail"])} for r in reversed(rows)]
        labels = {"processed": "WhatsApp: messages processed", "duplicates": "WhatsApp: duplicate deliveries ignored",
                  "status_updates": "WhatsApp: status callbacks ignored"}
        channel_events: dict[str, int] = {}
        for r in pipeline.db.query("SELECT event, detail FROM audit_log WHERE event LIKE 'whatsapp_%'"):
            if r["event"] == "whatsapp_signature_rejected":
                key = "WhatsApp: deliveries refused (bad signature)"
                channel_events[key] = channel_events.get(key, 0) + 1
                continue
            d = json.loads(r["detail"])
            for field, label in labels.items():
                channel_events[label] = channel_events.get(label, 0) + int(d.get(field, 0))
        return {"runs": runs, "channel_events": channel_events,
                "cost_note": ("measured: token usage reported by the model call x claude-haiku-5-5 list price; "
                              "empty when the answer has no usage (older recordings)"),
                "latency_note": ("pipeline processing time; offline this is replay time, not model latency"
                                 if settings.mode == "offline" else "pipeline processing time incl. model calls")}

    @app.post("/api/kb/answer")
    def kb_answer(body: KbQuestionIn, x_demo_role: RoleHeader = None) -> dict[str, Any]:
        """Knowledge-base answer with verified citations, or an abstention. Offline: the deterministic extractive
        answerer; live / claude-cli: the model (masked question) behind the same verifier."""
        check_role(x_demo_role)
        if pipeline.kb is None:
            raise HTTPException(503, "no knowledge base configured")
        question = pii.mask(body.question, pipeline.known_names)
        llm = pipeline.llm if settings.mode in ("live", "claude-cli") else None
        result = knowledge.answer(pipeline.kb, question, body.language, llm=llm, question_id="api")
        pipeline.db.audit("kb_answer", {"status": result.status, "answerer": result.answerer,
                                        "citations": [c["passage_id"] for c in result.citations]})
        return result.as_dict()

    # ---- WhatsApp Business Cloud API webhook (mocked channel; authenticated by signature, not by role) ----
    @app.get("/api/channels/whatsapp/webhook")
    def whatsapp_verify(request: Request) -> Response:
        q = request.query_params
        token = settings.whatsapp_verify_token
        if (q.get("hub.mode") == "subscribe" and token
                and hmac_equal(q.get("hub.verify_token", ""), token) and q.get("hub.challenge")):
            return PlainTextResponse(q["hub.challenge"][:200])
        return JSONResponse({"detail": "verification failed"}, status_code=403)

    @app.post("/api/channels/whatsapp/webhook")
    async def whatsapp_webhook(request: Request) -> JSONResponse:
        if not settings.whatsapp_app_secret:
            return JSONResponse({"detail": "WhatsApp channel not configured"}, status_code=503)
        raw = await request.body()
        if len(raw) > whatsapp.MAX_BODY_BYTES:
            return JSONResponse({"detail": "payload too large"}, status_code=413)
        if not whatsapp.verify_signature(raw, request.headers.get(whatsapp.SIGNATURE_HEADER),
                                         settings.whatsapp_app_secret):
            pipeline.db.audit("whatsapp_signature_rejected", {"bytes": len(raw)})
            return JSONResponse({"detail": "invalid signature"}, status_code=401)
        try:
            payload = json.loads(raw)
        except ValueError:
            return JSONResponse({"detail": "invalid JSON"}, status_code=400)
        inbound, statuses = whatsapp.parse_webhook(payload)
        processed, duplicates = await run_in_threadpool(process_whatsapp, inbound)
        pipeline.db.audit("whatsapp_webhook", {"messages": len(inbound), "processed": len(processed),
                                               "duplicates": duplicates, "status_updates": statuses})
        # Always 200 for a verified delivery, so Meta does not retry what was already handled.
        return JSONResponse({"received": len(inbound), "processed": processed, "duplicates": duplicates,
                             "status_updates_ignored": statuses})

    def process_whatsapp(inbound: list[whatsapp.InboundMessage]) -> tuple[list[dict[str, Any]], int]:
        """Synchronous part (runs in a worker thread: a live model call must not block the event loop)."""
        processed: list[dict[str, Any]] = []
        duplicates = 0
        for msg in inbound:
            internal = whatsapp.to_pipeline_message(msg, customers_by_phone)
            if not pipeline.db.claim_channel_event("whatsapp", msg.wamid, internal["id"]):
                duplicates += 1  # Meta retries deliveries: acknowledge, never process twice
                continue
            if msg.type != "text" or not msg.text.strip():
                record = pipeline.hand_off(internal, f"unsupported WhatsApp message type ({msg.type[:30]})")
            else:
                record = pipeline.ingest([internal])[0]
            processed.append({"message_id": record["id"], "status": record["status"]})
        return processed, duplicates

    @app.get("/api/roi/defaults")
    def roi() -> dict[str, Any]:
        v = {k: float(x["value"]) for k, x in ROI_DEFAULTS.items()}
        saving = roi_monthly_saving(v["tickets_per_month"], v["routine_share"], v["minutes_saved_per_ticket"],
                                    v["loaded_hourly_cost"])
        return {"inputs": ROI_DEFAULTS, "monthly_saving_eur": saving,
                "formula": "tickets_per_month × routine_share × minutes_saved_per_ticket / 60 × loaded_hourly_cost",
                "note": "Avoided wrong-refund costs are not counted."}

    return app


def hmac_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _position(pipeline: Pipeline, message_id: str) -> int:
    rows = pipeline.db.query("SELECT position FROM messages WHERE id = ?", (message_id,))
    return int(rows[0]["position"]) if rows else 0
