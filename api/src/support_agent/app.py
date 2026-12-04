"""FastAPI app (port 8002). Nothing here sends messages or executes payments."""

from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field, model_validator
from starlette.concurrency import run_in_threadpool

from . import auth, intercom, intercom_webhook, knowledge, pii, policy_guard, whatsapp
from .approvals import ApprovalError
from .config import Settings, load_settings
from .jobs import JobQueue, Worker
from .mcp_actions import ActionTools
from .pipeline import Pipeline, render_customer_reply
from .ratelimit import RateLimiter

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
    # Sender fields end up in the approved outbox record (read by any external sender): single address, no CR/LF,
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


def session_role(request: Request) -> str | None:
    """The logged-in user (= role) from the signed session cookie, or None. Never from a request header.
    Public read-only demo: every visitor reads as `agent` (no login), and every change is refused by the middleware."""
    if request.app.state.public_demo:
        return "agent"
    return auth.read_session(request.cookies.get(auth.COOKIE_NAME), request.app.state.session_secret)


SessionRole = Annotated[str | None, Depends(session_role)]


class LoginIn(BaseModel):
    username: Literal["agent", "supervisor"]
    password: str = Field(min_length=1, max_length=200)


def build_intercom_client(settings: Settings) -> intercom.IntercomClient | None:
    if not (settings.intercom_access_token and settings.intercom_admin_id):
        return None
    return intercom.IntercomClient(settings.intercom_access_token, settings.intercom_admin_id,
                                   base_url=settings.intercom_base_url)


def create_app(settings: Settings | None = None, intercom_client: intercom.IntercomClient | None = None) -> FastAPI:
    settings = settings or load_settings()
    pipeline = Pipeline(settings)
    store = pipeline.store
    actions = ActionTools(store)
    # Inbound channel events are stored before they are processed (jobs.py). A job left `processing` by a crash or
    # restart goes back to pending here (one API process, as for the write-back recovery below).
    jobs = JobQueue(pipeline.db)
    jobs.recover_interrupted()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        worker = Worker(jobs, handle_whatsapp_job)  # retries, backoff and recovered jobs run here
        worker.start()
        try:
            yield
        finally:
            worker.stop()

    app = FastAPI(title="Guarded Support & Order Agent", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    secret = settings.session_secret or secrets.token_hex(32)  # random: sessions end when the process restarts
    password_hashes = {"agent": settings.agent_password_hash, "supervisor": settings.supervisor_password_hash}
    if settings.demo_logins:  # local demo only: known passwords for users without a configured hash
        password_hashes = {u: h or auth.hash_password(auth.DEMO_PASSWORDS[u]) for u, h in password_hashes.items()}
    throttle = auth.LoginThrottle()

    app.state.session_secret = secret
    app.state.public_demo = settings.public_demo
    app.state.pipeline = pipeline
    app.state.jobs = jobs
    app.state.intercom = intercom_client or build_intercom_client(settings)
    allowed_hosts = set(settings.host_allowlist)
    orders = json.loads((settings.fixtures_dir / "orders.json").read_text(encoding="utf-8"))
    customers_by_phone = {whatsapp.digits(o["customer"].get("phone", "")): o["customer"] for o in orders
                          if whatsapp.digits(o["customer"].get("phone", ""))}

    limiter = RateLimiter(settings.rate_limit_per_min) if settings.rate_limit_per_min > 0 else None

    def client_ip(request: Request) -> str:
        if settings.client_ip_header:  # set by the demo's own reverse proxy (DEPLOY.md); the last hop is ours
            value = request.headers.get(settings.client_ip_header, "")
            if value:
                return value.split(",")[-1].strip()[:64]
        return request.client.host if request.client else "unknown"

    # A write-back still "pending" at start-up was cut off by a restart. This assumes ONE API process (uvicorn runs
    # one worker, no --reload: api/Dockerfile, scripts/demo_local.py), so no call can be running yet. Left as it is,
    # it would refuse every retry, so it becomes a visible failure: the note may or may not exist in Intercom.
    for m in pipeline.db.list_messages():
        if (m.get("writeback") or {}).get("status") == "pending":
            unknown = intercom.IntercomError("unknown")
            m["writeback"] = {"status": "failed", "error": unknown.kind, "detail": str(unknown), "attempts": 1}
            pipeline.db.save_message(_position(pipeline, m["id"]), m)
            pipeline.db.audit("intercom_note_failed", {"message_id": m["id"], "error": "unknown",
                                                       "reason": "interrupted by a restart"})

    if settings.public_demo and not pipeline.db.list_messages():
        # The visitor cannot ingest (read-only), so the recorded demo inbox is processed once at start-up.
        files = sorted((settings.fixtures_dir / "inbox").glob("msg-*.json"))
        pipeline.ingest([MessageIn.model_validate_json(p.read_text(encoding="utf-8")).model_dump() for p in files])

    @app.middleware("http")
    async def security(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.headers.get("host", "") not in allowed_hosts:
            return JSONResponse({"detail": "invalid host header"}, status_code=400)
        if settings.public_demo and request.method not in ("GET", "HEAD", "OPTIONS"):
            return JSONResponse({"detail": "read-only public demo: nothing can be changed here"}, status_code=403)
        if limiter and request.url.path != "/api/health" and not limiter.allow(client_ip(request)):
            return JSONResponse({"detail": "too many requests: try again in a minute"}, status_code=429,
                                headers={"Retry-After": "60"})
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

    @app.post("/api/auth/login")
    def login(body: LoginIn) -> JSONResponse:
        if not throttle.try_attempt(body.username):
            pipeline.db.audit("login_throttled", {"user": body.username})
            raise HTTPException(429, "too many failed logins: try again in 15 minutes")
        stored = password_hashes.get(body.username, "")
        if not stored or not auth.verify_password(body.password, stored):
            pipeline.db.audit("login_failed", {"user": body.username})
            raise HTTPException(401, "wrong user name or password")
        throttle.succeeded(body.username)
        pipeline.db.audit("login", {"user": body.username})
        response = JSONResponse({"user": body.username, "role": body.username})
        response.set_cookie(auth.COOKIE_NAME, auth.make_session(body.username, secret), max_age=auth.SESSION_SECONDS,
                            httponly=True, samesite="strict", secure=settings.cookie_secure, path="/")
        return response

    @app.post("/api/auth/logout")
    def logout() -> JSONResponse:
        response = JSONResponse({"ok": True})
        response.delete_cookie(auth.COOKIE_NAME, path="/", httponly=True, samesite="strict",
                               secure=settings.cookie_secure)
        return response

    @app.get("/api/auth/me")
    def me(session: SessionRole) -> dict[str, Any]:
        role = check_role(session)
        return {"user": role, "role": role, "read_only": settings.public_demo}

    @app.get("/api/mode")
    def mode() -> dict[str, Any]:
        label = {"live": "LIVE (Anthropic API)",
                 "claude-cli": "LIVE (Claude Code CLI, developer's own subscription: local testing only)"}.get(
            settings.mode, "OFFLINE (recorded AI)")
        return {"mode": settings.mode, "label": label, "note": settings.mode_note, "flow": settings.flow,
                "demo_logins": settings.demo_logins, "public_demo": settings.public_demo,
                "shop_backend": settings.shop_backend}

    @app.post("/api/messages/ingest")
    def ingest(session: SessionRole, body: IngestIn) -> dict[str, Any]:
        check_role(session)  # ingest is a state change: require a role (security audit finding)
        if body.source == "inline":
            if not body.messages:
                raise HTTPException(422, "messages required for inline ingest")
            msgs = [m.model_dump() for m in body.messages]
        else:
            files = sorted((settings.fixtures_dir / "inbox").glob("msg-*.json"))
            msgs = [MessageIn.model_validate_json(p.read_text(encoding="utf-8")).model_dump() for p in files]
        records = pipeline.ingest(msgs, flow=body.flow)
        return {"count": len(records), "messages": records}

    # Reads return unmasked customer data (names, emails, order details): they need a logged-in user too.
    @app.get("/api/messages")
    def list_messages(session: SessionRole) -> dict[str, Any]:
        check_role(session)
        return {"messages": pipeline.db.list_messages()}

    @app.get("/api/messages/{message_id}")
    def get_message(session: SessionRole, message_id: str) -> dict[str, Any]:
        check_role(session)
        return message_or_404(message_id)

    def message_for_draft(draft_id: str) -> dict[str, Any]:
        if not draft_id.startswith("draft-"):
            raise HTTPException(404, "draft not found")
        m = message_or_404(draft_id.removeprefix("draft-"))
        if m["draft"] is None:
            raise HTTPException(404, "draft not found")
        return m

    @app.post("/api/drafts/{draft_id}/approve")
    def approve_draft(session: SessionRole, draft_id: str) -> dict[str, Any]:
        role = check_role(session)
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
        out: dict[str, Any] = {"ok": True, "nothing_sent": True, "outbox_file": f"reply-{m['id']}.json",
                               "record": record}
        if m.get("channel") == "intercom":  # after the lock: the API call may take seconds with retries
            try:
                out["writeback"] = write_back(m["id"], record["reply"], role)
            except HTTPException:  # a parallel retry is already writing this note: report, never write twice
                out["writeback"] = {"status": "pending"}
        return out

    def write_back(message_id: str, reply: str, role: str) -> dict[str, Any]:
        """Write an approved reply to its Intercom conversation as an internal note, at most once. The write-back
        is reserved ("pending") under the lock before the call, so a parallel approve or retry cannot post a second
        note. The result (written, or failed with a message a person can act on) is stored and audited."""
        with pipeline.db.lock:
            m = message_or_404(message_id)
            previous = m.get("writeback") or {}
            if previous.get("status") in ("pending", "written"):
                raise HTTPException(409, f"the Intercom note is already {previous['status']}")
            m["writeback"] = {"status": "pending"}
            pipeline.db.save_message(_position(pipeline, message_id), m)
        conversation_id = str((m.get("channel_meta") or {}).get("conversation_id") or "")
        client: intercom.IntercomClient | None = app.state.intercom
        result: dict[str, Any]
        try:
            if client is None:
                raise intercom.IntercomError("not_configured")
            note = client.add_note(conversation_id, reply)
            result = {"status": "written", "note_id": note.note_id, "attempts": note.attempts}
        except intercom.IntercomError as e:
            result = {"status": "failed", "error": e.kind, "detail": str(e), "http_status": e.status,
                      "attempts": e.attempts}
        except Exception as e:  # anything else must still end in a visible, audited state
            result = {"status": "failed", "error": "unexpected", "detail": f"Unexpected error ({type(e).__name__}). "
                      "Check the conversation in Intercom before trying again.", "attempts": 1}
        with pipeline.db.lock:
            current = message_or_404(message_id)
            current["writeback"] = result
            pipeline.db.save_message(_position(pipeline, message_id), current)
            pipeline.db.audit(f"intercom_note_{result['status']}",
                              {"message_id": message_id, "conversation_id": conversation_id, "role": role,
                               **{k: v for k, v in result.items() if k != "detail"}})
        return result

    @app.post("/api/drafts/{draft_id}/writeback")
    def retry_writeback(session: SessionRole, draft_id: str) -> dict[str, Any]:
        """Try the Intercom note again after a failed write-back (only for an approved Intercom message)."""
        role = check_role(session)
        m = message_for_draft(draft_id)
        if m.get("channel") != "intercom" or m["status"] != "approved":
            raise HTTPException(409, "only an approved Intercom message can be written back")
        path = settings.outbox_dir / f"reply-{m['id']}.json"
        if not path.exists():
            raise HTTPException(409, "the approved reply is no longer in the outbox: write the note by hand in "
                                     "Intercom")
        reply = str(json.loads(path.read_text(encoding="utf-8"))["reply"])
        return {"writeback": write_back(m["id"], reply, role)}

    @app.post("/api/drafts/{draft_id}/reject")
    def reject_draft(session: SessionRole, draft_id: str, body: RejectIn | None = None) -> dict[str, Any]:
        role = check_role(session)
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
    def list_approvals(session: SessionRole) -> dict[str, Any]:
        check_role(session)
        return {"approvals": store.list_requests()}

    @app.post("/api/approvals/{approval_id}/approve")
    def approve(session: SessionRole, approval_id: int) -> dict[str, Any]:
        return store.approve(approval_id, session, actions.execute)

    @app.post("/api/approvals/{approval_id}/reject")
    def reject(session: SessionRole, approval_id: int, body: RejectIn | None = None) -> dict[str, Any]:
        return store.reject(approval_id, session, body.reason if body else "")

    @app.get("/api/outbox")
    def outbox(session: SessionRole) -> dict[str, Any]:
        check_role(session)
        items = []
        if settings.outbox_dir.exists():
            for p in sorted(settings.outbox_dir.glob("*.json")):
                items.append({"file": p.name, **json.loads(p.read_text(encoding="utf-8"))})
        return {"items": items}

    @app.get("/api/outbox/replies/{message_id}")
    def outbox_reply(session: SessionRole, message_id: str) -> dict[str, Any]:
        """The human-approved reply record (what an external sender may send, and nothing else)."""
        check_role(session)
        m = message_or_404(message_id)
        path = settings.outbox_dir / f"reply-{m['id']}.json"
        if m["status"] != "approved" or not path.exists():
            raise HTTPException(404, "no approved reply for this message")
        return dict(json.loads(path.read_text(encoding="utf-8")))

    @app.get("/api/audit")
    def audit(session: SessionRole) -> dict[str, Any]:
        check_role(session)
        return {"events": pipeline.db.list_audit()}

    @app.get("/api/monitoring")
    def monitoring(session: SessionRole) -> dict[str, Any]:
        """Recent runs for the monitoring view, read from the audit log. The events hold ids, outcomes, reasons,
        timing and the measured model cost, never message text, names or addresses."""
        check_role(session)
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
    def kb_answer(session: SessionRole, body: KbQuestionIn) -> dict[str, Any]:
        """Knowledge-base answer with verified citations, or an abstention. Offline: the deterministic extractive
        answerer; live / claude-cli: the model (masked question) behind the same verifier."""
        check_role(session)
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
        processed, queued, duplicates = await run_in_threadpool(process_whatsapp, inbound)
        pipeline.db.audit("whatsapp_webhook", {"messages": len(inbound), "processed": len(processed),
                                               "queued": len(queued), "duplicates": duplicates,
                                               "status_updates": statuses})
        # Always 200 for a verified delivery: every message is stored by now, so Meta need not retry. A job whose
        # handler failed (e.g. a database error) stays queued and the worker retries it. Shop or model errors do not
        # fail the job: the pipeline turns them into a "needs human" ticket.
        return JSONResponse({"received": len(inbound), "processed": processed, "queued": queued,
                             "duplicates": duplicates, "status_updates_ignored": statuses})

    def process_whatsapp(inbound: list[whatsapp.InboundMessage]) -> tuple[list[dict[str, Any]],
                                                                          list[dict[str, Any]], int]:
        """Store every message first (idempotency key = the WhatsApp message id), then process the new ones right
        away. Runs in a worker thread: a live model call must not block the event loop."""
        stored = []
        duplicates = 0
        for msg in inbound:
            internal = whatsapp.to_pipeline_message(msg, customers_by_phone)
            job, created = jobs.enqueue("whatsapp", msg.wamid, {"type": msg.type, "message": internal})
            if not created:
                duplicates += 1  # Meta retries deliveries: acknowledge, never process twice
                continue
            stored.append(job)
        processed: list[dict[str, Any]] = []
        queued: list[dict[str, Any]] = []
        for job in stored:
            claimed = jobs.claim(job.id)
            done = jobs.run(claimed, handle_whatsapp_job) if claimed is not None else jobs.get(job.id)
            if done is not None and done.status == "done" and done.result is not None:
                processed.append({"message_id": done.result["message_id"], "status": done.result["status"]})
            else:
                queued.append({"message_id": job.payload["message"]["id"],
                               "job_status": done.status if done is not None else "pending"})
        return processed, queued, duplicates

    def handle_whatsapp_job(payload: dict[str, Any]) -> dict[str, Any]:
        """Process one stored WhatsApp message. Idempotent: a message that is already stored (processed before a
        crash, but the job was not marked done) is not processed again."""
        internal = payload["message"]
        existing = pipeline.db.get_message(internal["id"])
        if existing is not None:
            return {"message_id": existing["id"], "status": existing["status"]}
        if payload["type"] != "text" or not str(internal["body"]).strip():
            record = pipeline.hand_off(internal, f"unsupported WhatsApp message type ({str(payload['type'])[:30]})")
        else:
            record = pipeline.ingest([internal])[0]
        return {"message_id": record["id"], "status": record["status"]}

    app.state.whatsapp_handler = handle_whatsapp_job

    @app.head("/api/channels/intercom/webhook")
    def intercom_head() -> Response:
        return Response(status_code=200)  # Intercom checks the URL with a HEAD request when it is registered

    @app.post("/api/channels/intercom/webhook")
    async def intercom_webhook_endpoint(request: Request) -> JSONResponse:
        if not settings.intercom_client_secret:
            return JSONResponse({"detail": "Intercom channel not configured"}, status_code=503)
        raw = await request.body()
        if len(raw) > intercom_webhook.MAX_BODY_BYTES:
            return JSONResponse({"detail": "payload too large"}, status_code=413)
        try:
            status, body = await run_in_threadpool(intercom_webhook.handle, raw,
                                                   request.headers.get(intercom.SIGNATURE_HEADER), pipeline,
                                                   settings.intercom_client_secret)
        except NotImplementedError:
            return JSONResponse({"detail": "Intercom webhook receiver not written yet"}, status_code=501)
        return JSONResponse(body, status_code=status)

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
