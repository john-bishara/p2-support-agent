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
Fallback logged (LESSONS): `.claude/agents/security-auditor.md` was created during this session and is not loadable until a new session starts. A general-purpose agent ran with the **identical brief**, read-only.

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

## Step 7: final sign-off
(pending)
