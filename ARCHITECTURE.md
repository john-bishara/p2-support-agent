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
    shop_client.py           ShopClient Protocol + FixtureShopClient (reads fixtures/*.json, read-only)
    bm25.py                  Pure-Python BM25 (DE/EN tokeniser, umlaut folding) over fixtures/policies/
    mcp_readonly.py          ReadOnlyTools (called directly by the pipeline) + MCPServer (MCP SDK v2) "shop-readonly":
                             get_order (customer masked), get_tracking, get_product, search_policy.
                             stdio entrypoint: `python -m support_agent.mcp_readonly`
    mcp_actions.py           ActionTools (called by ApprovalStore.approve) + MCPServer "shop-actions": create_refund_request,
                             create_return_label_request (token-gated). stdio entrypoint: `python -m support_agent.mcp_actions`
                             (shares the API's DB; tokens are never handed to clients, so it can only refuse on its own)
    approvals.py             Roles (cumulative refund per order -> role), token mint/verify (DB-backed, single-use,
                             content-hash + role bound, 15-min TTL), atomic approve/reject claim, outbox writer
    db.py                    SQLite (stdlib sqlite3): messages (record incl. its draft), approval_requests, tokens, audit_log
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
    pipeline.py              Orchestrator (deterministic): mask -> classify -> escalate? -> tools from message text -> draft -> parse -> ground -> guard -> status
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
                             adversarial/probes.json (review probes + variants)
docs/eval/                   baseline.json, claude_cli.json (eval outputs), heldout_prompt_bundle.json (masked prompts given to subagent B)
integrations/n8n/support_agent.workflow.json
scripts/demo_local.py        No-Docker fallback launcher (api via uvicorn + ui via next dev); --smoke mode for the health test
scripts/gen_fixtures.py      Deterministic generator for orders, products, inbox, inbox recordings, inbox labels
scripts/record_claude_cli.py Records real answers for held-out + inbox via the Claude Code CLI (resumable; local only)
scripts/pre-commit.sh        Tracked copy of the secret-scan hook (installed to .git/hooks/pre-commit)
api/Dockerfile               python:3.12-slim + uv, non-root, no .env
ui/Dockerfile                node:22-alpine multi-stage, Next standalone, non-root
compose.yaml                 api + ui, healthchecks, 127.0.0.1 port publishing, fixtures/config :ro, tmpfs for data/outbox
                             (every fresh `up` starts clean), mode/key passed through from the shell (default offline)
.github/workflows/ci.yml     lint, typecheck, test-offline (written, not run)
outbox/, data/               runtime state (gitignored)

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
   i. For a GROUNDED draft, the orchestrator validates the model's proposed actions (order delivered and inside the return window; refunds only for return_refund) and creates approval requests: refund_request(amount = min(requested, order total)) with required_role = agent if the order's cumulative non-rejected refunds <= cap else supervisor; return_label_request (agent). This also happens when the guard blocked the reply text (D7).
   j. A passing draft becomes `ready_to_approve`, labelled "KI-generiert / AI-generated".
3. Human approval: POST /api/approvals/{id}/approve (role header) checks role >= required_role, mints a single-use token bound to sha256(payload)+role, then calls the shop-actions tool with it. The tool verifies the token (exists, unused, unexpired, hash match, role) and writes outbox/<id>.json. No payment and no send ever happen. Every step goes to audit_log. Calls without a valid token are rejected and logged.
4. Draft approval (reply): POST /api/drafts/{id}/approve (supervisor if the reply states any amount above the cap or proposes an above-cap refund, recomputed from the stored reply; 409 while a refund request of the message is pending, or if it was rejected) writes the unmasked reply + AI-disclosure sentence to outbox/reply-<id>.json with "nothing was sent". GET /api/outbox/replies/{id} returns only such approved records (the n8n send path). Re-ingest never resets a decided message.

## API (FastAPI, port 8002)
GET /api/health · GET /api/mode · POST /api/messages/ingest · GET /api/messages · GET /api/messages/{id}
POST /api/drafts/{id}/approve · POST /api/drafts/{id}/reject · GET /api/approvals · POST /api/approvals/{id}/approve
POST /api/approvals/{id}/reject · GET /api/outbox · GET /api/outbox/replies/{id} · GET /api/audit · GET /api/roi/defaults
State-changing POSTs (incl. ingest) and every read that returns customer data (GET messages, approvals, outbox,
audit) require X-Demo-Role (review fix 9); only health, mode and roi/defaults are open.
Middleware: Host allowlist {127.0.0.1:8002, localhost:8002, api:8002}, X-Frame-Options DENY,
CSP frame-ancestors 'none', X-Content-Type-Options nosniff, POSTs with a foreign Origin refused. Role header X-Demo-Role ∈ {agent, supervisor} (self-asserted, demo only).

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


## Model modes
### Live mode (Anthropic API)
Set `ANTHROPIC_API_KEY` in your environment and `SUPPORT_AGENT_MODE=live` (with Docker: export both in your shell
or `.env`; `compose.yaml` passes them through and defaults to offline). The model defaults to `claude-haiku-5-5` and
can be changed with `SUPPORT_AGENT_LIVE_MODEL`. If the key is missing, the app runs offline and says so. Calls have a
timeout (`SUPPORT_AGENT_LIVE_TIMEOUT_S`, default 60) and SDK retries. Live spend is estimated per call and capped by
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

## n8n integration
`integrations/n8n/support_agent.workflow.json`: an authenticated webhook triggers an HTTP call to the ingest API. A
**Wait** node then waits for approval in the agent UI. After that, the workflow fetches the approved reply record
from the API and sends only that record. A test checks that no send node can be reached without passing the Wait node.
**Structure-tested, not import-tested in n8n.**

## Known limitations (full list)
- The roles (`X-Demo-Role: agent | supervisor`) are **self-asserted, demo only**: any caller can claim
  "supervisor". Every state change and every read that returns customer data (messages, approvals, outbox, audit)
  requires the header, but the header is not authentication. Production needs SSO/RBAC. Only `/api/health`,
  `/api/mode` and `/api/roi/defaults` are open.
- Shop and helpdesk APIs are stubbed. The data is synthetic and the AI outputs are recorded. Live mode (Anthropic
  API) was not run in this build; real model answers come from one recorded Claude Code CLI run.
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
- install:      uv sync --project api && npm --prefix ui install
- test-offline: uv run --project api python -m pytest api/tests -q -m "not live and not docker" && npm --prefix ui test
- test-live:    uv run --project api python -m pytest api/tests -q -m live
- test-docker:  uv run --project api python -m pytest api/tests -q -m docker
- lint:         uv run --project api python -m ruff check api && npm --prefix ui run lint
- typecheck:    uv run --project api python -m mypy api/src && npm --prefix ui run typecheck
- eval:         uv run --project api python -m support_agent.eval
- eval-cli:     uv run --project api python -m support_agent.eval --recordings claude-cli
- record-cli:   uv run --project api python scripts/record_claude_cli.py heldout inbox   (uses the developer's subscription)
- demo:         docker compose up --build
- demo-local:   uv run --project api python scripts/demo_local.py
- secret-scan:  uv run --project api python -m detect_secrets.pre_commit_hook --baseline .secrets.baseline $(git ls-files)
(ui `test` = `node --test lib/*.test.ts`; ui e2e (optional) = `npx playwright test`)

## Decisions
- D1 (Step 2) Held-out subagent A was also given read access to fixtures/orders.json, products.json and policies/: refund/role labels depend on real order totals. It was NOT given ARCHITECTURE/TASKS/code.
- D2 (Step 2) Inbox labels for the eval's inbox split are generated with the fixtures (fixtures/inbox_labels.json). They are written by the builder, so only the held-out split is an independent measure.
- D3 (Step 3) MCP Python SDK resolved to v2.3.0: servers use `mcp.server.mcpserver.MCPServer`; tests connect in-process with `mcp.Client(server)` (the v1 `create_connected_server_and_client_session` no longer exists).
- D21 (review fix 7) The MCP servers are MCP-compatible packagings of the tool layer, runnable over stdio and tested that way (`test_mcp_stdio.py`). The web pipeline does NOT go through an MCP connection: it calls `ReadOnlyTools` / `ActionTools` directly (same functions). The approval token is minted and consumed inside one `approve()` call; it guards the tool boundary (the stdio `shop-actions` server can only refuse, because tokens never leave the API), it is not a separate human hand-off.
- D4 (Step 3) `models.py` dropped: the only validated input (MessageIn) lives in app.py; records are plain dicts. Drafts are stored inside the message record (draft id `draft-<message_id>`) instead of a separate drafts table.
- D5 (Step 3) search_policy is queried with the masked message text (not the intent), so the tool calls never depend on model output and the held-out prompt bundle is complete before classification.
- D6 (Step 3) PII masking masks every known customer name (all orders) plus the sender name. Over-masking ordinary words (e.g. the surname "Lange" = German "long") is the safe direction. The PII test checks each sender's name only inside that sender's own LLM requests, and skips non-alphabetic name parts ("e.V.").
- D7 (Step 3) Model-proposed actions are validated by the orchestrator (order exists, delivered, inside return window; refunds only for return_refund intent; amount capped at the order total) and become approval requests even when the reply text is blocked. This yields the demo's single supervisor-gated €80 request for the injection message.
- D8 (Step 3) The policy guard blocks ANY mention of discounts/vouchers/coupons/goodwill (not only promises): CPU-light, lower-risk choice; negated mentions also go to a human.
- D9 (Step 3) `testserver` is not in the default Host allowlist; only the test settings add it.
- D10 (Step 3) UI -> API proxy is a route handler (app/api/[...path]/route.ts) reading API_URL at runtime, not next.config rewrites (which are fixed at build time in standalone output).
- D11 (Step 3) uv image pinned to ghcr.io/astral-sh/uv:0.13.9 to match the local uv that wrote uv.lock.
- D12 (Step 3) The PII test was refined twice (sender names only within that sender's requests; non-alphabetic parts skipped). The masking code was not loosened.
- D13 (Step 3, corrected in Step 8) Held-out exposure, in full: (a) while spot-checking the prompt bundle the builder saw part of one masked held-out message (ho-003); (b) in Step 6 the builder printed the eval's per-message mismatches, which include expected actions for ho-016, ho-022 and ho-027, inspected ho-027's recorded reply, and fixed the no-year date parser (D17). That fix was driven partly by a held-out mismatch (msg-021 in the inbox showed the same bug) and moved the held-out grounding-block rate from 0.04 to 0.0. The held-out split is therefore no longer fully blind for the grounding metric.
- D14 (Step 3) Review/security fixes and rejected findings are logged in docs/SECURITY.md (R1-R14, S1-S7).
- D15 (Step 4) security-auditor ran as a general-purpose agent with the identical brief: project agents created mid-session are not loadable (LESSONS).
- D16 (Step 5) Live mode's spend estimate uses assumed prices (USD 1 / 5 per MTok in/out, labelled ESTIMATE in llm.py); unused in this run (no key).
- D17 (Step 6) Grounding false positive found while checking eval mismatches: a price ending a sentence ("€4.90.") was parsed as a no-year date (day 4, month 90) and failed closed. The no-year dd.mm. pattern now needs valid day/month ranges and skips currency-adjacent numbers (regression tests added). Held-out grounding-block rate went from 0.04 to 0.0.
- D19 (Step 8) Step 3.1 tools: superpowers TDD was followed as a practice (red tests first, Step 2) but the superpowers skills were not invoked; context7 was not used — library APIs (MCP SDK 2.3.0, Next 16) were checked against the installed packages instead (probe script, node_modules/next/dist/docs). superpowers:verification-before-completion was invoked at the end of Step 8.
- D20 (Step 8) /code-review ran inline (Skill tool, medium); its 6 findings were fixed (see docs/SECURITY.md). Earlier notes calling it user-only were wrong.
- D18 (Step 6) UI: one evidence-ledger per draft (backend returns grounding.facts with the backing tool); the planned row entrance animation was removed because rows stayed invisible in background/headless tabs.
- D22 (review fixes) Fail-closed backstop: after all recognised facts are verified, any remaining digit run in a reply must appear somewhere in the tool data; percentages are left to the policy guard (all blocked). Customer text is never evidence, so quantities repeated from the customer (held-out ho-021, ho-026) now go to a human.
- D23 (review fixes) The configured policy values (return window, refund cap, free-shipping threshold, shipping fee) are evidence ("policy_config"): stating the 30-day window is grounded even when BM25 misses that policy section. Found while checking which recorded drafts the new backstop blocked (held-out ho-010/013/015 and inbox msg-007/023); disclosed in the README.
- D24 (review fixes) Any amount above the cap in a reply needs a supervisor, whatever the verb; this deliberately reverses the earlier /code-review exception for product prices.
- D25 (review fixes) Real-model answers: recorded once via the Claude Code CLI (claude-haiku-5-5, 2026-12-01) into fixtures/llm_recordings/claude_cli/ and evaluated offline (docs/eval/claude_cli.json). The scripted recordings stay, because the demo and tests rely on their deliberately bad drafts. No guard was changed after the real-model results were seen.
- D26 (review fixes) Build-process logs (TASKS.md, docs/STATE.md, RETRO.md, BUDGET.md, PREFLIGHT.md, docs/setup/ and the .claude/ agent and skills, including the Setup run 1/2 proposal logs) were moved out of the repository into the author's private build log; git history keeps them.
