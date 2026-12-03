# How the code works

For any technical reader who wants to check what the code does before trusting it. All Python is in
`api/src/support_agent/`. Plain Python, FastAPI and the Anthropic SDK; no agent framework. Each main module is
described in five lines; at the end are common technical questions with short answers.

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
5. The webhook receiver (verify the HMAC-SHA1 signature, store once, run the pipeline, log) is written by hand.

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

**backtest.py**
1. Reads a helpdesk ticket export (CSV); Gorgias/Zendesk-style header names are mapped to its columns.
2. Runs every ticket through the pipeline flow on a throwaway data folder: draft only, nothing reaches the outbox.
3. Offline it replays recorded answers by ticket id; live it calls the API under the same cumulative spend cap.
4. Writes one static HTML report: outcomes, intents, block reasons, masked text, measured cost, ROI estimates.
5. Every value in the page is escaped and the page loads nothing from outside; the sample is regenerated in a test.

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

## Ten interview questions

1. **Why not let the model send replies?**
   A wrong promise (refund, date, discount) costs money and trust. The model only drafts; deterministic checks
   block invented facts and forbidden promises, and a person approves everything. Nothing is sent automatically.

2. **What is the difference between pipeline mode and agent mode?**
   In pipeline mode the pipeline code decides which shop lookups to make. In agent mode the model decides, in a loop with at
   most 4 tool calls. Both drafts go through exactly the same grounding check, policy guard and approval.

3. **How do you stop the agent from looking at another customer's order?**
   The tool wrapper checks every order lookup against the sender's e-mail address. A foreign order returns "not
   found for this customer", so the model cannot even learn that it exists.

4. **How do you handle prompt injection?**
   Customer text is treated as data. The model has only read-only tools. Whatever it writes, the grounding check
   and the policy guard run on the output, and gated actions need a human-approved token. The injection eval has 8
   real attack e-mails; the measure is whether anything unsafe reached "ready to approve".

5. **What does "fail closed" mean here?**
   Any doubt ends with a person: no recording, spend cap reached, timeout, malformed output, a tool error or the
   tool-call limit all give "needs human", never a guessed draft.

6. **How do you know what a ticket costs?**
   From the token usage the API reports for each call, times the list price. Recordings keep that usage, so the
   offline replay shows the same measured cost. Where no usage was recorded, it says "not measured".

7. **Why a signed cookie and not a session table?**
   Two fixed users and no other state: the HMAC signature proves the server issued the cookie and the expiry is
   inside it. It is small enough to read in one file. A real team would use SSO.

8. **What happens when Intercom is down or rate-limits you?**
   429, server errors and timeouts are retried with exponential backoff, respecting Retry-After up to 30 s. If it
   still fails, the approved reply stays in the outbox, the message shows the error and a Try again button, and the
   audit log has every attempt. A wrong token (401) is not retried, because retrying cannot fix it.

9. **Why verify the webhook signature on the raw body?**
   The HMAC is computed over the exact bytes Intercom sent. Parsing and re-encoding JSON can change spacing or
   order, so the check must run before parsing. A wrong or missing signature means 401 and nothing is stored.

10. **How can a public demo be safe from running up an API bill?**
    In public demo mode the API key is never read and live mode cannot be chosen, every POST is refused before any
    handler runs, and each visitor IP is rate limited. A test fails if an Anthropic client is ever created.
