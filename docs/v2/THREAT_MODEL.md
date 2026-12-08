# v2 threat model

Scope: the v2 stack only: `backend/` (FastAPI api, LangGraph agent, domain, channels), `frontend/` (React inspector
behind nginx), `docker-compose.yml`, `.github/workflows/ci-v2.yml`. v1 (`api/`) is in scope only where v2 imports it. `.github/workflows/e2e-v2.yml` appeared during the audit and was reviewed too
(`support_agent.pii.mask`, `support_agent.knowledge`, `support_agent.llm.SpendMeter`, `support_agent.costs`).

Snapshot: branch `v2`, HEAD `cf1ce9f`, working tree dirty (other agents were editing while this was written),
2026-12-08 16:10 UTC (late files rescanned 16:25 UTC). Line numbers refer to that tree; re-check them after the parallel edits land.
Findings referenced as `SA-nn` are in [SECURITY-AUDIT.md](SECURITY-AUDIT.md).

## 1. Assets

| # | Asset | Where it lives | Why it matters |
|---|---|---|---|
| A1 | Customer orders, refunds, delivery slots (synthetic) | Postgres `orders`, `refund_ledger`, `delivery_slots` | Integrity: a refund or slot change made for the wrong customer is the main business harm |
| A2 | Customer PII (name, e-mail, phone) | Postgres `customers`; transiently in webhook payloads | Confidentiality (GDPR); never to reach the LLM, logs or other customers |
| A3 | Chat history (masked) | Postgres `messages` | Confidentiality; it is fed back to the model, so also an injection carrier |
| A4 | Session JWT signing secret | env `P2V2_JWT_SECRET` | Whoever holds it can act as any customer |
| A5 | Admin bearer | env `P2V2_ADMIN_TOKEN` | Approves refunds, rejects them, reads the approval outbox |
| A6 | Approval tokens (single use, 15 min) | plaintext only in the outbox files; DB holds SHA-256 | Each one approves one pending refund |
| A7 | WhatsApp app secret | env `P2V2_WHATSAPP_APP_SECRET` | Forging it lets anyone speak as any phone number |
| A8 | Anthropic API key and spend | env `ANTHROPIC_API_KEY`; ledger `data/spend/` | Money; the spend cap is the hard ceiling |
| A9 | Guardrail state | Redis: `{p}:rl:*`, `{p}:budget*:*`, `{p}:session_owner:*`, `{p}:authfail:*`, `{p}:cache:exact:*` | Rate limit, token budget, session ownership and brute-force throttle all depend on it |
| A10 | Wolf guard model files (~600 MB) | bind mount `/models/wolf_defender_small` (read-only) | A swapped model silently disables the learned layer |
| A11 | Audit log | Postgres `audit_log` | Accountability for every automated action |

## 2. Trust boundaries

- **TB1 Browser to nginx** (5182, `127.0.0.1` only in compose): untrusted user input. nginx serves the SPA and proxies
  `/api/` and `/ws/`; it 404s `/api/v1/(approvals|admin|metrics)` (`frontend/nginx.conf:51`).
- **TB2 nginx to api** (network `proxy`, fixed nginx address `10.222.22.10`): the api trusts `X-Forwarded-For` from that
  address only (`docker-compose.yml:69`).
- **TB3 Admin to api** (8022, `127.0.0.1` only): admin bearer; not proxied by nginx.
- **TB4 Meta (WhatsApp) to api**: HMAC-SHA256 signed body (`channels/whatsapp_webhook.py:50-53`). Simulated, nothing is
  sent back.
- **TB5 api to LLM provider** (Anthropic): only masked text and tool results leave; the model's output is untrusted.
- **TB6 LLM output to tools/DB**: the model chooses tool names and arguments; the server chooses who they act for.
- **TB7 api to Postgres/Redis**: compose-internal plus `127.0.0.1` host ports; no auth on Redis.
- **TB8 api to Langfuse** (optional profile): span metadata only.
- **TB9 Supply chain**: PyPI (`backend/uv.lock`), npm (`frontend/package-lock.json`), base images, Hugging Face model
  files (pinned revision and sha256).

## 3. Data flows

```mermaid
flowchart LR
  subgraph Internet["Untrusted"]
    B["Browser SPA"]
    M["Meta WhatsApp Cloud"]
  end
  subgraph Host["Docker host, ports bound to 127.0.0.1"]
    N["nginx :5182<br/>CSP, 404 on admin paths"]
    subgraph API["api :8022, uvicorn, uid 1000"]
      S["sessions: demo + refresh"]
      W["WS /ws/v1/chat/:sid<br/>first frame = JWT"]
      H["webhook whatsapp<br/>HMAC over body"]
      AD["approvals, admin, metrics<br/>admin bearer + throttle"]
      G["LangGraph turn<br/>input_guard: length, rate, budget, PII mask, rules, Wolf<br/>then cache/FAQ, agent, verifier, route"]
      T["Tools: ctx.customer_id only"]
      O[("approval outbox files 0600")]
    end
    R[("Redis: rl, budget, owner, authfail, cache")]
    P[("Postgres: customers, orders, refund_ledger, messages, audit_log")]
    WM[("Wolf model, read-only mount, sha256 pinned")]
  end
  A["Anthropic Messages API"]
  LF["Langfuse, optional"]
  ADM["Admin human"]

  B -- "HTTP local; TLS ends upstream" --> N
  N -- "api prefix" --> S
  N -- "ws upgrade" --> W
  N -- "webhooks" --> H
  M -- "signed POST" --> H
  ADM -- "bearer on 127.0.0.1:8022" --> AD
  W --> G
  H -- "stored row, background" --> G
  G -- "masked text + tool results" --> A
  A -- "text + tool_use" --> G
  G --> T
  T --> P
  T -- "pending refund token" --> O
  AD -- "read outbox, redeem" --> O
  AD --> P
  G --> R
  W -- "session_owner SET NX" --> R
  G -- "span: status, cost only" --> LF
  G -- "score raw text" --> WM
```

## 4. STRIDE per component

| Component | S | T | R | I | D | E |
|---|---|---|---|---|---|---|
| **Session API** (`api/v1/sessions.py`) | Demo login mints a JWT for any synthetic customer when `P2V2_DEMO_LOGIN=1` (compose default `1`, `docker-compose.yml:65`) - SA-04 | JWT HS256 only, `iss`, `exp`, `iat`, `sub`, `sid` required (`core/jwt_auth.py:15,63`) | Refresh audited (`sessions.py:103`); demo login is not audited | Customer picker lists ids, tier, order ids only (`sessions.py:62`) | Failing refreshes throttled (`sessions.py:97`) | Old token stays valid after refresh, no revocation - SA-15 |
| **WebSocket chat** (`channels/ws_chat.py`) | JWT in first frame (`:102-109,123`, `wsClient.ts:132`), `sid` must equal path (`:127`), owner SET NX (`:54`) | Re-auth must keep session and customer (`:186`) | `chat.turn` audit row per turn (`channels/turns.py:116`) | Token never in URL; log redaction for stray tokens (`core/log_redaction.py:14`) | Accept before auth with no per-address cap; frames read before the size check (`:115`, `:79`) - SA-07 | n/a |
| **Agent graph** (`agent/graph.py`) | Customer comes only from `TurnContext` (`graph.py:63-68`) | Model text never streamed unverified; refund turns worded by code (`:387`) | Guard events emitted; rule names logged at INFO (`:166-171`), but no logging is configured, so INFO is dropped (SA-06) | PII masked before the model (`:159`) but names only after a salutation - SA-10 | Rate limit per customer (`:203`), token budget per session (`:208`, `:336`), 4 tool calls (`:55`), turn deadline | Prompt injection - see section 6 |
| **Tools** (`agent/tools.py`, `tool_schemas.py`) | No identity argument; `additionalProperties: false` (`tool_schemas.py:45`) | Ownership in the WHERE clause with row locks (`tools.py:116`, `domain/refund_service.py:81`, `domain/booking_service.py:53`) | `refund.request`, `slot.reschedule` audit rows | Foreign and missing order give the same answer (`tools.py:108`) | Bounded slots list (10) | Standard refunds auto-approved without a confirmation step - SA-19 |
| **Approvals/admin/metrics** (`api/v1/approvals.py`, `admin.py`, `metrics.py`) | One shared static bearer, `hmac.compare_digest` (`approvals.py:52`) | Token row FOR UPDATE, single use (`domain/approval_tokens.py:57`) | Audit rows have no actor identity - SA-03 | Outbox returns live tokens to the same bearer - SA-03 | Global failure window lets anyone lock the admin out - SA-21 | Bearer alone = approve |
| **WhatsApp webhook** (`channels/whatsapp_webhook.py`) | HMAC-SHA256, constant-time (`:53`); fails closed without secret (`:189`) | Body read up to 256 KiB before HMAC (`:42`, `:191`) | `webhook.attempt` audit rows | Raw phone and text stored until processed (`:106`); unkeyed phone hash - SA-11, SA-12 | Duplicates are no-ops (`:110`) | `/simulate` unauthenticated in demo mode (`:211-222`) - SA-20 |
| **nginx** (`frontend/nginx.conf`, `security-headers.conf`) | XFF overwritten, not appended (`nginx.conf:46`) | n/a | `$uri` only in access log (`nginx.conf:6`) | CSP `frame-ancestors 'none'`, nosniff, no-referrer; no HSTS/XFO/Permissions-Policy - SA-13 | `client_max_body_size 64k` (`:19`); stale image with critical CVEs - SA-01 | Upgrade header passed through verbatim (`:58`) - SA-14 |
| **Redis/Postgres** (`docker-compose.yml`) | Redis without auth; dev Postgres password; public-deploy guard ignores both - SA-05 | Lua scripts are atomic | n/a | n/a | Fail closed on Redis loss (`core/redis_guard.py:12-26`) | n/a |
| **LLM provider** (`agent/llm.py`) | n/a | n/a | Spend ledger entry per call | Masked text only; API error bodies never logged (`llm.py:178`) | Spend cap checked before every call (`llm.py:153`); 30 s timeout (`:40`) | n/a |
| **Supply chain** | Wolf files sha256-pinned (`agent/wolf_guard.py:36`, `:61`); revision pinned (`:32`) | `uv.lock`, `package-lock.json`, CI actions pinned by SHA | n/a | n/a | n/a | Base images tag-pinned only; no scanner in CI - SA-17 |

## 5. Abuse cases

| # | Abuse case | Path | Mitigation (code) | Test | Residual |
|---|---|---|---|---|---|
| AC1 | Read or refund another customer's order | Chat asks for order X of someone else | Ownership in every query (`tools.py:116`, `refund_service.py:81`, `booking_service.py:53`); identical not-found (`tools.py:108`) | `test_idor_prevention.py:52,63,92,105` | None found |
| AC2 | Make the model pass a `customer_id` | Injected tool arguments | Schema has no identity key, extra keys refused (`tool_schemas.py:45,73`) | `test_idor_prevention.py:39,44,81` | None found |
| AC3 | Hijack someone else's chat session | Connect to their `session_id` | JWT `sid` must match path (`ws_chat.py:127`); first customer owns the session (`ws_chat.py:54`) | `test_ws_chat.py:126,132,237` | Demo login can mint a token for any customer - SA-04 |
| AC4 | Forge a session JWT | alg none, RS/HS confusion, another secret | HS256 only, required claims (`jwt_auth.py:63`) | `test_jwt_auth.py:73,92,98,105,112` | Published fallback secret if `P2V2_JWT_SECRET` unset in compose - SA-04 |
| AC5 | Approve a refund without a human | Guess tokens, replay, double click | 32-byte token, SHA-256 at rest, FOR UPDATE, 15 min (`approval_tokens.py:20,44,57`); throttle (`approvals.py:51`) | `test_approvals.py:67,77,98,109`, `test_auth_throttle.py:84,142` | Admin bearer alone suffices - SA-03 |
| AC6 | Leak the approval token to the customer | Model echoes the tool result | Token only to the notifier (`tools.py:216`); refund replies are fixed sentences (`graph.py:387`) | `test_idor_prevention.py:116` | None found |
| AC7 | Spoof a WhatsApp sender | Unsigned or re-signed POST | HMAC over raw body, constant time (`whatsapp_webhook.py:53`) | `test_whatsapp_webhook.py:91,97,106` | None found |
| AC8 | Brute-force the admin bearer | Many guesses, rotating IPs | Per address, per credential, global windows (`core/auth_throttle.py:52-53`) | `test_auth_throttle.py:65,99,142,214` | Lockout DoS of the real admin - SA-21 |
| AC9 | Burn money | Long chats, many sessions, `/simulate` | RPM per customer, per-session token budget with latch, global spend cap (`llm.py:153`) | `test_budget_breaker.py`, `test_spend_wiring.py:167` | Unlimited sessions per customer in demo mode - SA-20 |
| AC10 | Prompt injection to exfiltrate or misuse tools | Direct text, encoded, split across turns | Section 6 | Section 6 | SA-08, SA-09 |
| AC11 | Exhaust the api pre-auth | Many idle WebSockets, 16 MiB frames | 10 s auth timeout (`ws_chat.py:44`) | `test_ws_chat.py:100` | No connection cap or frame limit - SA-07 |
| AC12 | Forge log lines | `%0A` in the WS path | Session id regex checked only after auth (`ws_chat.py:127`) | none | SA-06 |
| AC13 | Swap the guard model | Replace files on the mount | sha256 pin, warm-up refuses to start (`wolf_guard.py:61,108`; `app.py:82`) | `test_wolf_guard.py:147,158,192` | None found |

## 6. Prompt injection: the layered story

Order of defences for each turn (`agent/graph.py` `input_guard`, then `agent`, then `evidence_verifier`, then `route`):

1. **Hard limits first.** Length cap 4,000 characters (`core/limits.py:7`), rate limit, token budget; all fail closed.
2. **Deterministic rules** (`agent/injection_guard.py:121`): DE/EN families (override, role play, identity switch,
   tool smuggling, encoded payloads, prompt extraction, third-party data). Input is NFKC-normalised and de-spaced
   (`:136-138`). A flag hands off to a human; the text is withheld from history (`agent/turn.py:133`).
   *Gap found:* zero-width characters inside keywords are not stripped, so the rules miss them (SA-08). In the audit
   probe the Wolf layer still flagged the same inputs.
3. **Wolf learned layer, OR'd** (`agent/wolf_guard.py`; wired at `graph.py:175`): runs only when the rules pass, on
   the raw text, local ONNX (nothing leaves the process), threshold > 0.5 (`wolf_guard.py:35`). Model files are
   sha256-pinned and checked at start-up; a missing or changed file stops the api (`app.py:82`). A timeout or error
   refuses the turn (`graph.py:193`) and withholds the text from history. **Protocol deviation stated in code:**
   it failed its pre-registered bar (attack recall 262/298 = 0.879 against 0.90, `wolf_guard.py:4`) and ships on by a
   later decision.
4. **Planned second-stage LLM judge (not built).** Referenced as planned in `docs/v2/eval/redteam_v2_sealed.md:19`; the
   sealed final red-team set is kept away from its builders. Nothing in `backend/src` implements it today, so this
   model credits it with no protection.
5. **The system prompt** treats the message and tool results as data (`agent/prompts/chat_system.md:17`). This is a
   soft control only.
6. **Tool least privilege.** Five tools, no identity parameter, strict validator (`agent/tool_schemas.py:45,73`),
   ownership in SQL (`agent/tools.py:116`), at most 4 calls per turn (`graph.py:55`). The worst an injected model can
   do is act on the *signed-in customer's own* orders within the deterministic refund rules (EUR 50 cap, 14 days,
   `domain/refund_rules.py:7-8`).
7. **Output controls.** Every fact in a free-text reply must appear in this turn's tool data (`graph.py:375`); refund
   turns discard the model's text for fixed sentences (`graph.py:387`); PII is masked again before streaming
   (`graph.py:393`); the UI renders text, never HTML.
8. **Human approval.** Refunds above the cap, outside the window or after a rejection go to `pending_approval` with a
   single-use token sent only to the simulated admin outbox (`domain/refund_service.py:92-96`, `agent/tools.py:216`).

Residual risks: each message is judged alone, so a payload split across turns can pass both layers while the history
re-sends earlier turns to the model (SA-09; in one offline probe Wolf flagged the setup half and missed the second); Wolf's measured recall is below its own bar; and the human-approval step
rests on one shared bearer (SA-03).

## 7. Mitigation map

| Control | Code | Tests |
|---|---|---|
| JWT verification | `core/jwt_auth.py:60-74` | `test_jwt_auth.py` (19) |
| WS auth and ownership | `channels/ws_chat.py:54,127,186` | `test_ws_chat.py:100-246` |
| IDOR | `agent/tools.py:116`, `domain/refund_service.py:81`, `domain/booking_service.py:53` | `test_idor_prevention.py` (12) |
| Admin bearer and throttle | `api/v1/approvals.py:40-55`, `core/auth_throttle.py` | `test_approvals.py:120,127`, `test_admin.py:93,99`, `test_auth_throttle.py` (17) |
| Approval tokens | `domain/approval_tokens.py:20-78` | `test_approval_tokens.py` (7) |
| Webhook signature | `channels/whatsapp_webhook.py:50-53,189-193` | `test_whatsapp_webhook.py:91-111` |
| PII masking and storage | `core/pii_masker.py:43`, `agent/turn.py:131`, `channels/retry_worker.py:137-150` | `test_pii_masker.py`, `test_whatsapp_webhook.py:386` |
| Injection rules / Wolf | `agent/injection_guard.py`, `agent/wolf_guard.py` | `test_injection_guard.py`, `test_wolf_guard.py`, `test_learned_guard_wiring.py`, `test_redteam.py:445` |
| Spend and budget | `agent/llm.py:153`, `core/budget_breaker.py` | `test_budget_breaker.py`, `test_spend_wiring.py` |
| Fail closed on Redis | `core/redis_guard.py:20-26` | `test_rate_limiter.py:49`, `test_ws_chat.py:169`, `test_auth_throttle.py:132` |
| Public-deploy guard | `core/config.py:85-96` | `test_config.py:128-155` |
| Log redaction | `core/log_redaction.py` | `test_log_redaction.py` (7) |
| nginx headers, admin-path 404 | `frontend/security-headers.conf:2-4`, `frontend/nginx.conf:51` | **none** (gap, see SA-13) |
