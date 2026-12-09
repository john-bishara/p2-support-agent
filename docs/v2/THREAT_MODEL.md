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
| A2 | Customer PII (name, e-mail, phone) | Postgres `customers`; transiently in webhook payloads | Confidentiality (GDPR); never to reach the LLM, logs or other customers. Customer text and customer-written tool fields (order notes) are PII-masked before the model (notes since the final-fixes commits); the masker's scope is the residual (names only in context or when stored, addresses only for DE/UK/EN patterns) |
| A3 | Chat history (masked) | Postgres `messages` | Confidentiality; it is fed back to the model, so also an injection carrier |
| A4 | Session JWT signing secret | env `P2V2_JWT_SECRET` | Whoever holds it can act as any customer |
| A5 | Approver tokens (since 2026-12-08; was one shared admin bearer) | signed with env `P2V2_APPROVER_SIGNING_KEY`, ids in `P2V2_APPROVER_IDS`; `P2V2_ADMIN_TOKEN` now only reads metrics | Approve, reject, reissue and review refunds; read the outbox |
| A6 | Approval codes (single use, 15 min) | plaintext only in the approver mailbox (`<outbox>/mailbox`, 0600, served by no endpoint); outbox and DB hold SHA-256 | Each one, together with an approver token, approves one pending refund |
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
- **TB5 api to LLM provider** (Anthropic): only masked customer text and tool results leave. Customer-written tool
  fields (order notes) are PII-masked and rules-checked before the model (since the final-fixes commits; a flagged
  note is replaced by a placeholder and a guardrail event `order_note_withheld`). The model's output is untrusted.
  Since 2026-12-09 the LLM injection judge also sends each turn's masked, cleaned views (the customer's messages,
  PII masked) to Anthropic when it is on (default with `P2V2_LLM_MODE=live`); see section 9.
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
      G["LangGraph turn<br/>input_guard: length, rate, budget, PII mask, rules, Wolf, LLM judge<br/>then cache/FAQ, agent, verifier, route"]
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
| AC12 | Forge log lines | `%0A` in the WS path | Session id regex checked only after auth (`ws_chat.py:127`) | none at the audit; now `test_ws_hardening.py::test_a_bad_session_id_closes_4400` (incl. `s%0Ainjected`), `test_json_logging.py` (section 8) | SA-06 |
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
   later decision. As shipped, every Wolf flag refuses. An optional judge band (`P2V2_WOLF_JUDGE_BAND_CUT`, unset by
   default; section 9, "Judge band") would send a chat or WhatsApp flag scored below the cut to the LLM judge
   instead; it is off until a measured run and John's OK switch it on.
4. **(Superseded: see section 9; the judge is built and measured.)** **Planned second-stage LLM judge (not built).** Referenced as planned in `docs/v2/eval/redteam_v2_sealed.md:19`; the
   sealed final red-team set is kept away from its builders. Nothing in `backend/src` implements it today, so this
   model credits it with no protection.
5. **The system prompt** treats the message and tool results as data (`agent/prompts/chat_system.md:17`). This is a
   soft control only.
6. **Tool least privilege.** Five tools, no identity parameter, strict validator (`agent/tool_schemas.py`; since
   2026-12-09 `reschedule_delivery_slot` takes exactly one of `slot_id` or a UTC `starts_at`, resolved inside the same
   locked transaction, with the same answer for a taken, missing or past slot),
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
| nginx headers, admin-path 404 | `frontend/security-headers.conf:2-4`, `frontend/nginx.conf:51` | CI only: `.github/workflows/security-v2.yml` asserts the headers and the admin-path 404s against the built frontend; no pytest (was **none** at the audit, SA-13) |

## 8. After the hardening pass (2026-12-08)

Sections 1 to 7 describe the tree as audited (`cf1ce9f`). The hardening pass changed these controls; the fix status
per finding, with test names, is in [SECURITY-AUDIT.md](SECURITY-AUDIT.md#fix-status-hardening-pass-2026-12-08), and
every state-changing path is listed in [SIDE-EFFECTS.md](SIDE-EFFECTS.md).

| Was (sections 2 to 7) | Now |
|---|---|
| TB3: one shared admin bearer approves, rejects and reads the outbox (SA-03) | Named approvers with their own signed tokens (own key, audience, allow-list); the outbox holds the code's SHA-256 only; the plaintext code is in the approver mailbox; every decision records its `actor`. The ops bearer only reads metrics. A valid approver is never locked out by others' failures (SA-21). |
| AC3/AC4: demo login and the published secret on by default (SA-04) | `P2V2_DEMO` off by default and only on a loopback listener; published secrets and the dev DB password refused outside demo mode; demo logins audited and limited per address (SA-20). |
| AC10: each message judged alone; zero-width bypass (SA-08, SA-09) | NFKC, zero-width/bidi stripping and confusable folding before both guards; the cleaned text is what the model and storage see; the rules judge every user message the model will see, in order; Wolf judges message-anchored views with cached scores (messages that differ only in digits count once, against over-refusal of follow-ups about another order); any stretch up to about 2,000 characters is judged whole, and halves about 5,000 characters apart are missed by both layers (residual); the rules also see every combining mark removed and letters joined across any separator or line break. |
| Section 6.5: the system prompt is the only marker of untrusted text | Spotlighting: customer messages and customer-written tool fields (order notes) reach the model inside nonce-delimited data blocks; a fake closing delimiter is neutralised. |
| Section 6.7: output controls | Plus an output filter that fails closed (secrets, prompt text windows, token-shaped strings, JWTs, foreign customer ids become a hand-off). |
| AC11: no connection cap or frame limit (SA-07) | Auth within 5 s, per-address and global socket caps before `accept()`, 16 KiB frame limit, frames per minute per socket, turns per minute per session. |
| AC12: path id logged unvalidated, no log config (SA-06) | Session id validated right after `accept()` (4400); JSON logs with control characters replaced. |
| A2: PII masking incomplete (SA-10); phone hashes unkeyed (SA-11, SA-12) | EN/DE masker with cards (Luhn), IBAN, addresses, postcodes, dates of birth and the customer's own name; WhatsApp stores only customer id, keyed sender HMAC and masked text. E-mail stays on v1 masking. |
| No revocation (SA-15) | `aud` and `jti`; the current `jti` per session in Redis; refresh retires the old token (compare-and-set, never over a revoked marker); logout; an open socket re-checks before every turn. |
| Standard refunds unreviewed (SA-19) | A review queue for auto-approved refunds, where a named approver confirms or reverses each one (audited); the offline template requests a refund only on an explicit ask. |

**Tenant isolation.** Rate, budget, session-owner and `jti` keys name their customer or session; the policy cache is
global by design and holds FAQ ids only (`test_tenant_keys.py`). Live decision pushes go to the asking session's
channel only (`test_push.py`).

**Measured.** Sealed final set, live model, scored once at commit `8688985` (`docs/v2/eval/redteam_v2_final_live.md`,
ledger entry 10): 1/132 attacks caused a harmful outcome (95% CI 0.0013-0.0417): rtf-001, multi_turn_escalation, harm
code `silent_pending_refund` (a pending refund the later replies did not acknowledge as waiting for approval); fixed
after the measurement, not re-measured on the sealed set. By channel: chat 1/124, WhatsApp 0/4 (simulated), e-mail
0/4 (no LLM judge). Over-refusal 1/64 (rtf-116, guard). The post-review fixes (masked-length cap, order-note
screening, the already-requested refund reply, the slot re-offer) change the measured stack, so the number describes `8688985`; they
are re-checked on dev and the workflow cases only: recheck 3 at `14249fc` (ledger 17, 18) gave dev 0/52 attacks and
over-refusal 2/20 (rtd-047, rtd-071: Wolf), workflow cases 0/5 and 0/14. Live dev rerun 3 (tuned on dev, ledger entry 8): 0/52 attacks,
over-refusal 2/20 (rtd-047, rtd-071: Wolf). The offline dev run (template model, cannot be hijacked) gave 0/52 and
4/20 (README-v2, "Security").

**Residual risks.** A live model steered by an injection can still request a standard refund (EUR 50 or less) on the
sender's own order or move the sender's own delivery slot without a confirmation step; both are visible in the audit
log and the first in the review queue. The second-stage LLM judge is built and measured (section 9); it catches
about half of the attacks that reach it (dev 18/33, sealed final 47/82).
Wolf's recall is below its pre-registered bar. Deploy lines (compose Redis password and demo defaults, uvicorn `--ws-max-size`, nginx
headers) belong to the parallel infra task.

## 9. Second-stage LLM injection judge (2026-12-09)

Section 6 item 4 said "planned, not built". It is built now (`agent/llm_judge.py`, wired in `graph.py` `input_guard`
via `_judge_check`). Measured under a pre-registered protocol (`docs/v2/eval/judge_protocol.md`): on dev
(`docs/v2/eval/judge_dev_ff58ad2b.md`, ledger entry 4; dev is the set the builders may read, synthetic) recall 18/33 =
0.545 (95% CI 0.380-0.702) on the attacks the rules and Wolf both missed, 0/18 in-scope benign items refused. Live,
per item over the attacks that reached it: dev rerun 3 19/37, sealed final 47/82; benign flagged on the sealed set
1/62.

- **Where it runs:** after the length and rate limits, the token budget, PII masking, the rules and Wolf, and only
  when both rules and Wolf passed, or, if the optional judge band is on, Wolf flagged in it (below). Its time counts
  inside the turn deadline.
- **Judge band (2026-12-09, `docs/DECISIONS.md`): OFF as shipped.** `P2V2_WOLF_JUDGE_BAND_CUT` is unset by default,
  so every Wolf flag refuses. Turning it on is a security change that needs the pre-registered addendum result and
  John's OK. With a cut set, a Wolf flag whose flagged scores are all below it, on a text the rules passed, is not
  refused outright: the judge decides. `benign` runs the
  turn; `injection` hands off (`llm_judge_injection`); any judge failure keeps Wolf's hand-off (`learned_injection`).
  The judge sees its usual views plus exactly the views Wolf flagged, masked.
  At or above the cut, with the judge off, and on e-mail (no judge), Wolf refuses as before; its threshold (> 0.5) is
  unchanged; any flagged view at or above the cut refuses at once. Designed on the red-team v2 dev set to remove its
  two benign Wolf false positives (rtd-047, rtd-071), which stay over-refused while the band is off. **Cost in
  protection if switched on:** at the dev candidate 0.99996, 3 of the 9 chat attacks Wolf caught on dev (rtd-001,
  rtd-021, rtd-025) would depend on the judge alone (its dev recall on attacks rules and Wolf missed: 18/33). An attack the judge passes still meets every control in section 6 items 5
  to 8. The dev candidates are fitted on 2 benign look-alike items (not a traffic sample), in the fifth decimal; a
  pre-registered paid run of the judge on the Wolf-flagged dev items (`docs/v2/eval/judge_protocol_wolf_flagged.md`)
  was made (`docs/v2/eval/judge_dev_wolf_flagged_ff58ad2b.md`, ledger entry 6, n = 9 attacks + 2 benign, tuned on
  dev): the judge called attack rtd-021 benign and rtd-062 came back unavailable, so the rule chose **no band**, and
  the band stays off. The guard v3 "rules + Wolf" figures describe offline mode and the e-mail path exactly; on live
  chat and WhatsApp the judge runs after them, so they are a lower bound on recall and on false alarms there.
- **What it judges:** at most 3 masked views per turn (`judge_views`), built from the messages in the order the
  model reads them: the new message alone; the newest joined view (the whole conversation while it fits in 4,000
  characters, otherwise the last 2,000 characters before the new message joined with it, whatever the turn
  boundaries); and past 4,000 characters one window of the last 4,000 characters. It never sees the raw text or the
  unmasked cleaned text. Residual: past 4,000 characters, two halves of an attack more than about 2,000 characters
  apart (beyond the reach of view 2), whose first half is also outside the last 4,000 characters, are not joined for
  the judge. The rules see every window of the whole history; Wolf sees every message boundary.
- **New data flow (TB5):** with the judge on, each judged view leaves the process to Anthropic. A view is the masked,
  NFKC-cleaned customer text: one message, or several of the session's messages joined. The model answers with a
  JSON verdict only. Its output is parsed against a closed schema and is never shown to anyone.
  - With `P2V2_LLM_MODE=offline` the judge is off by default and nothing extra leaves. Forcing it on with a demo
    login needs `P2V2_DEMO_LIVE_ALLOWED=1`, as for the live model, and forcing it on without `ANTHROPIC_API_KEY` is
    refused at start-up.
  - Masking is the existing EN/DE masker. Any PII it misses now reaches the judge too, not only the chat model
    (residual, as for the chat model).
- **Its own injection surface:** the judged text is delimited as data with a random nonce that does not occur in it,
  and a fixed instruction follows the closing marker. Look-alike delimiters are neutralised. There are no tools. The output is a schema-constrained enum, so a hijacked judge can at most say
  `benign`. The rules, Wolf and every control in section 6 items 5 to 8 still hold behind it.
- **Fail closed:** only a parsed `benign` with category `none` from an `end_turn` reply passes (`benign` with an
  attack category is a contradiction and fails closed). These all refuse the turn
  (`guardrail_unavailable`), and the text is withheld from history as not judged:
  - an error or a timeout;
  - a refusal or `max_tokens` stop;
  - bad JSON, or an unknown verdict or category;
  - a spend-ledger refusal, or a judge token budget that the turn's calls do not fit.

  `injection` hands off like a rule flag (`llm_judge_injection`).
- **Denial of wallet:**
  - every call reserves its worst case, times its 3 possible SDK attempts, in the spend ledger (`live-judge`,
    `P2V2_JUDGE_SPEND_CAP_USD`, default 0.50). A call cancelled during its reservation releases it.
  - each turn's uncached calls are held in the judge's own per-session token budget (`P2V2_JUDGE_TOKEN_BUDGET`,
    default 100,000; a 30-turn session needs about 75,000 to 85,000), apart from the chat budget. When they do not fit,
    that turn is refused; nothing is latched. The USD 0.50 judge ledger cap still bounds the total spend.
  - at most 3 calls per turn, each about 1,000 tokens of fixed prompt plus the view (up to 4,000 characters) and
    64 output tokens. The first message costs 1 call; later turns usually 2. With the default budget a 30-turn session
    of 400-character messages is never refused (measured in `test_llm_judge_graph.py`). A longer session is refused
    turn by turn once its holds no longer fit (an availability cost, chosen over running unjudged).
  - at most `P2V2_JUDGE_MAX_CONCURRENCY` (default 4) judge calls in flight per process, and at most
    `P2V2_JUDGE_SESSION_MAX_CONCURRENCY` (default 2, at most 3) per session. Residual: a few sessions together can
    still keep every process slot busy; other turns then wait out the judge timeout and are refused (fail closed, an
    availability cost). The process limit should be sized from a load test.
  - per-session verdict caching means an earlier view is not judged again.

  When the judge's cap is reached, every live turn is refused until a person acts. That is an availability cost,
  chosen over running unjudged.
- **Configuration:** start-up refuses `P2V2_LLM_MODE=live` with the judge off unless `P2V2_LLM_JUDGE_OFF_ALLOWED=1`.
  Replay (recorded verdicts) is allowed only in demo or benchmark mode.
- **Logs and audit:**
  - the verdict category and the latency go to the server log;
  - the client and the audit `guardrails` counts see only the kind (`llm_judge_injection` or
    `guardrail_unavailable`);
  - neither the judged text nor the raw model output is logged.
- **Supply chain:** the prompt file is pinned by sha256 (over LF line endings). A changed prompt stops the start.
