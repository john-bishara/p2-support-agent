# How the code works

For any technical reader who wants to check what the code does before trusting it. All Python is in
`api/src/support_agent/`. Plain Python, FastAPI and the Anthropic SDK; no agent framework. Each main module is
described in five lines, followed by what changed after the December 2026 review.

## The modules, five lines each

**pipeline.py** (the orchestrator)
1. Takes one customer message and runs it through fixed steps: mask → classify → escalate? → tools → draft → checks.
2. Two flows share every check: "pipeline" (code picks the shop lookups) and "agent" (the model picks them, agent.py).
3. Every draft goes through the grounding check and the policy guard before it can be "ready to approve".
4. Refunds and return labels become approval requests; nothing is executed here.
5. Every run is written to the audit log with ids, outcome, timing and measured cost, never message text.

**agent.py** (agent mode)
1. A manual tool-use loop on the Anthropic Messages API: the model may call the read-only shop tools.
2. The tools come from the existing MCP server (`mcp_readonly.py`), called in memory through the MCP client.
3. Hard limits: at most 4 tool calls and a 180-second deadline per ticket; over the limit means "needs human".
4. `GuardedTools` checks every call: an order is returned only if it belongs to the sender's e-mail address.
5. The model can also call `escalate_to_human`; any tool error or limit stops the loop and hands the ticket over.

**llm.py** (model clients)
1. Offline: recorded answers keyed by message id (the demo and CI run without a key).
2. Live: the Anthropic API with a timeout, SDK retries and a spend cap that is checked before every call.
3. Every live answer can be recorded with its token usage and latency, so it can be replayed offline later.
4. Any failure (missing recording, cap reached, timeout, API error) returns an empty answer.
5. An empty answer fails closed downstream: the ticket goes to a person.

**costs.py**
1. Cost per ticket is measured: input and output tokens reported by the API, times the list price.
2. Haiku 5.5 list price: USD 0.10 per million input tokens, USD 0.50 per million output tokens.
3. Recordings without token usage (the older Claude Code CLI ones) show "not measured".
4. No token count is ever guessed from the number of characters.
5. The monitoring page and the evals read these numbers.

**grounding.py**
1. Extracts every amount, date, order number and tracking id from a draft.
2. Each one must appear in the tool results that draft was given.
3. Anything not found blocks the draft ("invented fact").
4. Malformed model output also blocks it: the check fails closed.
5. This is what stops a model from inventing a delivery date or a refund amount.

**policy_guard.py**
1. Reads `config/policy.yaml` (refund cap €50, 30-day return window, free-shipping threshold, no discounts).
2. Blocks discounts, longer return windows, refunds above the order total, links, markup and e-mail addresses.
3. Decides the role a draft needs: any amount above the cap needs the supervisor.
4. Deterministic code, no model: the same draft always gets the same answer.
5. The approval endpoint recomputes the role from the stored text; it never trusts an earlier result.

**escalation.py** and **pii.py**
1. escalation: a German/English keyword list in three groups: legal threat, chargeback, strong complaint.
2. A match skips drafting entirely and routes the message to a person.
3. pii: masks names, e-mail addresses, phone numbers and IBANs before any text goes to a model.
4. The name is put back only locally, after the human approved the reply.
5. The model never sees who the customer is.

**approvals.py**, **mcp_actions.py**
1. Approval requests (refund, return label) wait in a queue until a person with the right role decides.
2. Approving mints a one-time token: random, stored hashed, expires, bound to the exact request and role.
3. The action tools (`shop-actions` MCP server) refuse any call without a valid token.
4. An approved call only writes a request file to `outbox/`: no money moves, nothing is sent.
5. Every approval, denial and action is in the audit log.

**auth.py** (login)
1. Two users, `agent` and `supervisor`; the user name is the role.
2. Passwords are stored as scrypt hashes in environment variables (standard library only).
3. Login sets a cookie "payload.signature" signed with HMAC-SHA256; HttpOnly, SameSite=Strict, 8 hours.
4. The server trusts the role only if the signature matches and the time has not run out; no client header counts.
5. At most five login attempts per user in 15 minutes (a correct password resets the count).

**intercom.py** and **intercom_webhook.py**
1. After a person approves the draft of an Intercom conversation, it is posted back as an internal note.
2. 401/403 is not retried; 429, server errors and timeouts are retried with backoff (1, 2, 4 s), then shown.
3. A failed write-back stays visible on the message with a "Try again" button; every attempt is audited.
4. `SimulatedIntercom` is a fake API (an httpx mock transport) so the real client code is tested offline.
5. The webhook receiver (verify the HMAC-SHA1 signature, store once, run the pipeline, log) is left to be written by hand (not written yet: a stub that answers 501).

**app.py** (the API)
1. FastAPI routes for messages, drafts, approvals, outbox, audit, monitoring, login and the two webhooks.
2. Middleware: Host allowlist, cross-origin POSTs refused, security headers.
3. Every read of customer data and every change needs a signed-in user.
4. Public demo mode: every POST refused, inbox preloaded, rate limit per visitor IP (`ratelimit.py`).
5. Nothing in the API sends a message or executes a payment.

**eval.py**, **eval_modes.py**, **comparison.py**
1. Replay the recorded answers on labelled sets: 30 held-out messages, the 40 demo messages, 8 injection e-mails.
2. Measure intent accuracy, escalation precision/recall, policy violations in "ready" drafts, cost and latency.
3. `eval_modes` puts pipeline and agent mode side by side; `--live` runs them on the API and records the answers.
4. `comparison` compares against a rules-and-templates baseline without a model.
5. CI runs them all and fails if a committed result in `docs/eval/` changes.

**semantic.py**
1. Two optional model checks, on with `SUPPORT_AGENT_SEMANTIC_CHECKS=1`; prompts in `prompts/escalation_check.md` and `prompts/claim_check.md`.
2. Escalation check: the model reads the masked ticket and says whether a person must take it; keywords OR model escalates.
3. Claim check: the model lists every promise in the draft with an exact quote from the order data or policy.
4. A promise counts as backed only if its quote really appears in that evidence; otherwise the draft is blocked.
5. No valid answer from either check sends the ticket to a person (fail closed).

**eval_v2.py**
1. Scores the fresh 180-ticket held-out set (`fixtures/heldout_v2`), 3 live runs per flow with both checks on.
2. Escalation is scored three ways: keyword rules alone, model check alone, and both together.
3. A larger judge model grades the drafts of run 1 (facts, resolved, invented promise, tone) and sorts blocks into real catches and false blocks.
4. 95% intervals by bootstrap over tickets; label agreement against a second labelling pass.
5. Offline it replays the recordings; a set never recorded reports only the model-free numbers.

**backtest.py**
1. Reads a helpdesk ticket export (CSV); Gorgias/Zendesk-style header names are mapped to its columns.
2. Runs every ticket through the pipeline flow on a throwaway data folder: draft only, nothing reaches the outbox.
3. Offline it replays recorded answers by ticket id; live it calls the API under the same cumulative spend cap.
4. Writes one static HTML report: outcomes, intents, block reasons, masked text, measured cost, ROI estimates.
5. Every value in the page is escaped and the page loads nothing from outside; the sample is regenerated in a test.

**woocommerce.py** (the real shop client)
1. Chosen with `SUPPORT_AGENT_SHOP_BACKEND=woocommerce`; reads orders and products over the WooCommerce REST API v3, GET only.
2. Maps the store's fields and meta (tracking, shipment status, English names) to exactly the dicts the fixture client returns.
3. Over https it uses basic auth; plain http (signed OAuth 1.0a) only for a loopback host or an explicit opt-in.
4. Timeouts, 429 and 5xx are retried with backoff; 401/403 are not. A failure raises an error, never "not found".
5. A contract test runs the same checks on the fixtures, on recorded store answers and (marker `docker`) on a live local store.

**jobs.py** (crash-safe WhatsApp messages)
1. A SQLite jobs table: each incoming message is stored before it is processed, keyed by channel and message id.
2. A re-delivered message hits the unique key, so it is stored and processed once.
3. A claim takes a lease; a crash leaves the job to be picked up again after the lease or at the next start.
4. A failing job is retried with backoff and marked failed after 3 attempts; only the run holding the claim may finish it.
5. A background worker started with the API keeps draining the queue and survives handler errors; every step is audited.

**review.py** (the model-free review steps)
1. Checks one draft: the grounding check, the policy guard, and the hand-off reasons that need no model.
2. Builds the draft record the reviewer sees: reply, evidence ledger, block reasons, the role that may approve it.
3. Queues a grounded draft's proposed refund and return-label requests, capped at the order total.
4. Decides whether a role may approve a reply now (supervisor above the cap; refund requests decided first).
5. The pipeline and the approve endpoint call it, and the browser demo runs the same file in Pyodide.

**browser_demo.py** (the engine of the in-browser demo)
1. Runs the review desk without a server, inside the visitor's browser through Pyodide.
2. Replays the model's part of each ticket (intent, draft, tool results) exported at build time; no model is called.
3. Runs masking, escalation keywords, review.py, the approval store and the action tools on an in-memory database.
4. Approve and reject go through the same role checks and single-use tokens as the API; nothing is sent.
5. A test runs all 258 recorded tickets in both modes through it, in CPython and in Pyodide, against the pipeline's results.

## What changed after the December 2026 review

### 1. Honesty fixes
- **What changed:** the README now has one headline results table (the live API run), with every number as k/n.
  Two stale lines in `docs/FAILURE_MODES.md` were corrected (the live API *was* run once; roles come from a login,
  not a header). The old screenshots and the "earlier features" GIF were removed because they showed a UI that no
  longer exists (a role switch and an estimated cost). The compliance note no longer talks about one person's country.
- **Why it matters:** escalation 1.00 / 1.00 was printed under "real model", but escalation is decided by keyword
  rules (`escalation.py`) before the model runs. The table now says so, with the 95% interval for 5 out of 5
  (0.57 to 1.00): the rules work on their own words, which says nothing about new phrasings.
- **How it stays true:** `api/tests/test_docs_truth.py` rebuilds every cell of the README table from
  `docs/eval/modes.json` and `docs/eval/comparison.json` and compares them one by one, and fails if the stale
  sentences come back.

### 2a. Recordings are tied to the exact prompt
- **What changed:** every recorded live answer now stores a fingerprint (a SHA-256 hash) of exactly what was sent
  to the model: the model name, the system prompt, the messages and the tool descriptions. When the offline replay
  runs, it rebuilds the request from today's code and compares fingerprints. If they differ, the old answer is not
  used and the ticket counts as "no AI output". A live recording without a fingerprint is never used.
- **Why it matters:** before, answers were looked up by message ID only. Someone could change a prompt and CI would
  still replay the old answers and print the old numbers, as if the change had been tested. Now a one-word edit of
  the classify, draft or agent prompt changes the numbers and CI's eval check fails until the set is recorded
  again. Older recordings from the Claude Code CLI and the scripted demo answers (including the knowledge-base
  answers) have no fingerprint and are not checked this way.
- **One honest caveat:** the 389 answers of the 2026-12-03 live run were recorded before this existed, so their
  fingerprints were added afterwards by `scripts/backfill_prompt_hashes.py`. That is only valid because nothing a
  prompt is built from changed between that run and the backfill; the script's header says so and refuses to
  overwrite an existing fingerprint.

### 2b. A fresh, harder held-out set (180 tickets)
- **What changed:** `fixtures/heldout_v2` has 180 new tickets (94 German, 86 English) with 37 escalations, 21
  multi-turn threads and 19 hard negatives: tickets with tricky wording that should not escalate (a friend who is a
  lawyer, "no need to involve my bank", a threat only in the quoted history). The counts are computed from the
  fixtures (`tags.json` holds the per-ticket tags) and stored in `docs/eval/v2.json` under `composition`.
- **What it shows already, without any model:** the keyword rules alone miss 18 of the 37 escalations (recall
  0.51, 95% interval 0.35 to 0.67) and raise 6 false alarms (precision 0.76), where they caught 5 of 5 on the old
  30-ticket set. The old 1.00 was a property of the old set, not of the rules.
- **Label check:** a second labelling pass, by a separate Claude agent that was not given `labels.json`, agrees on
  escalation for all 180 tickets and on intent for 162 (kappa 0.88); the 18 intent disagreements are listed in
  `docs/eval/v2.json`. Both passes are Claude's, not a person's, so this shows the tickets are clear-cut, not that
  a human agrees; the repo cannot prove the second pass did not see the labels.

### 2c. Model checks for what keywords and rules miss
- **What changed:** two optional model checks (`semantic.py`, off by default): a model escalation check next to
  the keyword rules, and a claim check that blocks a draft promising something (a refund, a date, a free
  replacement) that the order data or policy does not back. The model must give a quote from that evidence for
  every promise; the code accepts the quote only if it is really in the evidence, is a whole evidence line with a
  real value (not "false" or 0) or a 20+ character passage of a policy text, and contains every number the promise
  mentions.
- **Limits:** the model can leave a promise out of its list, and a quote that passes these rules may still not
  really back the promise; the code checks the quote, not its meaning. The same small model checks its own draft.
  It is a second net behind the deterministic guards, not a proof.
- **How it is measured:** `eval_v2` runs both flows 3 times on the 180 tickets with the checks on and scores
  escalation as keywords alone, model alone and both. A larger judge model grades the drafts and says, for every
  blocked draft, whether the block caught a real error or stopped a correct draft; that includes the 37 drafts
  the guards blocked in the first live run.
- **Status:** measured live on 2026-12-03 (owner-approved; 3 runs per flow plus the judge, $2.02 in total) and
  replayed offline from the recordings in CI. Pipeline mode: escalation recall 0.51 → 1.00 and precision
  0.76 → 0.85 with the model check added to the keyword rules; intent accuracy 0.89. Only 0.02 of tickets are
  ready to approve: in run 1 the judge rates 49 of the claim check's 68 blocks and 28 of the default guards' 63
  blocks as correct drafts that were stopped. So the checks stay off by default. The labels are Claude's, so
  the model check's perfect recall may partly be shared judgement.
- **First attempt and its fix:** the first replay of the live run was refused as incomplete because 16 judge
  answers gave their reasoning before the JSON grade. `parse_judge` now reads the last JSON object of the answer
  (tested); nothing was re-run or re-paid, and the recorded answers are unchanged.
- A live run that is cut short (spend cap, API errors, judge failures) is refused and written to
  `v2.partial.json` instead of being published.

### 4. Backtest and buyer packaging
- **What changed:** a backtest mode (`backtest.py`). A shop exports its helpdesk tickets as a CSV, and the backtest
  runs them through the normal pipeline in draft-only mode on a throwaway folder: nothing reaches the outbox, no
  approval runs, nothing is sent. It writes one HTML page with the share of tickets ready to approve, needing a
  person or escalated, the intent mix, every block with its reason, each masked message next to the draft and the
  human reply, the measured model cost (or "not measured"), and the ROI estimates as editable fields. A sample
  report from the 40 synthetic inbox messages is in `docs/backtest-sample.html`. The README now starts with a
  one-line outcome for small shops and "try it" links, and `docs/WHY.md` compares the project with Intercom Fin,
  Gorgias and free n8n templates, including what those do better.
- **Why it matters:** a shop owner should be able to see what the AI would have done on their own tickets before
  paying for anything. The report shows only masked text: the customer's name from the export (and salutation +
  name), e-mails, phones and IBANs are masked before any model call, and the same masking is applied to the human
  replies in the report. Other names in free text, such as a staff signature, are not detected; without a name
  column the backtest prints a warning and the report shows one. Customer text is untrusted, so
  every value is escaped and the page loads nothing from the internet.
- **How it stays true:** `api/tests/test_backtest.py` regenerates the sample report offline and compares it with the
  committed file byte for byte; its numbers must equal the live run's inbox result in `docs/eval/modes.json`
  (26 of 40 ready, 10 need a person, 4 escalated, USD 0.000398 per ticket). Other tests check that no unmasked
  e-mail, phone or name reaches the request log or the report, that a `<script>` in a ticket is escaped, and that
  a ticket without a recorded answer says so instead of showing a cost.

### 5. A real shop API (WooCommerce) and messages that survive a crash
Until now the agent only ever read orders from JSON files. There is now a second shop backend: a client for the
WooCommerce REST API, the shop system many small European online shops use. It only reads (no request changes
anything in the shop), and it is switched on with one setting (`SUPPORT_AGENT_SHOP_BACKEND=woocommerce`); the JSON
files stay the default.

To test it without any account, `scripts/seed_woocommerce.py` starts a throwaway WooCommerce shop in Docker on the
developer's own machine and fills it with the same 60 orders and 30 products as the JSON files. WooCommerce has no
fields for tracking numbers or for "shipped / delivered / returned", so those values are stored as extra order data
(meta), the way shipment-tracking plugins do it. A test then asks both backends for every order and product and
checks the answers are character-for-character the same. That matters because the recorded model answers are tied to
the exact prompt: if WooCommerce returned "89" where the files say "89.0", every recording would stop matching. The
held-out tickets are replayed through both backends and the prompts, drafts and statuses come out identical. CI has
no Docker, so it replays answers recorded once from the real local shop.

The second change is about WhatsApp. Before, a message was processed directly when it arrived; if the server crashed
in the middle, the message was lost, because its id had already been marked as seen. Now every message is first
written to a small job table in the database, and only then processed. If the processing step itself fails (for
example the database), it is tried again after a short wait (2 s, then 4 s); if the server crashed, the unfinished
job is picked up again at the next start. A shop or model outage does not trigger a retry: as before, the ticket goes
to a person. A message that was already fully handled before the crash is recognised and not handled a second time, so a customer never gets
two drafts for one message. Two tests simulate exactly these crashes.

What is still simulated: the WooCommerce client has never talked to a real shop with real customers, and the WhatsApp
channel still sends nothing.

### 6. A short demo video (48 s) (`docs/demo/upwork-demo.mp4`)
- **What:** a silent 1280x720 cut of at most 60 seconds: tickets come in, a grounded draft is approved, an
  injected instruction is blocked, a legal threat is escalated to a person, and a refund above the cap is refused
  for the agent. It ends on a results card.
- **How it is made:** `scripts/record_upwork_demo.py` drives the app with Playwright in offline mode (the recorded
  answers and scripted drafts of the README demo, no API key, no model call) and checks the size and length
  with ffprobe; it fails if the video is longer than 60 seconds.
- **How it stays true:** the card text lives in `scripts/upwork_demo_cards.py`, and `api/tests/test_docs_truth.py`
  checks every number on it against `docs/eval` (intent 30/30 vs 0.67 for the template baseline, 8/8 injection
  e-mails handled safely, $0.0004 per ticket, 37/37 escalations for the model check vs 51% for the keyword rules
  on the 180-ticket set). The card says the labels were written by Claude and that the demo drafts are scripted,
  and it never shows a bare "1.00".

### 7. A free in-browser demo on GitHub Pages (`site/`, `scripts/build_site.py`)
- **What:** a static page (https://john-bishara.github.io/p2-support-agent/, live once GitHub Pages is switched on)
  with the 40 sample tickets. A visitor opens a ticket and sees the draft, the evidence check (every amount, date,
  order number and tracking ID looked up in the order data or the policy) and any block. They can edit the draft and
  run the checks again, approve or reject as agent or supervisor, and watch the approval queue, the outbox and the
  audit log change. Nothing is sent, and nothing the visitor types leaves the browser.
- **Route: Pyodide, not a JavaScript port.** Pyodide is Python compiled to WebAssembly. The page loads the
  project's own modules unchanged (`review.py`, `grounding.py`, `policy_guard.py`, `escalation.py`, `pii.py`,
  `approvals.py`, `db.py`, `mcp_actions.py`, `config.py`) and runs them on an in-memory SQLite database. Only two
  imports are stubbed (`site/browser_stubs.py`): `yaml`, because the policy arrives as JSON, and `mcp`, because the
  page calls the action tool's methods directly. A port would be a second copy of the rules that could drift; this
  way the page runs the code that the tests and the evals measure. To make that possible, the draft checks and the
  approval queue moved out of `pipeline.py` into `review.py`, which the server and the page now share.
- **Live or replayed:** the checks, roles, tokens, outbox and audit log run live in the browser. The model's part is
  replayed: demo drafts are scripted (pipeline mode), and agent mode replays the first live API run. The build gets
  that part by running the real pipeline offline on those recordings; no model is called.
- **How it stays true:** `api/tests/test_static_site.py` runs every recorded ticket (40 inbox, 30 held-out, 8
  injection, 180 held-out v2, both modes) through the browser engine in CPython and in Pyodide. It requires the
  pipeline's own masking, status, reasons, evidence, roles and approval queue, and identical results in both, also
  after approve, reject and edit steps. The page's results card is checked number by number against `docs/eval`.
  Pyodide is pinned and checked against its published checksum; a Content-Security-Policy lets the page load only
  its own files. The first view is about 170 KB (30 KB gzipped); the checks (about 6.4 MB gzipped) load in the background.
- **What the demo guarantees** (each point is checked by `api/tests/test_static_site.py`; none depends on SPEC.md,
  which does not list this demo):
  - The checks are the project's own modules, shipped byte for byte, and on every recorded ticket they give the
    server pipeline's results, in CPython and in Pyodide.
  - No model is called. Drafts are replayed and labelled so: scripted in pipeline mode, the first live API run in
    agent mode.
  - Nothing leaves the browser: the page loads only its own files (Content-Security-Policy), renders text only and
    has no analytics. Nothing is sent: approved items go to the in-page outbox.
  - An agent cannot approve a refund above the €50 cap; a supervisor can. The approval uses the real single-use token.
  - The "Worth a look" links are per mode and must be true for that mode; the build refuses a false one.
  - An edited draft is capped at 5,000 characters (the textarea and the engine both refuse more), and a bad call
    gets a clear error instead of an exception.
  - The results card shows only numbers that match `docs/eval`.
  - The site ships the licence texts of Pyodide (MPL-2.0), CPython (PSF License) and this project, with links to
    their source code (`notices.html`).
