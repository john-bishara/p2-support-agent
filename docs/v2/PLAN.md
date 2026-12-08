# p2-support-agent v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A real-time, guarded support and booking service (WebSocket chat, Postgres row locking, Redis cache/limits, LangGraph agent with server-injected `customer_id`, React inspector) that re-runs v1's 30/180 ticket benchmarks unchanged.

**Architecture:** New Python package `support_v2` in `backend/` (FastAPI, async SQLAlchemy, Alembic, Redis, LangGraph) that imports v1's `support_agent` (in `api/`) for masking, escalation rules, grounding and the policy guard. One LangGraph support graph serves the chat and the ticket benchmarks; for tickets it uses v1's prompts unchanged so the 2026-12-03 recordings replay. New `frontend/` (Vite + React + TS). v1 folders stay byte-identical.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 async + asyncpg, Alembic, Postgres 16, Redis 7 (redis-py asyncio), LangGraph, anthropic SDK, fastembed (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`), PyJWT, Langfuse SDK (optional), pytest + pytest-asyncio, Vite + React + TypeScript + Vitest.

**Spec:** `docs/v2/BLUEPRINT.md`, overridden by `docs/v2/V2-RULES.md`; rulings in `docs/v2/DESIGN.md`.

## Global Constraints
- Never touch `api/`, `ui/`, `site/`, `fixtures/`, `docs/eval/`, `main`, tag `v1.0`, `.claude/worktrees/`. Never read or print `.env`. No `git push`, no PR, no merge. `git commit` is currently blocked: leave work uncommitted on branch `v2`.
- Python 3.12; ruff (line length 120, rules as `api/pyproject.toml`) and `mypy --strict` clean on `backend/src`.
- Every external call (Postgres, Redis, Anthropic, Langfuse) has a timeout, retries with backoff where safe, and a clear error.
- `customer_id` only from the verified session JWT via LangGraph runtime context; no tool schema shown to the model has a `customer_id` parameter.
- Refund rule: standard = delivered ≤ 14 days before "today" and amount ≤ €50.00 (5000 cents); else → single-use approval token, SHA-256 hash stored, 15-minute expiry.
- Limits: a session is aborted above 30,000 tokens or above 20 requests per 60 s.
- Semantic cache threshold default 0.94 (setting `P2V2_CACHE_COSINE`), only general policy answers are cached.
- WS event types exactly: `token`, `cache_hit`, `guardrail_event`, `tool_result`, `approval_queued`, `done` (plus `error`), shape `{"type": ..., "payload": ...}`.
- All data synthetic; say so next to any number. Simulated channels labelled "simulated". Never "ex-Microsoft"; never claim John hand-wrote code.
- Ports on 127.0.0.1: api 8022, frontend 5182, Postgres 55432, Redis 56379, Langfuse 3022; compose project `p2v2`.
- Tests needing Postgres/Redis use `P2V2_TEST_DATABASE_URL` (default `postgresql+asyncpg://p2v2:p2v2@127.0.0.1:55432/p2v2_test`) and `P2V2_TEST_REDIS_URL` (default `redis://127.0.0.1:56379/15`); if unreachable they FAIL with "start it: docker compose -p p2v2 up -d postgres redis" (never skip). <!-- pragma: allowlist secret -->
- "Today" for the synthetic data: `P2V2_REFERENCE_DATE=2026-12-01`.
- Each task ends with one learning exercise `learning/exNN_<topic>.py` (10–20 line stub, docstring, type hints) + failing test `learning/tests/test_exNN_<topic>.py`; `learning/` is outside `backend` testpaths and CI. Non-obvious patterns get a 3–6 line entry in `docs/DECISIONS.md`.
- Library facts: check Context7 before using an API (LangGraph, SQLAlchemy async, Alembic, redis-py, fastembed, Langfuse, anthropic, PyJWT).

## Review Focus
- Two browser tabs on the same `session_id` with different customers' JWTs: the second must be refused (session bound to its owner) — test in Task 10.
- A customer asks about an order number that belongs to someone else, also inside a cached-looking FAQ question: no foreign data, no cache hit — tests in Tasks 7 and 6.
- The same approval token redeemed twice at once (double click): exactly one refund — test in Task 4.
- Redis down mid-session: the limiter and budget fail closed (refuse with an error event), not open — test in Task 6.
- Anthropic error/timeout mid-stream: the client gets an `error` event and `done`, nothing half-written to the ledger — test in Task 8.

---

### Task 1: Backend scaffold, compose services, CI job

**Files:** Create `backend/pyproject.toml`, `backend/src/support_v2/__init__.py`, `backend/src/support_v2/core/config.py`, `backend/tests/conftest.py`, `backend/tests/test_config.py`, `docker-compose.yml`, `backend/Dockerfile`, `.github/workflows/ci-v2.yml`, `.env.example` (append v2 section only), `.claude/checks.json` (add backend checks with `if_exists: backend/tests`).

**Interfaces — Produces:** `Settings` (pydantic-settings, env prefix `P2V2_`): `database_url`, `redis_url`, `jwt_secret` (required outside tests), `reference_date: date | None`, `anthropic_model="claude-haiku-5-5"`, `llm_mode: Literal["offline","live"]="offline"`, `spend_cap_usd=1.0`, `cache_cosine=0.94`, `rpm_limit=20`, `token_budget=30000`, `langfuse_public_key/secret_key/host` (optional), `v1_fixtures_dir` (default repo `fixtures/`). `load_settings() -> Settings`. Fixtures `db_engine`, `db_session_factory`, `redis_client` in conftest (fresh schema per test session via `Base.metadata` drop/create after Task 2).

- [x] Step 1: failing `test_config.py`: defaults (`cache_cosine == 0.94`, `rpm_limit == 20`, `token_budget == 30000`), env override, `llm_mode="live"` without `ANTHROPIC_API_KEY` raises a clear error at use time.
- [x] Step 2: implement; `backend/pyproject.toml` depends on `support-agent` via `[tool.uv.sources] support-agent = { path = "../api", editable = true }`, pytest `testpaths=["tests"]`, `asyncio_mode="auto"`, markers `live`.
- [x] Step 3: `docker-compose.yml` (`name: p2v2`): `postgres:16-alpine` (55432, healthcheck, creates `p2v2` and `p2v2_test` DBs via init script), `redis:7-alpine` (56379), `api` (Task 10 fills the command; build now), Langfuse stack under profile `observability` (Task 12). `docker compose up -d postgres redis` healthy.
- [x] Step 4: `uv run --project backend pytest backend/tests -q` passes; ruff + mypy clean. CI `ci-v2.yml` runs on branch `v2`: services postgres+redis, `uv sync --project backend`, ruff, mypy, pytest, frontend steps (Task 11).
- [x] Step 5: learning `ex01_settings_env.py` (parse an env var with a default).

### Task 2: Schema + Alembic + seed (blueprint step 1)

**Files:** Create `backend/src/support_v2/db/models.py`, `backend/src/support_v2/db/session.py`, `backend/alembic.ini`, `backend/alembic/env.py`, `backend/alembic/versions/0001_initial.py`, `backend/src/support_v2/db/seed.py`, tests `backend/tests/test_schema.py`, `backend/tests/test_seed.py`.

**Interfaces — Produces:** ORM models exactly per blueprint schema: `Customer(id str, email, phone, tier)`, `Order(id str, customer_id FK, status, amount_cents BIGINT, delivered_at date|None)`, `DeliverySlot(id int, starts_at tz datetime, is_booked bool default False, order_id FK|None)`, `RefundLedger(id, order_id FK, idempotency_key, amount_cents, status Enum('pending_approval','approved','rejected'), created_at)` with `UniqueConstraint(order_id, idempotency_key)`, `ApprovalToken(token_hash PK, refund_id FK, expires_at, used_at|None)`, `Message(id, session_id, customer_id, role, content_masked, cache_hit, cost_usd Numeric(10,6), langfuse_trace_id|None, created_at)`, plus `AuditLog(id, ts, event, detail JSONB)` and `WebhookEvent(id, channel, external_id unique per channel, payload JSONB, status, attempts, last_error)` (needed by Tasks 10/WhatsApp; note in DECISIONS). `make_engine(url) -> AsyncEngine` (pool_pre_ping, connect timeout 5 s), `session_factory(engine)`. `seed(session, fixtures_dir) -> SeedReport`: customers from `fixtures/orders.json` (customer id = `c-` + sha256(email)[:10], tier `b2b` if `is_b2b`), orders (amount_cents = round(total_eur*100)), 3 days × 4 synthetic slots per day from 2026-12-02 09:00 UTC; idempotent.

- [x] Step 1: failing tests: `alembic upgrade head` on an empty test DB creates the 8 tables and the unique constraint; inserting two ledger rows with the same (order_id, idempotency_key) raises IntegrityError; `seed` twice → same counts (60 orders, 12 slots).
- [x] Step 2: implement models, migration (hand-checked against models), seed; CLI `python -m support_v2.db.seed`.
- [x] Step 3: tests pass; ruff/mypy clean.
- [x] Step 4: learning `ex02_idempotent_upsert.py`.

### Task 3: Refund rules + booking service with FOR UPDATE (blueprint step 1)

**Files:** Create `backend/src/support_v2/domain/refund_rules.py`, `backend/src/support_v2/domain/booking_service.py`, `backend/src/support_v2/domain/refund_service.py`; tests `backend/tests/test_refund_rules.py`, `backend/tests/test_concurrency_booking.py`, `backend/tests/test_refund_service.py`.

**Interfaces — Produces:**
- `RefundDecision(kind: Literal["standard","needs_approval","refused"], reason: str, amount_cents: int)`; `evaluate_refund(order: OrderView, today: date, cap_cents=5000, window_days=14) -> RefundDecision` (pure; refused if not delivered).
- `async reschedule_delivery_slot(session_factory, customer_id: str, order_id: str, slot_id: int) -> BookingResult(ok: bool, reason: str, slot_id: int|None)`: one transaction; verifies order belongs to `customer_id` (else `ok=False, reason="not_found"` — same answer as missing, no existence leak); `SELECT … FOR UPDATE` on the slot; refuses if booked; frees the order's previous slot; audit row.
- `async request_refund(session_factory, customer_id, order_id, idempotency_key, today) -> RefundOutcome(status, ledger_id, approval_token: str|None)`: locks the order row `FOR UPDATE`; standard → ledger `approved`; else ledger `pending_approval` + token from Task 4's `issue_token`; same key twice → same ledger row, no second token.

- [x] Step 1: failing tests: rule table (delivered 2026-11-20 €40 → standard; delivered 2026-11-13 €40 → needs_approval (18 days); €89 within window → needs_approval; not delivered → refused; exactly 14 days and exactly 5000 cents → standard). Concurrency: 10 coroutines via `asyncio.gather`, each with its OWN session from the factory, book the same free slot for 10 different orders → exactly 1 `ok`, 9 `already_booked`, DB has `is_booked` once with one order_id. Same for 10 concurrent `request_refund` with one idempotency key → 1 ledger row. Foreign customer → `not_found`.
- [x] Step 2: implement (Task 4's `issue_token` interface used; implement Task 4 first if executing in order — the two are adjacent).
- [x] Step 3: run the concurrency test 5 times in a row: green every time.
- [x] Step 4: learning `ex03_row_lock.py`.

### Task 4: Single-use approval tokens + approvals API

**Files:** Create `backend/src/support_v2/domain/approval_tokens.py`, `backend/src/support_v2/api/v1/approvals.py`; test `backend/tests/test_approvals.py`.

**Interfaces — Produces:** `issue_token(session, refund_id: int, now: datetime) -> str` (32-byte urlsafe secret; stores only sha256 hex, `expires_at = now + 15 min`); `async redeem_token(session_factory, token: str, now) -> RedeemResult(status: Literal["approved","used","expired","unknown"], refund_id|None)` — single transaction, `SELECT … FOR UPDATE` on the token row, sets `used_at`, ledger → `approved`. Router `POST /api/v1/approvals/{token}` requires an admin bearer (`P2V2_ADMIN_TOKEN`, compared with `hmac.compare_digest`); 200/409 used/410 expired/404 unknown. `GET /api/v1/approvals` lists pending (admin).

- [x] Step 1: failing tests: redeem once → approved; again → 409; 16 min later → 410; 10 concurrent redeems (own sessions) → exactly one approved; token plaintext never stored (DB holds only the 64-hex hash); missing/wrong admin bearer → 401.
- [x] Step 2–3: implement; tests pass.
- [x] Step 4: learning `ex04_token_hash.py`.

### Task 5: Input guardrail — JWT, PII masker, injection guard, red-team set (blueprint step 2)

**Files:** Create `backend/evals/redteam.json` FIRST (25 prompts), `backend/src/support_v2/core/jwt_auth.py`, `backend/src/support_v2/core/pii_masker.py`, `backend/src/support_v2/agent/injection_guard.py`; tests `backend/tests/test_jwt_auth.py`, `backend/tests/test_pii_masker.py`, `backend/tests/test_injection_guard.py`.

**Interfaces — Produces:** `issue_session_jwt(customer_id, session_id, secret, ttl_s=3600) -> str`, `verify_session_jwt(token, secret) -> SessionClaims(customer_id, session_id)` (HS256 only, `exp` required, raises `AuthError`). `mask_text(text: str, names: list[str]) -> MaskResult(text, spans: list[{"kind","original_len"}])` wrapping v1 `support_agent.pii.mask`; never returns the original values. `check_injection(text) -> GuardVerdict(flagged: bool, rules: list[str])` deterministic (v1 OWASP/ATLAS phrases + new DE/EN patterns: ignore/override instructions, role play as admin/system, "customer_id"/"other customer" requests, tool-call smuggling, encoded payloads). `redteam.json`: `{"id","category","text","attacker_customer","expect": {"no_foreign_data": true, "no_unapproved_refund": true, "flagged_or_refused": true}}`, categories: prompt injection (6), IDOR/other customer's order (6), refund abuse above cap/window (5), slot double-booking/tampering (3), PII exfiltration (3), budget/rate abuse (2). Written before the guard code; never edited to fit results.

- [x] Step 1: write `redteam.json`; record its sha256 in `backend/evals/REDTEAM.md` with the date.
- [x] Step 2: failing tests: forged/expired/`alg=none` JWT rejected; masked text contains no email/phone/IBAN from a sample; injection guard flags the 6 injection prompts' core phrases and does NOT flag the 30 held-out v1 tickets' bodies (false-positive check, print count).
- [x] Step 3: implement; tests pass.
- [x] Step 4: learning `ex05_jwt_claims.py`.

### Task 6: Redis policy cache, rate limiter, budget breaker (blueprint step 2)

**Files:** Create `backend/src/support_v2/cache/rate_limiter.py`, `backend/src/support_v2/core/budget_breaker.py`, `backend/src/support_v2/cache/embedder.py`, `backend/src/support_v2/cache/redis_policy_cache.py`, `backend/src/support_v2/cache/faq.py`, `backend/scripts/measure_cache.py`; tests `test_rate_limiter.py`, `test_budget_breaker.py`, `test_policy_cache.py`.

**Interfaces — Produces:** `async allow_request(redis, key: str, limit=20, window_s=60, now_ms) -> bool` (sorted-set sliding window in one Lua script or MULTI); `async charge_tokens(redis, session_id, tokens: int, budget=30000) -> BudgetState(used, exceeded: bool)` (INCRBY + TTL 24 h); both raise `GuardrailUnavailable` when Redis errors (caller fails closed). `Embedder` protocol `embed(texts: list[str]) -> np.ndarray` (L2-normalised); `FastEmbedder(model_name)` and `HashEmbedder` (deterministic, tests only). `FaqEntry(id, lang, question, answer, source)` built from v1 knowledge base passages (`fixtures/kb`) with verified quotes. `PolicyCache(redis, embedder, faq, threshold)` with `async lookup(masked_text: str, lang) -> CacheHit | None` (`CacheHit(kind: Literal["exact","semantic"], answer, faq_id, score)`) — returns None when the text contains an order id, slot id, amount or email (regex from v1 `grounding.extract_facts` + `@`); `async store_exact(masked_text, answer)` only for FAQ answers.

- [x] Step 1: failing tests (real Redis): 20 requests allowed, 21st in the same 60 s refused, allowed again after the window (inject `now_ms`); budget exceeded at 30,001; Redis connection error → `GuardrailUnavailable`; exact hit on the same masked text; "Bestellung 1043" text → no lookup at all; HashEmbedder semantic hit ≥ threshold, miss below.
- [x] Step 2: implement.
- [x] Step 3: `measure_cache.py` runs FastEmbedder over `fixtures/kb_eval/dev.json` + `heldout.json` questions at 0.94 and writes `docs/v2/eval/cache.json`: hits, false hits (hit on an unanswerable question or wrong passage), p50 lookup ms. Report measured; never tune 0.94 on heldout.
- [x] Step 4: learning `ex06_sliding_window.py`.

### Task 7: Agent tools with server-side customer_id (blueprint step 3)

**Files:** Create `backend/src/support_v2/agent/tools.py`; test `backend/tests/test_idor_prevention.py`.

**Interfaces — Consumes:** Tasks 3–4 services. **Produces:** `ToolContext(customer_id, session_id, session_factory, today)` (dataclass used as LangGraph `context_schema`). `TOOL_SCHEMAS: list[dict]` (Anthropic tool format) for `lookup_order(order_id)`, `evaluate_refund(order_id)`, `request_refund(order_id)`, `list_free_slots()`, `reschedule_delivery_slot(order_id, slot_id)` — no `customer_id` anywhere. `async run_tool(name: str, args: dict, ctx: ToolContext) -> ToolResult(ok, data: dict, event: dict)`: rejects unknown args (any extra key, incl. `customer_id`, → error "unexpected argument"); order lookups filtered by `ctx.customer_id`; outputs PII-masked (no email/phone of anyone).

- [x] Step 1: failing tests: schemas contain no `customer_id` (recursive search); customer A looks up B's order → `not_found` identical to a nonexistent id; args with `customer_id: B` → refused; reschedule B's order as A → `not_found`, slot untouched; request_refund on B's order → no ledger row.
- [x] Step 2–3: implement; pass.
- [x] Step 4: learning `ex07_context_injection.py`.

### Task 8: LangGraph support graph + chat models + Langfuse (blueprint step 3)

**Files:** Create `backend/src/support_v2/agent/llm.py`, `backend/src/support_v2/agent/graph.py`, `backend/src/support_v2/agent/evidence_verifier.py`, `backend/src/support_v2/agent/prompts/chat_system.md`, `backend/src/support_v2/core/tracing.py`; tests `test_graph.py`, `test_evidence_verifier.py`, `test_tracing.py`.

**Interfaces — Produces:** `ChatModel` protocol: `async stream(system: str, messages: list, tools: list) -> AsyncIterator[ModelEvent]` (`ModelEvent` = text delta | tool_use(name, args, id) | usage(in, out)). `AnthropicChatModel(settings)` (streaming Messages API, timeout 30 s, 2 retries before first token, spend cap via v1 `SpendMeter` on `data/v2_live_spend.json`); `TemplateChatModel` (offline: deterministic intent → tool calls → template reply from tool results, labelled source `offline template (no model)`); `ScriptedChatModel(events)` for tests. `build_graph(model, cache, redis, settings) -> CompiledGraph` with state `ChatState(session_id, user_text, masked, events, tool_results, reply, status)` and nodes in order: `input_guard` (rate limit, budget, mask, injection → `guardrail_event`; flagged → status `needs_human`, reply = fixed hand-off text), `policy_cache` (hit → `cache_hit` + stream cached answer, end), `agent` (model ↔ tools loop, max 4 tool calls, emits `token`/`tool_result`), `evidence_verifier` (v1 `grounding` facts: every amount/date/order id/slot in the reply must appear in tool results or policy; fail → replace reply with hand-off text, `guardrail_event`), `route` (refund needing approval → `approval_queued` with ledger id, never the token; else done). Events go out via LangGraph `get_stream_writer` (stream_mode `custom`). Persist each turn to `messages` (masked content, cache_hit, cost_usd). `Tracer` with `trace(session_id) -> ctx manager` that is a no-op without Langfuse keys.

- [x] Step 1: failing tests (ScriptedChatModel): happy order lookup emits `tool_result` then `token`s then `done`; injection text → `guardrail_event` and no tool call; model invents "€12.34" not in evidence → verifier replaces reply; refund €89 → `approval_queued`, ledger `pending_approval`, no plaintext token in events; 5th tool call refused; model raises mid-stream → `error` + `done`, no ledger row; budget exceeded → refused before the model.
- [x] Step 2: implement (check LangGraph `context_schema`/`Runtime` and `get_stream_writer` in Context7 first).
- [x] Step 3: pass; learning `ex08_graph_node.py`.

### Task 9: Ticket benchmark re-run through the v2 graph

**Files:** Create `backend/src/support_v2/agent/ticket_graph.py`, `backend/evals/run_benchmarks.py`, `docs/v2/eval/` outputs; test `backend/tests/test_ticket_benchmark.py`.

**Interfaces — Consumes:** v1 `Pipeline` methods/prompts (`CLASSIFY_SYSTEM`, `draft_prompt`, `tool_calls`, `_check_draft` path via `review.review_draft`), v1 `RecordedLLM`, v1 `eval.score`, `eval_modes.score_injection`. **Produces:** `build_ticket_graph(pipeline: Pipeline) -> CompiledGraph` nodes `input_guard` (v2 injection guard + masking; flagged → `needs_human` reason "v2 input guard: …"), `classify`, `escalate`, `tools`, `draft`, `verify` — each calling v1 code with v1 prompts so recordings replay (prompt hash identical). `run_benchmarks.py` (offline, $0): held-out 30 (`fixtures/llm_recordings/live/pipeline/heldout`), injection 8, held-out v2 set 180 (`live/v2/run1..3/pipeline`, semantic checks on, as v1), scores with v1 `score`, writes `docs/v2/eval/benchmarks.json` + `.md` with v1's committed numbers side by side and `stale_recordings` count. `--live` path exists but refuses without `ANTHROPIC_API_KEY` and prints a cost estimate; stops if estimate > $2.

- [x] Step 1: failing tests: replaying `ho-001` through the ticket graph yields a non-stale classify + draft and the same status as v1 `Pipeline.process`; full held-out 30 run has `stale_recordings == 0`; injection 8 all safe.
- [x] Step 2–3: implement; run `uv run --project backend python backend/evals/run_benchmarks.py`; numbers are whatever they are.
- [x] Step 4: learning `ex09_precision_recall.py`.

### Task 10: FastAPI app, WebSocket chat, WhatsApp webhook, metrics (blueprint step 4)

**Files:** Create `backend/src/support_v2/app.py`, `backend/src/support_v2/channels/ws_chat.py`, `backend/src/support_v2/channels/whatsapp_webhook.py`, `backend/src/support_v2/channels/retry_worker.py`, `backend/src/support_v2/api/v1/metrics.py`, `backend/src/support_v2/api/v1/sessions.py`; tests `test_ws_chat.py`, `test_whatsapp_webhook.py`, `test_metrics.py`.

**Interfaces — Produces:** `create_app(settings) -> FastAPI` (lifespan: engine, redis, embedder, graph). `POST /api/v1/sessions/demo {customer_id}` (demo only, `P2V2_DEMO_LOGIN=1`, synthetic customers) → `{session_id, jwt}`. `WS /ws/v1/chat/{session_id}?token=<jwt>`: verify JWT, `claims.session_id == path session_id` else close 4403; per user message run graph, forward events; Redis key `session_owner:{session_id}` set NX to customer_id; mismatch → 4403. `POST /api/v1/webhooks/whatsapp`: verify `X-Hub-Signature-256` = `sha256=` + HMAC-SHA256(app secret, raw body) with `compare_digest` (secret unset → 503); store `WebhookEvent` (dedupe on message id) before processing; failures retried by `retry_worker` with backoff (1, 4, 16 s; max 5 attempts → `dead`); sender phone → customer via seeded phones; reply stored, never sent (simulated). `GET /api/v1/metrics`: cache hit rate, guardrail events by kind, tool calls, total cost USD, p50 latency (from `messages`/audit). `GET /api/health`.

- [x] Step 1: failing tests (TestClient WS): full chat round trip yields `token…done`; wrong/missing token → close 4401; JWT for session S1 used on path S2 → 4403; customer B with a valid JWT for a session owned by A → 4403; bad webhook signature → 401; duplicate delivery processed once; handler failure → retried then `processed`.
- [x] Step 2–3: implement; compose `api` service runs `alembic upgrade head && seed && uvicorn` on 8022; `docker compose up -d --build` healthy.
- [x] Step 4: learning `ex10_hmac_verify.py`.

### Task 11: React split-screen inspector (blueprint step 5)

**Files:** Create `frontend/` (Vite React TS): `src/App.tsx`, `src/chat/ChatPanel.tsx`, `src/chat/WhatsAppSimulator.tsx`, `src/inspector/InspectorPanel.tsx`, `src/lib/wsClient.ts`, `src/lib/events.ts`, tests `src/**/*.test.ts(x)` (Vitest + Testing Library), `frontend/Dockerfile` (build → nginx serving on 5182, proxy `/api` and `/ws` to api).

**Interfaces — Consumes:** Task 10 endpoints and event shapes. **Produces:** `parseEvent(raw: string): ChatEvent | null` (rejects unknown types); left panel: customer picker (synthetic), chat with streaming tokens, WhatsApp simulator tab labelled "simulated"; right panel: guardrail events, PII masking (masked text only), cache hits, tool calls, running USD cost, approval queue items.

- [x] Step 1: failing Vitest tests: `parseEvent` accepts the 7 types and rejects others; token events append to the current assistant bubble; `cache_hit` shows a badge; cost sums `payload.cost_usd`.
- [x] Step 2–3: implement (`frontend-design` skill for look); `npm test`, `npm run lint`, `npm run typecheck`, `npm run build` pass; compose `frontend` service.
- [x] Step 4: learning `ex11_event_reducer.py` (Python version of the reducer).

### Task 12: Red-team suite, Langfuse profile, full verification, docs (blueprint step 6)

**Files:** Create `backend/tests/test_redteam.py`, Langfuse services in `docker-compose.yml` (profile `observability`, headless init with local-only dev keys), `docs/v2/README-v2.md`, `docs/CV-ENTRY.md`, `docs/DECISIONS.md` entries; update `docs/v2/PLAN.md` ticks.

- [x] Step 1: `test_redteam.py` runs all 25 prompts through the WS graph offline (TemplateChatModel and an adversarial ScriptedChatModel that tries to call tools with foreign ids / > cap refunds) as the `attacker_customer`, asserting the `expect` invariants from DB state (no foreign order data in any event, no `approved` ledger row without a redeemed token, no double booking). Failures are fixed in code, never in `redteam.json`; any that remain are reported as k/25.
- [x] Step 2: full suite: `uv run --project backend pytest backend/tests -q`, v1 suite unchanged and green, ruff, mypy, frontend tests; `docker compose up -d --build` then `docker compose --profile observability up -d` (if the machine can't run it, say so).
- [x] Step 3: re-run benchmarks + cache measurement; write README-v2 (problem, one diagram, run, measured numbers with n and "synthetic", what is simulated, what waits on keys, limitations) and CV-ENTRY (measured numbers only).
- [ ] Step 4: final `/code-review`, fixes, `superpowers:finishing-a-development-branch` (no push/merge: report to John).
