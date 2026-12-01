# SECURITY

## Threat model (demo)
- The app is local-only: ports are published on 127.0.0.1, and the API and UI proxy enforce Host allowlists.
- The role comes from the self-asserted `X-Demo-Role` header. This is **demo only**; production needs SSO/RBAC (README limitation).
- Approval tokens are minted only server-side inside `approve()`, after the role check. They are random, stored hashed, single-use, expire after 15 minutes, and are bound to the kind, the SHA-256 of the canonical payload and the role.
- Model output and customer text are untrusted data. Tool calls are chosen by the deterministic orchestrator, and gated tools are never exposed to the model.
- Nothing is sent or paid. The only effect is files in `outbox/`, written after human approval.

## Step 3: fresh-subagent backend review (read-only reviewer)
| # | Sev | Finding | Status |
|---|---|---|---|
| R1 | high | The customer's text (search_policy `args.query`) counted as grounding evidence | **Fixed** dff3cf9. Only results count; null lookups add nothing |
| R2 | high | Amount regex case-sensitive ("120 euro" not extracted) | **Fixed** dff3cf9 |
| R3 | high | Refund cap checked per sentence; "purchase price"/"Kaufpreis" phrasings missed; agent could approve such drafts | **Fixed** 0fedd46 (whole-reply check, more phrasings) + f31152f (draft approval needs supervisor when it proposes an over-cap refund) |
| R4 | med | Refunds could add up past the cap via re-ingest or split requests | **Fixed** 979c6b1 (role from the cumulative non-rejected refunds per order) + 36529fa (decided messages are not re-processed) |
| R5 | med | Approval requests created even when grounding or the guard failed | **Partly fixed** 36529fa: requests are created only from **grounded** drafts. **Rejected** for guard-blocked replies: by design (D7), a grounded draft whose *reply text* is blocked still yields its validated, order-total-capped, role-gated request. DEMO_SCRIPT step 5 needs exactly this (a supervisor-only €80 request for the injection message). The request cannot reach the outbox without the required role |
| R6 | med | Unauthenticated ingest overwrote decided records | **Fixed** 36529fa + f31152f (role required; approved/rejected messages and messages with decided requests are kept) |
| R7 | med | Date / relative-date / order-number / return-window format gaps | **Fixed** dff3cf9 / 0fedd46 (dd.mm.yy, d/m/Y, Y/m/d, "15. Mai", "3 May", weekdays, "next/this week", "in 2-3 Tagen", Order-Nr./Bestellnr./Auftragsnummer, weeks/months). **Rejected:** "block any unrecognised digit group". It would block legitimate facts such as "2 Personen", "-15 Grad", "400 Lumen" and "45L". Logged as a limitation |
| R8 | med | n8n send used attacker-supplied resume body; webhooks unauthenticated | **Fixed** 0517ec3 (header auth on both webhooks; after Wait the workflow fetches `/api/outbox/replies/{id}` and sends only that human-approved record) |
| R9 | low | PII: country-limited/uppercase-only IBAN; "Herr Dr. Müller"; MCP `get_order` returned unmasked customer | **Fixed** baa3968 |
| R10 | low | PII: lowercase / unknown third-party names; phones written with dots | **Rejected (logged):** case-insensitive name matching would mask ordinary words ("price", "koch", "lange") in every prompt. Dotted phone patterns collide with dates ("03.12.2026"). Both are listed as README limitations |
| R11 | low | Approve/approve and approve/reject race (check-then-act) | **Fixed** 979c6b1 (atomic `pending → executing` claim; conditional reject) + f31152f (draft approval under the DB lock) |
| R12 | low | Free-shipping check passes if €50 appears anywhere | **Fixed** 0fedd46 (threshold must be in the same sentence) |
| R13 | low | Bad recording / API error aborted the whole ingest | **Fixed** 36529fa (per-message isolation → `needs_human`) |
| R14 | low | 401 without `WWW-Authenticate`; approval IDs can be probed | **Rejected:** a demo header, not an auth scheme. IDs are sequential integers and are listed publicly by `GET /api/approvals` anyway |

## Step 4: security-auditor
Fallback logged (LESSONS): `.claude/agents/security-auditor.md` (since moved out of the repo with the other build logs) was created during this session and is not loadable until a new session starts. A general-purpose agent ran with the **identical brief**, read-only.

| # | Sev | Finding | Status |
|---|---|---|---|
| S1 | high | Grounding counted customer text and non-existent order IDs | **Fixed** dff3cf9 (same as R1) |
| S2 | high | n8n send reachable with attacker recipient/text | **Fixed** 0517ec3 (same as R8) |
| S3 | med | UI proxy: CSRF (text/plain form → JSON) and DNS rebinding bypass the API Host check | **Fixed** 6c4435b (proxy Host allowlist; POST must be same-origin `application/json`) + f31152f (API refuses foreign `Origin`; ingest needs a role) |
| S4 | med | Refund cap only per sentence; agent can approve over-cap promise | **Fixed** (same as R3) |
| S5 | med | No check that the order belongs to the sender (data disclosure, refund requests for others' orders) | **Fixed** 36529fa (order data withheld when `from_email` ≠ order email → `needs_human`) |
| S6 | low | IBAN country list / case; unmasked third-party names | **Fixed / rejected** as R9 / R10 |
| S7 | low | Double-approval race | **Fixed** (same as R11) |

Initial verdict: `SIGN-OFF: no`. All high and medium findings are fixed above. The final sign-off is recorded below in Step 7.

## Step 7: final security-auditor run (same fallback agent, identical brief)
All earlier fixes were confirmed (R1–R13, S1–S5). New findings:

| # | Sev | Finding | Status |
|---|---|---|---|
| F1 | med | A grounded over-cap promise without a refund keyword ("credit €89.00 back to your card") could be approved by an agent | **Fixed** 45b66a8. Draft approval needs `supervisor` when ANY amount fact in the draft is above the cap, or any refund action is. Refund wording broadened (credit, back to your, gutschreib, …) |
| F1b | med | Currency-less or spelled-out numbers in refund/return sentences ("erstatten Ihnen 120", "sixty days") | **Rejected (logged, README limitation):** extracting bare numbers would block quantities ("2 Personen", "400 Lumen"). F1's supervisor rule covers every amount the extractor recognises, and refund **requests** stay capped and role-gated server-side whatever the text says |
| F2 | low | from_name/from_email/subject unvalidated (multi-recipient, CR/LF header injection via n8n) | **Fixed** 45b66a8 (patterns on MessageIn; regression tests) |
| F3 | low | reject_draft without lock | **Fixed** 45b66a8 |
| F4 | low | Ingest decided-check vs save race | **Fixed** 45b66a8 (re-check and save under the DB lock) |
| F5 | low | Request stuck in `executing` if execute() raises | **Fixed** 45b66a8 (try/except releases the claim; test) |
| F6 | low | UI CSP only `frame-ancestors` | **Rejected:** Next.js App Router injects inline bootstrap scripts, so `script-src 'self'` needs a nonce/middleware setup. React escapes output; the app is localhost-only; frame-ancestors/X-Frame-Options are set. Listed for a production hardening pass |
| F7 | low | `next start` without `-H` | **Fixed** c89a028 (`-H 127.0.0.1`; Docker sets HOSTNAME explicitly) |

## Step 8: fresh read-only code review of `5bc6709..HEAD`
A fresh read-only subagent reviewed the diff first (findings C1–C9). The `/code-review` command was then also run (medium effort, inline); its findings are listed below as CR1–CR6.

| # | Sev | Finding | Status |
|---|---|---|---|
| C1 | med | UI showed no reason for needs-human messages without a draft | **Fixed** c89a028 |
| C2 | med | "Policy violations reached ready" re-ran the guard on its own output, so it could never fail | **Fixed** 0d3a897 (independent rule set + escalation labels; test proves it can fail) |
| C3 | low | reject_draft race | **Fixed** (= F3) |
| C4 | low | Rejecting a reply leaves its refund/label requests pending | **Intended (logged):** requests are separate decisions with their own roles; the UI now says "Each request is decided separately from the reply" |
| C5 | low | Request stuck in executing | **Fixed** (= F5) |
| C6 | low | Supervisor pill said "Above €50 cap" for a cumulative case | **Fixed** c89a028 |
| C7 | low | Hard-coded "40 messages"; misleading heading | **Fixed** c89a028 |
| C8 | low | `test_outbox_files_only_after_approval` checked less than its name | **Fixed** 45b66a8 (new test: approve → exactly one outbox file with role) |
| C9 | low | Inline ingest reordered the inbox | **Fixed** 45b66a8 |

| CR1 | important | Any amount above €50 in a reply (e.g. a product price) forced a supervisor; misleading 403 text | **Fixed**: supervisor only for refund-context amounts or above-cap refund actions; endpoint tests for both cases |
| CR2 | nit | "credit card" matched the refund wording | **Fixed** (`credit(?!\s*card)`; test) |
| CR3 | nit | Eval amount regex misparsed thousands separators | **Fixed** (reuses grounding.parse_number) |
| CR4 | nit | Orphan token when the approve claim loses a race | **Fixed** (token deleted) |
| CR5 | nit | Duplicate pending requests after a skipped re-ingest save | **Fixed** (requests of the skipped run deleted) — closes L1 below |
| CR6 | nit | Duplicate IDs in one inline batch | **Fixed** (422) |

## Sign-off
Re-verification (same fallback auditor, read-only, 2026-12-01): F1–F7 fixed or reasonably rejected; offline suite
149 passed. Two new **low** items, accepted because both fail safe:
- L1: an ingest racing with a human decision can leave a duplicate *pending* request in the queue. Cumulative refunds
  per order still decide the role, so an above-cap total still needs a supervisor.
- L2: over-blocking. Any amount above €50 in a draft needs a supervisor at approval, and "credit card" matches the
  broadened refund wording, so such drafts go to a human.

**`SIGN-OFF: yes`**: no open high or medium findings.
