# Interview questions about the code

Short answers to questions about how the code works, for someone preparing to explain it. The module
walkthrough is in [EXPLAIN.md](EXPLAIN.md).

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
