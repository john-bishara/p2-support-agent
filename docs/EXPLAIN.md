# How the code works (for explaining it in an interview)

All Python is in `api/src/support_agent/`. Plain Python, FastAPI and the Anthropic SDK; no agent framework.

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

### 2b. A real shop API (WooCommerce) and messages that survive a crash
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
to a person. A message
that was already fully handled before the crash is recognised and not handled a second time, so a customer never gets
two drafts for one message. Two tests simulate exactly these crashes.

What is still simulated: the WooCommerce client has never talked to a real shop with real customers, and the WhatsApp
channel still sends nothing.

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
