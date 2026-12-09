# p2-support-agent v2: Real-Time Guarded Support & Booking Orchestrator

Approved by John, 7 Dec 2026. The rules in `E:\ai-portfolio\_shared\V2-RULES.md` (copied to `docs/v2/V2-RULES.md`) override anything here.

## 1. Problem and value
- **Problem:** e-commerce, logistics and SaaS companies need 24/7 agents that stream answers fast and take real actions: order lookup, policy-compliant refunds and delivery-slot rescheduling. They must do this without prompt injection, double-booking races, IDOR data leaks or runaway token bills.
- **What it proves:** WebSocket streaming, a Redis policy cache, Postgres row locking, security-hardened tool injection and red-team evals. It keeps v1's 30-ticket and 180-ticket benchmarks, which are re-run, not rewritten.

## 2. Stack
- **Backend:** Python 3.12, FastAPI (WebSockets + SSE), Pydantic v2.
- **Database:** PostgreSQL 16 with async SQLAlchemy 2.0 and Alembic. `SELECT ... FOR UPDATE` prevents double-booked slots and duplicate refunds.
- **Redis 7:** an exact cache (SHA-256) plus a semantic FAQ policy cache, a sliding-window RPM limiter, and a per-session token-budget breaker.
- **Agent and security:**
  - LangGraph.
  - InputGuardrail: injection classifier and PII scrubber.
  - OutputVerifier: evidence grounding.
  - `customer_id` is injected server-side through the graph config, never taken from LLM arguments.
- **Observability and UI:** Langfuse. A React + TypeScript split screen:
  - left: the live chat and a WhatsApp webhook simulator;
  - right: guardrail events, PII masking, cache hits, tool calls and USD cost.

## 3. Architecture
```
[Web chat (WSS) / WhatsApp Cloud API webhook (HTTPS, simulated unless John adds Meta keys)]
   ▼
[FastAPI streaming gateway] ─► verify session JWT ─► bind customer_id server-side
   1 input guardrail: rate limit + PII masking + injection filter + token budget
   2 Redis policy cache: exact SHA-256, or cosine ≥ 0.94 on FAQ embeddings — superseded 2026-12-08: exact-only (DESIGN.md, DECISIONS.md: 0/16 dev hits, 0/30 held-out)
       HIT  → stream the cached answer (<50 ms, $0)
       MISS → LangGraph agent
[LangGraph support graph]
   tools (customer_id ONLY from config):
     lookup_order(order_id)            read-only
     evaluate_refund(order_id)         deterministic: 14 days and ≤ €50 cap
     reschedule_delivery_slot(slot_id) Postgres SELECT ... FOR UPDATE
   evidence-grounding node
   branch: ≤ €50 standard → stream and update DB
           exception / > €50 → single-use approval token → admin queue
[Postgres audit log + Langfuse trace]
```

### Target layout
- `.github/workflows/ci.yml`
- `docker-compose.yml`: api, postgres, redis, langfuse
- `pyproject.toml`
- `alembic/`
- `backend/src/`
  - `core/`: config, jwt_auth, pii_masker, budget_breaker
  - `cache/`: redis_policy_cache, rate_limiter
  - `domain/`: refund_rules (≤ €50), booking_service (FOR UPDATE)
  - `agent/`: graph, tools, injection_guard, evidence_verifier
  - `channels/`: ws_chat, whatsapp_webhook (HMAC + retry queue)
  - `api/v1/`: approvals (single-use tokens), metrics
- `backend/evals/`: the existing 30 + 180 tickets (keep them) plus a new 25-prompt red-team set
- `backend/tests/`: test_concurrency_booking, test_idor_prevention and the rest
- `frontend/`

Migrating from the current `api/`, `ui/` and `site/` layout is a ruling for the session. Keep the v1 Pages demo working on `main`.

### Schema
- **customers:** id, email, phone, tier.
- **orders:** id, customer_id FK, status, amount_cents BIGINT, delivered_at.
- **delivery_slots:** id, starts_at, is_booked BOOL, order_id NULL.
- **refund_ledger:** id, order_id FK, idempotency_key, amount_cents, status ENUM(pending_approval, approved, rejected). UNIQUE(order_id, idempotency_key).
- **approval_tokens:** token_hash PK, refund_id FK, expires_at, used_at NULL.
- **messages:** id, session_id, customer_id, role, content_masked, cache_hit BOOL, cost_usd NUMERIC, langfuse_trace_id.

## 4. Contracts and guardrails
- `WS /ws/v1/chat/{session_id}`: streams `{type: token|cache_hit|guardrail_event|tool_result|approval_queued|done, payload}`.
- `POST /api/v1/approvals/{token}`: checks the single-use SHA-256 token and its 15-minute expiry, runs the refund atomically and sets `used_at`.
- `POST /api/v1/webhooks/whatsapp`: verifies Meta's `X-Hub-Signature-256`, stores the payload and retries failures.
- **Concurrency and safety:**
  - Rescheduling runs inside an async transaction with FOR UPDATE.
  - `customer_id` is locked server-side (IDOR).
  - Redis aborts a session above 30,000 tokens or 20 requests/min.

## 5. Upgrade sequence
1. Move SQLite to Postgres + Alembic, including `delivery_slots` and `refund_ledger`.
2. Redis policy cache, rate limiter and budget breaker.
3. LangGraph agent with server-injected `customer_id`, plus Langfuse.
4. `WS /ws/v1/chat/{session_id}`.
5. React split-screen inspector.
6. Tests:
   - a concurrency test: 10× slot booking with `asyncio.gather`, exactly one wins;
   - IDOR tests;
   - the 25 red-team prompts, added to the existing 210-ticket CI suite.
   Re-run the 30/180 benchmarks and report the measured results.
