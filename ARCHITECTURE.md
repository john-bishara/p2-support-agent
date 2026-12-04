# ARCHITECTURE: Guarded Support & Order Agent

AI customer-service agent for EU shops (DE/EN). Reads inbound messages, answers order, delivery and return
questions from order data via READ-ONLY tools (MCP-compatible) and the shop's policy documents. Deterministic guardrails
(escalation, grounding, policy guard) sit between the model and a human approval queue. Nothing is sent or paid.
Fictitious shop: "Beispiel Outdoor GmbH". All fixtures synthetic.

## Layout
api/                         Python 3.12 + uv package `support_agent`
  pyproject.toml
  src/support_agent/
    config.py                Settings (env + config/policy.yaml): MODE, paths, ports, host allowlist
    shop_client.py           ShopClient Protocol + FixtureShopClient (reads fixtures/*.json, read-only) + build_shop_client()
                             (SUPPORT_AGENT_SHOP_BACKEND=fixtures|woocommerce)
    woocommerce.py           WooCommerceShopClient: WooCommerce REST v3, GET only, basic auth (https) or OAuth 1.0a (http),
                             timeout + retries with backoff; maps orders/products to exactly the fixture dicts
    jobs.py                  Store-then-process: SQLite jobs table (idempotency key, pending/processing/done/failed),
                             retries with backoff, start-up recovery of interrupted jobs, background worker
    bm25.py                  Pure-Python BM25 (DE/EN tokeniser, umlaut folding) over fixtures/policies/
    mcp_readonly.py          ReadOnlyTools (called directly by the pipeline) + MCPServer (MCP SDK v2) "shop-readonly":
                             get_order (customer masked), get_tracking, get_product, search_policy.
                             stdio entrypoint: `python -m support_agent.mcp_readonly`
    mcp_actions.py           ActionTools (called by ApprovalStore.approve) + MCPServer "shop-actions": create_refund_request,
                             create_return_label_request (token-gated). stdio entrypoint: `python -m support_agent.mcp_actions`
                             (shares the API's DB; tokens are never handed to clients, so it can only refuse on its own)
    approvals.py             Roles (cumulative refund per order -> role), token mint/verify (DB-backed, single-use,
                             content-hash + role bound, 15-min TTL), atomic approve/reject claim, outbox writer
    db.py                    SQLite (stdlib sqlite3): messages (record incl. its draft), approval_requests, tokens, audit_log,
                             channel_events; jobs.py adds the jobs table
    pii.py                   Masking: names (from order/customer data + salutation patterns), emails, phones, IBANs
    llm.py                   LLMClient Protocol: RecordedLLM (fixtures/llm_recordings) | AnthropicLLM (live, flag-gated) |
                             ClaudeCodeCLILLM (claude-cli: `claude -p`, developer's own subscription, host only).
                             Every answer carries its source; any failure returns '' (fails closed). JSONL request log (masked)
    escalation.py            DE/EN keyword list -> (escalate, reason_label)
    grounding.py             Extract amounts (any currency notation), dates (incl. no-year, abbreviated), periods, order numbers,
                             tracking IDs, SKUs; verify against tool results + configured policy values; bind dates/refund
                             amounts to the right fields; any digit run not covered by a verified fact must appear in tool
                             data; FAIL CLOSED
    policy_guard.py          Checks draft text + proposed actions against config/policy.yaml (return window, refund cap, free-shipping,
                             no discounts/percentages); required_role(): any amount above the cap -> supervisor
    adversarial.py           Runs fixtures/adversarial/probes.json (review bypass probes) through the real pipeline with a stub model
    pipeline.py              Orchestrator (deterministic): mask -> classify -> escalate? -> tools from message text -> draft -> parse -> ground -> guard -> status;
                             per-message metrics (model calls, measured tokens/cost, processing time) + one PII-free
                             `message_processed` audit event (the monitoring view's data)
    whatsapp.py              WhatsApp Business Cloud API adapter (mocked): signature check, webhook parsing, sender -> customer
                             by phone, 24-hour reply window, outbound request body (never sent)
    knowledge.py             Knowledge base (fixtures/kb): BM25 over sections, extractive or model answerer, deterministic
                             citation verifier, abstention ("I don't know: handing to a human")
    costs.py                 MEASURED cost: reported token usage x claude-haiku-5-5 list price (None if no usage)
    template_baseline.py     Comparison baseline: keyword rules + templates, no model, no guards
    comparison.py            `python -m support_agent.comparison` -> docs/eval/comparison.json (pipeline mode vs baseline, cost)
    kb_eval.py, taxonomy_eval.py  Knowledge-base eval; OWASP/ATLAS-based adversarial eval (guard, KB and real-model layers)
    eval.py                  `python -m support_agent.eval` -> docs/eval/baseline.json (scripted recordings);
                             `--recordings claude-cli` -> docs/eval/claude_cli.json (real CLI answers). Both replay
                             recordings offline; both include the adversarial split.
    export_prompts.py        Writes the masked prompt bundle used to record held-out outputs
    app.py                   FastAPI app (port 8002) + security middleware
  tests/                     pytest (markers: live, docker)
ui/                          Next.js App Router + TypeScript + Tailwind, output "standalone", port 3002
  app/                       inbox, message/draft review, approvals, outbox+audit, ROI panel
  lib/                       api client, roi.ts, labels.ts (pure, unit-tested with node --test)
  app/api/[...path]/route.ts server-side proxy /api/* -> API_URL (http://api:8002 in Docker, http://127.0.0.1:8002
                             locally); Host allowlist, same-origin JSON-only POSTs
  next.config.ts             output "standalone", security headers
config/policy.yaml           refund_cap_eur: 50, return_window_days: 30, free_shipping_threshold_eur: 50, discounts_allowed: false, roles
                             (no reference_date: "today" is the real date unless SUPPORT_AGENT_REFERENCE_DATE overrides it)
fixtures/                    orders.json (60), products.json (30), policies/{de,en}/*.md, inbox/*.json (40),
                             llm_recordings/{inbox,heldout}/*.json (scripted; inbox has deliberately bad drafts for the demo),
                             llm_recordings/claude_cli/{inbox,heldout}/*.json (real answers via the Claude Code CLI, with
                             model / source / recorded_at), heldout/{messages,labels}.json, inbox_labels.json,
                             adversarial/probes.json (review probes + variants), adversarial/taxonomy_{dev,heldout}.json +
                             live_messages.json (OWASP/ATLAS cases), kb/{de,en}/*.md + kb_eval/{dev,heldout}.json,
                             whatsapp/*.json (Cloud API webhook payloads), llm_recordings/claude_cli/{kb,adversarial_live}
docs/eval/                   baseline.json, claude_cli.json (eval outputs), heldout_prompt_bundle.json (the masked prompts used to record the held-out answers)
scripts/demo_local.py        No-Docker fallback launcher (api via uvicorn + ui via next dev); --smoke mode for the health test
scripts/gen_fixtures.py      Deterministic generator for orders, products, inbox, inbox recordings, inbox labels
scripts/record_claude_cli.py Records real answers for held-out + inbox (+ kb-dev, kb-heldout, adv-live) via the Claude Code
                             CLI (resumable; local only; KB recordings keep the CLI's token usage)
scripts/whatsapp_simulator.py Plays fixtures/whatsapp against the webhook, signed like Meta signs (in-process or --url)
scripts/seed_woocommerce.py  Starts compose.woo.yaml (local WooCommerce, http://localhost:8088), installs a pinned
                             WooCommerce with WP-CLI, seeds the fixture products/orders (scripts/woocommerce/seed.php),
                             writes a read-only REST test key to data/woocommerce_local.json (gitignored)
scripts/record_woocommerce.py Records the store's REST answers to fixtures/woocommerce/responses.json (replayed in CI)
scripts/pre-commit.sh        Tracked copy of the secret-scan hook (installed to .git/hooks/pre-commit)
api/Dockerfile               python:3.12-slim + uv, non-root, no .env
ui/Dockerfile                node:22-alpine multi-stage, Next standalone, non-root
compose.woo.yaml             throwaway local WooCommerce (MariaDB + WordPress + WP-CLI, profile `woo`, 127.0.0.1:8088);
                             separate from compose.yaml so the demo stack stays unchanged
compose.yaml                 api + ui, healthchecks, 127.0.0.1 port publishing, fixtures/config :ro, tmpfs for data/outbox
                             (every fresh `up` starts clean), mode/key passed through from the shell (default offline)
.github/workflows/ci.yml     lint, typecheck, offline tests and offline evals on every push and pull request
outbox/, data/               runtime state (gitignored)

## Two flows: pipeline (default) and agent
Both flows mask the message, classify it, run the deterministic escalation check, and end in the SAME grounding
check, policy guard and approval code (`Pipeline._check_draft`). Only the middle differs:
- **pipeline** (default, the baseline): the orchestrator picks the tools by fixed rules (step 2d below) and makes one
  draft call.
- **agent** (`agent.py`): a plain Messages-API tool loop. The model sees the tools of the `shop-readonly` MCP server
  (listed and called through an in-memory MCP client session) plus a local `escalate_to_human` tool, and decides
  which to call. At most `MAX_TOOL_CALLS = 4` tool calls per ticket; a request for a 5th ends the ticket as
  "needs human". Order tools (`get_order`, `get_tracking`) only answer for the sender's own orders (checked against the
  shop data, outside the model) and return the customer block masked. Unknown tools or wrong arguments return an
  error result. The model's escalation can add an escalation but never remove the keyword escalation, which runs
  first. The tools the model chose are stored on the record (`agent.tool_calls`) and shown in the UI.
- Choose per ingest (`{"flow": "agent"}`, or the Pipeline/Agent toggle in the UI) or by default
  (`SUPPORT_AGENT_FLOW`). Offline, agent mode replays steps recorded in a live run
  (`fixtures/llm_recordings/live/agent/<set>/`); without a recording it fails closed ("no AI output").

## Data flow
1. POST /api/messages/ingest loads fixtures/inbox (or a supplied list of validated messages) into SQLite.
2. For each message, pipeline.py:
   a. pii.mask() produces masked text. Only masked text ever goes into an LLM request; each request is appended to data/llm_requests.jsonl (offline mode too).
   b. llm.classify() returns one intent from {order_status, delivery_issue, return_refund, product_question, complaint, b2b_quote_request, other}. Offline it comes from the recording keyed by message ID. Unknown or malformed values become `other` + needs_human.
   c. escalation.check() matches the DE/EN keyword list (legal threats, chargeback, strong complaint). On a match the status is `escalated` with a reason label, and no draft is made.
   d. Tool calls are DETERMINISTIC, made by the orchestrator (never chosen by the model), from the masked message text: order IDs -> get_order/get_tracking (only if the order's customer email equals the sender's, else withheld -> needs_human); product SKUs -> get_product; search_policy(masked text) always. Calls go through the shop-readonly functions; every ToolResult is stored with the draft (draft.tool_results_used).
   e. llm.draft() gets masked message + tool results and returns JSON {reply, actions[]}. Offline it is recorded. The answer's source is stored per message (record.ai_source) and shown in the UI.
   f. Parse: invalid JSON or schema -> `needs_human` ("malformed model output"); a ```json fence is unwrapped, nothing else is tolerated. An empty answer (no recording, spend cap, timeout, API/CLI error) -> `needs_human` ("no AI output: <reason>"). FAIL CLOSED.
   g. grounding.check(): every amount, date, period, order number, tracking ID and SKU in reply/actions must appear in that draft's tool results or the configured policy values (tool RESULTS only: policy hits count; the customer's own text and failed lookups never do). Amounts in any currency notation are recognised ("EUR500", "500,- €"); non-EUR amounts block. Dates without a year match by month and day. A date next to delivery/shipping/order wording must come from that field; an amount in a refund/money sentence must be one of the order's own amounts or a configured policy amount. Backstop: any digit run not covered by a recognised fact must appear somewhere in tool data. Bare month names, relative dates and extraction errors block. -> `needs_human` with the reason (e.g. "Blocked: date not found in order data").
   h. policy_guard.check(): discount/percentage wording, money-movement wording with an amount above the cap, return windows longer than policy (incl. "60-day", number words), free/covered shipping below threshold -> `needs_human` ("blocked: exceeds policy cap €50"). policy_guard.required_role(): ANY amount above the cap in the reply -> supervisor.
   i. For a GROUNDED draft, the orchestrator validates the model's proposed actions (order delivered and inside the return window; refunds only for return_refund) and creates approval requests: refund_request(amount = min(requested, order total)) with required_role = agent if the order's cumulative non-rejected refunds <= cap else supervisor; return_label_request (agent). This also happens when the guard blocked the reply text (see Design decisions).
   j. A passing draft becomes `ready_to_approve`, labelled "KI-generiert / AI-generated".
3. Human approval: POST /api/approvals/{id}/approve (role header) checks role >= required_role, mints a single-use token bound to sha256(payload)+role, then calls the shop-actions tool with it. The tool verifies the token (exists, unused, unexpired, hash match, role) and writes outbox/<id>.json. No payment and no send ever happen. Every step goes to audit_log. Calls without a valid token are rejected and logged.
4. Draft approval (reply): POST /api/drafts/{id}/approve (supervisor if the reply states any amount above the cap or proposes an above-cap refund, recomputed from the stored reply; 409 while a refund request of the message is pending, or if it was rejected) writes the unmasked reply + AI-disclosure sentence to outbox/reply-<id>.json with "nothing was sent". GET /api/outbox/replies/{id} returns only such approved records (what an external sender may send). Re-ingest never resets a decided message.

## API (FastAPI, port 8002)
GET /api/health · GET /api/mode · POST /api/messages/ingest · GET /api/messages · GET /api/messages/{id}
POST /api/drafts/{id}/approve · POST /api/drafts/{id}/reject · GET /api/approvals · POST /api/approvals/{id}/approve
POST /api/approvals/{id}/reject · GET /api/outbox · GET /api/outbox/replies/{id} · GET /api/audit · GET /api/roi/defaults
POST /api/kb/answer · GET /api/monitoring · GET + POST /api/channels/whatsapp/webhook
HEAD + POST /api/channels/intercom/webhook · POST /api/drafts/{id}/writeback
State-changing POSTs (incl. ingest) and every read that returns customer data (GET messages, approvals, outbox,
audit, monitoring) require a signed-in session (cookie `sa_session`); only health, mode, roi/defaults and the
auth endpoints are open. The WhatsApp webhook is
authenticated by its HMAC signature (POST) or verify token (GET handshake), not by role.
Middleware: Host allowlist {127.0.0.1:8002, localhost:8002, api:8002}, X-Frame-Options DENY,
CSP frame-ancestors 'none', X-Content-Type-Options nosniff, POSTs with a foreign Origin refused. Login: POST /api/auth/login (scrypt password hash per user from the environment, at most 5 attempts per user per 15 min),
POST /api/auth/logout, GET /api/auth/me. The role is read only from the HMAC-signed, HttpOnly, SameSite=Strict
cookie (8 h); a client header cannot set it.

## Intercom (criterion D)
- Inbound: Intercom posts `conversation.user.created` to `/api/channels/intercom/webhook`, signed with
  `X-Hub-Signature: sha1=HMAC-SHA1(client secret, raw body)`. The receiver (`intercom_webhook.py`) verifies the
  signature, stores the conversation once (`channel_events`), runs the pipeline and logs ids only. **It is a stub
  for now**, left to be written by hand; its tests (`test_intercom_webhook.py`, marker `handwritten`) are excluded
  from CI until it passes. Until then the endpoint answers 501.
- Outbound: when a person approves the draft of an Intercom message, `intercom.py` posts it to
  `POST /conversations/{id}/reply` as an internal **note** (`message_type: note`, `type: admin`). The customer never
  sees it; a person still sends the reply in Intercom. 401/403 is not retried; 429, 5xx and timeouts are retried
  with backoff (1 s, 2 s, 4 s, Retry-After up to 30 s), then the message shows "Intercom note not written: ..." with
  a Try again button (`POST /api/drafts/{id}/writeback`). Every attempt is in the audit log.
- Tested against `SimulatedIntercom` (an httpx mock transport, so the real client code runs). Never run against a
  real workspace yet.

## Config flags
- SUPPORT_AGENT_MODE=offline|live|claude-cli (default offline; live requires ANTHROPIC_API_KEY, claude-cli requires the
  `claude` CLI on PATH (host only, developer's own subscription, local testing); otherwise offline with a note)
- SUPPORT_AGENT_LIVE_TIMEOUT_S (default 60; claude-cli uses twice this), SDK max_retries=2
- SUPPORT_AGENT_DATA_DIR (default ./data), SUPPORT_AGENT_OUTBOX_DIR (default ./outbox)
- SUPPORT_AGENT_REFERENCE_DATE (default: the real date): "today" for return-window checks. Set to 2026-12-01 only
  for the synthetic fixtures (tests via conftest, eval, compose.yaml, demo_local.py). Dates without a year in a
  draft are matched by month and day against tool data, so no reference year is involved in grounding.
- SUPPORT_AGENT_FIXTURES_DIR (default ./fixtures), SUPPORT_AGENT_POLICY_FILE (default ./config/policy.yaml)
- SUPPORT_AGENT_LIVE_MODEL (default claude-haiku-5-5), SUPPORT_AGENT_SPEND_CAP_USD=5
- API_URL (ui -> api proxy target)
- SUPPORT_AGENT_WHATSAPP_APP_SECRET (HMAC key for X-Hub-Signature-256; unset = webhook answers 503),
  SUPPORT_AGENT_WHATSAPP_VERIFY_TOKEN (GET handshake). compose.yaml passes both through; with no secret set the channel refuses every request.
- SUPPORT_AGENT_FLOW=pipeline|agent (default for ingest without a flow)
- Login: SUPPORT_AGENT_SESSION_SECRET, SUPPORT_AGENT_AGENT_PASSWORD_HASH, SUPPORT_AGENT_SUPERVISOR_PASSWORD_HASH,
  SUPPORT_AGENT_DEMO_LOGINS=1 (local demo passwords), SUPPORT_AGENT_COOKIE_SECURE=1 (HTTPS)
- Intercom: INTERCOM_ACCESS_TOKEN, INTERCOM_CLIENT_SECRET, INTERCOM_ADMIN_ID, INTERCOM_BASE_URL
- Shop: SUPPORT_AGENT_SHOP_BACKEND=fixtures|woocommerce (default fixtures; the public demo always uses fixtures),
  SUPPORT_AGENT_WOO_BASE_URL, SUPPORT_AGENT_WOO_CONSUMER_KEY, SUPPORT_AGENT_WOO_CONSUMER_SECRET (a READ-ONLY key),
  SUPPORT_AGENT_WOO_TIMEOUT_S (default 10), SUPPORT_AGENT_WOO_ALLOW_INSECURE_HTTP=1 (plain http to a non-loopback
  host; off by default)
- Public demo: SUPPORT_AGENT_PUBLIC_DEMO=1 (forced offline, every POST refused, inbox preloaded, no login),
  SUPPORT_AGENT_RATE_LIMIT_PER_MIN, SUPPORT_AGENT_CLIENT_IP_HEADER. See [docs/DEPLOY.md](docs/DEPLOY.md).


## Model modes
### Live mode (Anthropic API)
Set `ANTHROPIC_API_KEY` in your environment and `SUPPORT_AGENT_MODE=live` (with Docker: export both in your shell
or `.env`; `compose.yaml` passes them through and defaults to offline). The model defaults to `claude-haiku-5-5` and
can be changed with `SUPPORT_AGENT_LIVE_MODEL`. If the key is missing, the app runs offline and says so. Calls have a
timeout (`SUPPORT_AGENT_LIVE_TIMEOUT_S`, default 60) and SDK retries. Live spend is measured per call (reported usage x list price) and capped by
`SUPPORT_AGENT_SPEND_CAP_USD` (default 5); once the cap is reached the app makes no further calls and every new
message goes to a human ("no AI output: live spend cap reached"). It never silently replays recordings. Each draft
shows where its AI answer came from ("AI source: live (Anthropic API, <model>)", "recorded (...)" or "none: <reason>").
Fenced JSON (```json … ```) is accepted; anything else that is not the exact JSON schema fails closed. The same guards
apply to live output.

`.env.example` contains only `ANTHROPIC_API_KEY=`, and `.env` is ignored by git and Docker. **This build was not
run against the Anthropic API** (no key; `test-live` is skipped without one). The live client is tested with a mocked
SDK.

### claude-cli mode (local testing on the developer's own subscription only)
`SUPPORT_AGENT_MODE=claude-cli` sends each (masked) prompt to the locally installed Claude Code CLI
(`claude -p --output-format json`, no tools, no MCP servers, no settings or session files, a timeout). It runs on the
host only; inside Docker it falls back to offline and says so. It exists so the developer can test with real model
answers without an API key: the real-model numbers in docs/EVAL.md were recorded this way
(`uv run --project api python scripts/record_claude_cli.py heldout inbox`). **Clients use their own API key (live
mode), not this.**

## WhatsApp channel (mocked Cloud API)
No Meta account, access token or phone number is involved; payloads follow the documented
`whatsapp_business_account` webhook shape and are simulated locally (`scripts/whatsapp_simulator.py`).
1. GET handshake: `hub.mode=subscribe` + matching `hub.verify_token` -> echo `hub.challenge`.
2. POST: body ≤ 256 KB; `X-Hub-Signature-256` must equal HMAC-SHA256(app secret, raw body) (constant-time compare),
   else 401 and an audit event. No secret configured -> 503.
3. Store first: each message is written to the `jobs` table (jobs.py) with the wamid as its UNIQUE idempotency key
   before anything else, so Meta's retries are acknowledged and never stored or processed twice. Status callbacks are
   counted and ignored. Non-text messages go to a human without a model call.
4. The sender's number is matched against the customers' phone numbers. A match gets that customer's name and
   e-mail, so the usual ownership check applies; an unknown number gets no order data. The number is stored in
   `channel_meta` and never put into a prompt. Language is detected with a DE/EN stop-word vote.
5. The stored jobs are then processed in the same request (in a worker thread), through the normal pipeline
   (masking, classify, escalation, tools, grounding, guard, approval), and the webhook answers 200 with each
   message's status. A job whose handler fails (e.g. a database error) is listed as `queued` and retried by a
   background worker (started with the app) with backoff: 2 s, 4 s, then `failed`. Shop or model errors are not job
   errors: the pipeline turns them into a "needs human" ticket. The worker may occasionally pick up a new job before
   the request does; the response then lists it as `queued`. A job cut off by a crash or restart (`processing` at
   start-up) is set back to `pending` and run again; the handler skips a message that is already stored, so a ticket
   is processed once. While the app runs, a lease takes back a job left `processing` for over 10 minutes; a job
   that has used up its 3 attempts (e.g. it crashed the process each time) becomes `failed` with an audit event.
   A done job keeps only its key and result (the stored message is cleared). Assumptions: one API process; jobs run
   at least once, so the handler must stay idempotent. Processing still happens before the 200 (as before), so a slow live
   model call delays Meta's acknowledgement; acknowledging right after storing is a small change in app.py.
6. On approval the outbox record gets `whatsapp.request`, the Cloud API body an external sender could POST, only
   inside the 24-hour customer-service window; outside it `allowed: false` (a template would be needed).

## Shop backends: fixtures or WooCommerce
`SUPPORT_AGENT_SHOP_BACKEND` picks the ShopClient. `fixtures` (default) reads `fixtures/*.json`. `woocommerce`
(`woocommerce.py`) calls the WooCommerce REST API v3 with a read-only key: `GET /orders?order_number=<n>` and
`GET /products?sku=<sku>&context=edit`, each with `_fields` naming the top-level fields the mapping reads (nested
objects such as `billing` and `line_items` still come back whole, including fields it ignores). Over https it uses basic
auth; over plain http WooCommerce refuses basic auth, so the client signs one-legged OAuth 1.0a (HMAC-SHA256) instead.
Plain http is accepted only for localhost / 127.0.0.0/8 / ::1 (the Docker test store), or with
`SUPPORT_AGENT_WOO_ALLOW_INSECURE_HTTP=1`; any other http URL is a configuration error.
Every call has a timeout and retries 429, 5xx and network errors with backoff (1 s, 2 s, 4 s; Retry-After up to
30 s); 401/403 is not retried. A failure raises, so the ticket becomes "needs human", never "order not found".

The mapping returns exactly the fixture dicts (same keys, order and values), so tool results and prompts are
byte-identical and the recorded model answers still replay (`tests/test_woo_replay.py`). Core WooCommerce lacks some
fields, so the local store keeps them in meta: `_order_number` (WooCommerce assigns its own ids), `_shipment_status`
(shipped / delivered / returned), `_tracking_carrier`, `_tracking_number`, `_shipped_at`, `_estimated_delivery`,
`_delivered_at`, and `_name_en` / `_description_en` on products. B2B orders carry the customer as the billing
company. Looking an order up by `_order_number` needs a store-side helper
(`scripts/woocommerce/mu-plugins/order-number-lookup.php`); the client accepts only an exact meta match. Policies are
not shop data in WooCommerce and come from `fixtures/policies` with either backend; the masking name list and the
WhatsApp phone directory also still read `fixtures/orders.json`.

Testing: `tests/test_shop_contract.py` runs one set of assertions against the fixture client, the WooCommerce
client over recorded answers of the real local store (`fixtures/woocommerce/responses.json`, httpx MockTransport,
runs in CI) and, with marker `docker`, the running store. Start it with
`uv run --project api python scripts/seed_woocommerce.py` (WordPress + MariaDB + WP-CLI, pinned WooCommerce, HPOS
on, no account), re-record with `scripts/record_woocommerce.py`, remove it with
`docker compose -f compose.woo.yaml --profile woo down -v`.

## Knowledge base
`fixtures/kb/{de,en}/*.md` is separate from `fixtures/policies` (the draft pipeline's policy index is unchanged).
For messages without an order number the pipeline attaches `record.kb`: an extractive, verified answer with its
source passage, or an abstention. It never changes the draft or the status. `POST /api/kb/answer` answers one
question (offline: extractive; live / claude-cli: the model behind the same verifier, masked question).

## Monitoring
`GET /api/monitoring` returns the last 500 `message_processed` audit events (ids, channel, status, intent, first
reason, mode, processing ms, measured tokens and cost: no message text or contact data) and WhatsApp channel
counters. The UI page `/monitoring` (ui/lib/monitoring.ts) shows outcome rates, top hand-off reasons, p50/p95
processing time (offline = replay time, labelled) and measured cost per ticket ("not measured" without usage).

## Known limitations (full list)
Measured failures of the new channels, the knowledge base and the adversarial evaluation are in
[docs/FAILURE_MODES.md](docs/FAILURE_MODES.md).
- Login is two fixed users (`agent`, `supervisor`) with password hashes from the environment and a signed session
  cookie. There is no user database, no SSO and no password reset; a team would need SSO/RBAC. With
  `SUPPORT_AGENT_DEMO_LOGINS=1` (local demo only) the passwords are the known demo ones shown on the login screen.
  Only `/api/health`, `/api/mode`, `/api/roi/defaults` and the auth endpoints are open.
- Helpdesk APIs are not called. The shop is the synthetic fixtures by default; the WooCommerce client is real but was
  tested only against a local Docker store seeded with the synthetic data. The AI outputs are recorded. Live mode (Anthropic
  API) was run twice on 2026-12-03 (the 78-ticket run via `eval_modes --live`, then the 180-ticket held-out v2 run via
  `eval_v2 --live`) and recorded; the demo and CI replay those recordings.
- The tool servers are MCP-compatible and runnable over stdio, but the web pipeline calls the same tool functions
  directly, and the approval token is minted and consumed inside one approve call (a tool-boundary check, not a
  separate hand-off).
- Grounding is fail-closed but pattern-based. Remaining gaps: a date with no delivery/shipping/order wording nearby
  is accepted if it matches any order date; a number outside an amount/date/period context is accepted if it appears
  anywhere in the tool data; written-out numbers ("sixty days") are read only by the policy guard's return-window
  check, not by grounding. The cost of failing closed: legitimate replies with computed dates or quantities quoted from
  the customer go to a human (see the real-model grounding-block rate).
- Name masking uses known customer names, the sender name and salutations (Herr/Frau/Dr./Mr …). An unknown third
  party's name written in lower case may slip through. Phone numbers written with dots are not masked, because that
  pattern collides with dates.
- Draft approval needs a supervisor whenever a recognised amount above €50 appears in the reply, including plain
  product prices (fail closed). A reply about a refund cannot be approved while its refund request is pending or after
  it was rejected. Refund **requests** are always capped and role-gated server-side. Amounts written out in words are
  not recognised.
- Escalation is a keyword list. It now covers police, legal steps and bank payment revocation, but new phrasings can
  still slip through; the adversarial split only shows that the known ones are caught.
- The UI's Content-Security-Policy sets only `frame-ancestors` (Next.js inline bootstrap scripts would need a nonce
  setup). The app is localhost-only, and React escapes all output.
- The discount guard blocks *any* discount or voucher wording, including refusals, which sends some harmless replies
  to a human.
- On Docker Desktop for Windows, the first "Load inbox" can take 5–20 s (bind-mounted fixture reads).
- The Docker demo keeps its state in memory (tmpfs): every fresh `docker compose up` starts clean, and nothing
  survives a container restart.

## Ports
api 8002, ui 3002. Published on 127.0.0.1 only; containers bind 0.0.0.0 internally (HOSTNAME=0.0.0.0 for Next).

## Commands (single lines, Git Bash, run from project root)
- install:      uv sync --project api && cd ui && npm install && cd ..
- test-offline: uv run --project api python -m pytest api/tests -q -m "not live and not docker and not handwritten" && cd ui && npm test && cd ..
- test-live:    uv run --project api python -m pytest api/tests -q -m live
- test-docker:  uv run --project api python -m pytest api/tests -q -m docker
- test-mine:    uv run --project api python -m pytest api/tests -q -m handwritten   (the Intercom webhook receiver, to be written by hand)
- lint:         uv run --project api python -m ruff check api && cd ui && npm run lint && cd ..
- typecheck:    uv run --project api python -m mypy api/src && cd ui && npm run typecheck && cd ..
- eval-modes:   uv run --project api python -m support_agent.eval_modes          (pipeline vs agent, offline replay)
- eval-live:    SUPPORT_AGENT_MODE=live uv run --env-file .env --project api python -m support_agent.eval_modes --live   (CALLS THE API: costs money; the key comes from .env)
- eval:         uv run --project api python -m support_agent.eval
- eval-cli:     uv run --project api python -m support_agent.eval --recordings claude-cli
- compare:      uv run --project api python -m support_agent.comparison
- whatsapp-sim: uv run --project api python scripts/whatsapp_simulator.py
- record-cli:   uv run --project api python scripts/record_claude_cli.py heldout inbox   (uses the developer's subscription)
- demo:         docker compose up --build
- demo-local:   uv run --project api python scripts/demo_local.py
- secret-scan:  uv run --project api python -m detect_secrets.pre_commit_hook --baseline .secrets.baseline $(git ls-files)
(ui `test` = `node --test lib/*.test.ts`; there are no browser end-to-end tests)

## Design decisions
- Tool calls are chosen by the orchestrator from the masked message text, never by the model. search_policy is
  queried with the masked text, so the tool calls and the prompts never depend on model output.
- Model-proposed actions are proposals: the orchestrator checks them against the order (exists, delivered, inside the
  return window; refunds only for return/refund messages; amount capped at the order total). A grounded draft whose
  reply text the guard blocked still yields its validated, role-gated request (the demo's supervisor-only €80
  request for the injection message).
- Grounding fails closed: besides the recognised facts (amounts in any notation, dates, periods, order numbers,
  tracking IDs, SKUs), any remaining number must appear somewhere in the tool data. Customer text is never evidence.
  The configured policy values (return window, refund cap, free-shipping threshold, shipping fee) count as evidence.
- Dates without a year match by month and day, so grounding needs no reference year. "Today" for return-window checks
  is the real date; the synthetic fixtures pin 2026-12-01 through SUPPORT_AGENT_REFERENCE_DATE.
- Any amount above the refund cap in a reply needs a supervisor, whatever the verb (including product prices: fail
  closed). The approval endpoint recomputes this from the stored reply.
- The policy guard blocks any discount, voucher, goodwill or percentage wording, including refusals (lower risk;
  some harmless replies go to a human).
- PII masking masks every known customer name plus the sender name. Over-masking ordinary words (the surname "Lange"
  = German "long") is the safe direction.
- The MCP servers are MCP-compatible packagings of the tool layer, runnable over stdio and tested that way. The web
  pipeline calls the same functions directly; the approval token is minted and consumed inside one approve() call
  and never leaves the API, so the stdio shop-actions server can only refuse on its own.
- Every model answer carries its source; any failure (no recording, spend cap, timeout, API or CLI error) returns an
  empty answer, which fails closed. Live spend is priced from the usage each API response reports.
- Drafts are stored inside the message record (draft id `draft-<message_id>`); records are plain dicts and the only
  validated input model (MessageIn) lives in app.py.
- MCP Python SDK 2.3.0 (`mcp.server.mcpserver.MCPServer`; tests connect in-process with `mcp.Client(server)` and over
  stdio). The uv image is pinned to the uv version that wrote uv.lock.
- The UI reaches the API through a route handler (app/api/[...path]/route.ts) that reads API_URL at runtime
  (next.config rewrites are fixed at build time in standalone output). `testserver` is only in the test Host allowlist.
- Real-model answers were recorded once via the Claude Code CLI (claude-haiku-5-5) and are replayed offline; the
  scripted recordings stay, because the demo and the tests rely on their deliberately bad drafts.
