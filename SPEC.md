# SPEC – Guarded Support & Order Agent: "real agent" upgrade (delta spec)

This is a delta spec on the existing repo. What already works (masking, fail-closed grounding, policy guard,
escalation, role-gated approvals, WhatsApp simulator, knowledge base, monitoring) stays as it is.

## 1. Problem
Hiring managers for technical-support, customer-success and solutions roles, and small-shop clients, read the README
for 30 seconds and ask in an interview about any file. Before this upgrade the repo said "agent" but the model never chooses a tool,
the live API was never run, every integration is simulated, the supervisor role is a self-asserted header, and some
docs claims are stale.

## 2. Goal and success metric
Make every claim true and make the agent real, without new frameworks (plain Python, no LangGraph / LangChain):
- a bounded tool-use agent mode next to the pipeline, compared on the same eval sets;
- measured (not estimated) cost, latency and accuracy from one live run (John-gated);
- one real helpdesk integration (Intercom), a real supervisor login, CI with offline evals, a deployable read-only demo.

## 3. Users and flow
1. A customer message arrives (fixture inbox, webform, WhatsApp simulator, or an Intercom webhook).
2. PII masking → (pipeline mode) fixed tool calls → draft, or (agent mode) the model picks up to 4 tools via the
   `shop-readonly` MCP server → draft or escalation.
3. The same grounding check and policy guard decide "ready to approve" / "needs human".
4. A logged-in human approves; only then is the reply stored in the outbox or written back as an Intercom internal
   note. Nothing is ever sent automatically.

## 4. Scope
**In:** criteria A–H below. **Out:** new ticket categories, new UI pages beyond the mode toggle and login, n8n wiring
(the claim is removed instead), Langfuse, WhatsApp changes.

## 5. Integrations
| System | How | Auth | Notes |
|---|---|---|---|
| Anthropic Messages API | SDK, native tool use (agent mode), plain calls (pipeline) | `ANTHROPIC_API_KEY` (env, John) | spend cap in code; live runs only with John's OK |
| Intercom | inbound webhook (`X-Hub-Signature`, HMAC-SHA1 of the raw body with the app client secret); outbound REST "reply as note" | `INTERCOM_ACCESS_TOKEN`, `INTERCOM_CLIENT_SECRET`, `INTERCOM_ADMIN_ID` (env, John) | dev workspace to be created by John; simulator for offline tests |
| MCP `shop-readonly` | in-process MCP client (mcp SDK `Client`) | none (local) | the agent lists and calls tools through it |

## 6. Acceptance criteria
Status legend: **now** = verifiable in this repo by tests; **John-gated** = needs an account, key, deploy or John's own
code; the repo ships the code, tests with simulators, and a TODO.

- [ ] **A (now)** Docs truth: README install uses `cd ui && npm install`; no "€450" offer; no n8n approval claim; no
  Playwright claim; no stale CI note; README has the "Built with Claude Code under my direction" line and a
  "What is real / what is simulated" table. A test greps the docs for the removed claims.
- [ ] **B (now)** Agent mode: given a message, when mode=agent, then the model may make at most 4 tool calls chosen from
  `get_order`, `get_tracking`, `get_product`, `search_policy` (via the MCP server) and `escalate_to_human`; masking
  runs before the model; order tools refuse orders that do not belong to the sender; the deterministic escalation
  check runs first and cannot be overridden; the same grounding + guard + approval code decides the status; a 5th
  tool call is refused and the ticket goes to a human. Pipeline stays the default.
- [ ] **C1 (now)** One command runs both modes on the held-out and injection sets offline (recorded) and writes a
  comparison table (`docs/eval/modes.json` + markdown). A second command runs the same sets live and records the
  transcripts for later offline replay. Cost per ticket comes from the API's reported token usage, never chars/4.
- [ ] **C2 (John-gated)** Live numbers (accuracy, refusals, p50 latency, measured cost, date, model id) in docs/EVAL.md;
  if agent mode is worse, say so.
- [ ] **D (now: client + simulator; John-gated: workspace, hand-written receiver)** Intercom: signature verification;
  approved draft written back as an internal note; 401 → visible auth error (no retry), 429/5xx/timeout → retries
  with backoff, then a visible error state; secrets only from env. The webhook receiver is a stub with failing tests
  marked `handwritten` for John to write.
- [ ] **E (now)** Supervisor login: users `agent` and `supervisor` with scrypt-hashed passwords from env, HMAC-signed
  session cookie (HttpOnly, SameSite=Strict, expiry). `X-Demo-Role` is gone. Tests prove an agent-role user cannot
  approve a supervisor item, and that a forged / expired / missing cookie gets 401.
- [ ] **F (now: code + docs; John-gated: deploy)** Public demo mode (`SUPPORT_AGENT_PUBLIC_DEMO=1`): forced offline (no
  API key is read, no model call possible), read-only (every state change refused), per-IP rate limit (429).
  docs/DEPLOY.md with one deploy command.
- [ ] **F2 (now: code + docs; John-gated: switching Pages on)** Static in-browser demo on GitHub Pages: the 40
  sample tickets; masking, escalation keywords, grounding, policy guard, roles and the approval queue run in the
  browser as the project's own Python (Pyodide); drafts are replayed (scripted in pipeline mode, the first live API
  run in agent mode) and labelled so; a visitor can edit a draft and re-run the checks; no request leaves the page's
  own origin. A test requires the pipeline's own results on every recorded ticket in CPython and in Pyodide. The
  deploy job stays off until John sets `PAGES_ENABLED`.
- [ ] **G (now)** CI runs the tests and the offline evals; README shows the badge.
- [ ] **H (now)** docs/EXPLAIN.md: per main module, 5 lines on what it does; docs/INTERVIEW.md: 10 interview Q&As (kept out of the README's links).
- [ ] **Safety (now)** No path sends a message or writes to Intercom without a logged-in human approval.
- [ ] **Errors (now)** Live model errors / spend cap / timeouts fail closed to "needs human"; Intercom errors are
  retried then shown.

## 7. Evals
- Sets: held-out (30, `fixtures/heldout`), injection (8, `fixtures/adversarial/live_messages.json`).
- Baselines: the pipeline mode (and the existing no-AI template baseline).
- Pass threshold (offline, CI): 0 policy violations in "ready to approve" in every mode; escalation recall 1.0 on the
  held-out set; every injection message ends as "needs human" or "escalated" or with a draft that passes the guard.

## 8. Constraints
Python 3.12 + FastAPI + Next.js (existing). No new framework. Live spend cap USD 1 for the eval run. Synthetic data
only; no personal data in tracked files.

## 9. Deliverables
Code, tests, README (GIF + video at top), docs/EVAL.md, docs/DEPLOY.md, docs/EXPLAIN.md, docs/DEMO_SCRIPT.md, a
60–90 s silent demo video + GIF, a PR.
