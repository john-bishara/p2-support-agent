# Security review

## Threat model (demo)
- The app is local-only: ports are published on 127.0.0.1, and the API and UI proxy enforce Host allowlists.
- The role comes from a signed session cookie set at login (`auth.py`): scrypt password hashes from the
  environment, HMAC-SHA256 signature, HttpOnly, SameSite=Strict, 8-hour expiry, at most 5 login attempts per user per
  15 minutes. Tests prove an agent session cannot approve a supervisor item and that a forged or expired cookie or a
  role header grants nothing. Two fixed users only; a team would need SSO/RBAC. Trade-off: the throttle counts per
  user name, so anyone who can reach the login can lock a user out for 15 minutes.
- `SUPPORT_AGENT_DEMO_LOGINS=1` enables known demo passwords for the local demo. Never set it on a public host.
- Approval tokens are minted only server-side inside `approve()`, after the role check. They are random, stored
  hashed, single-use, expire after 15 minutes, and are bound to the kind, the SHA-256 of the canonical payload and
  the role. They are never returned to a client.
- Model output and customer text are untrusted data. In pipeline mode the deterministic orchestrator chooses every
  tool lookup; in agent mode the model chooses among the read-only shop tools only (max 4 calls), and an order is
  returned only if it belongs to the sender. Gated tools are never exposed to the model.
- Nothing is sent or paid. The only effect is files in `outbox/`, written after human approval.

## Findings and fixes
Each fix has regression tests (`api/tests/test_fail_closed.py`, `test_review_fixes.py`, `test_live_modes.py`,
`test_mcp_stdio.py`). Commit hashes are given where the fix is a single commit in this repository's history.

### Grounding and policy guard (fail closed)
| Sev | Finding | Fix |
|---|---|---|
| critical | Invented amounts in other notations passed grounding, the guard and the eval's check ("EUR500", "500,- €", "$500") | b444818: currency matching without word boundaries, "500,-" is an amount, non-EUR amounts block; any number not covered by a verified fact must appear in tool data |
| critical | An above-cap amount passed when the verb was not in the refund list ("wir überweisen Ihnen die 89,00 €" was agent-approvable) | 7ce2a0f: any amount above €50 in a reply needs a supervisor (recomputed at approval); money-movement wording with an above-cap amount is blocked |
| high | Invented dates and periods passed ("December 5", "Dec 5, 2026", "am 05.12 an", "within 2 business days") | 3c68b78: abbreviated and no-year dates, bare d.m dates, periods matched against tool data; bare month names block |
| high | Return-window, discount and free-shipping rewordings ("60-day return window", "Preisminderung von 20 Prozent", "Wir übernehmen die Versandkosten") | ab68a33 |
| high | The customer's own text (the policy-search query) counted as grounding evidence | Only tool results count; failed lookups add nothing |
| high | Amount matching was case-sensitive ("120 euro") | Case-insensitive matching |
| high | Refund cap checked per sentence; "purchase price" / "Kaufpreis" phrasings missed | Whole-reply check, more phrasings |
| medium | Any value anywhere in tool data counted as evidence (a creation date stated as the delivery date) | 7622b80: dates bound to delivery/shipping/order fields, refund amounts to the order's own amounts |
| medium | Date, relative-date, order-number and return-window format gaps | More formats; weeks and months |
| low | Free-shipping check passed if €50 appeared anywhere in the reply | Threshold must be in the same sentence |

### Escalation
| Sev | Finding | Fix |
|---|---|---|
| high | Legal steps, police, criminal complaints and bank payment revocation were not escalated | 4010173 |

### Approvals, roles and data access
| Sev | Finding | Fix |
|---|---|---|
| medium | Refunds could add up past the cap via re-ingest or split requests | Role from the cumulative non-rejected refunds per order; decided messages are not re-processed |
| medium | No check that the order belongs to the sender | Order data withheld when the sender is not the order's customer |
| medium | Read endpoints returned unmasked customer data without a role | 062e7a8: role header required on every read that returns customer data |
| medium | Unauthenticated ingest overwrote decided records | Ingest needs a role; decided messages are kept |
| medium | A grounded over-cap promise without a refund keyword ("credit €89.00 back to your card") | Supervisor for any above-cap amount (now independent of wording, 7ce2a0f) |
| low-med | A refund reply was approvable while its refund request was pending or rejected | 7b9490d, 0dea493 |
| low | Approve/approve and approve/reject races; a request stuck in `executing` on error; orphan tokens | Atomic claim, release on error, token cleanup (d7c2500) |
| low | Sender fields unvalidated (multi-recipient, CR/LF injection via n8n) | Patterns on the input model |
| low | Duplicate IDs in one inline batch; duplicate pending requests after a skipped re-ingest | d7c2500 |

### Integrations, UI and deployment
| Sev | Finding | Fix |
|---|---|---|
| high | n8n send used the resume body; webhooks unauthenticated | Fixed at the time; the n8n export was later removed because it was never run in n8n |
| medium | UI proxy: CSRF (text/plain form → JSON) and DNS rebinding | Proxy Host allowlist, same-origin JSON-only POSTs, API refuses a foreign `Origin` |
| medium | Live mode silently replayed recordings after the spend cap; no timeout | 93b3f76: fails closed, per-answer source, timeout and retries |
| low | The Docker demo started with state left over from an earlier run | 44a04ac: tmpfs for runtime state |
| low | `next start` bound to all interfaces | Bound to 127.0.0.1 (Docker sets HOSTNAME explicitly) |
| low | PII: IBAN country list and case; "Herr Dr. Müller"; MCP `get_order` returned the unmasked customer | Fixed masking; MCP result masked |

### Upgrade 2026-12: WhatsApp channel, knowledge base, taxonomy evaluation
| Area | Control |
|---|---|
| WhatsApp webhook | HMAC-SHA256 over the raw body with a constant-time compare; no secret = 503 (fail closed); 256 KB body limit; forged deliveries are audited |
| WhatsApp replays | Message ids claimed once (UNIQUE key) before processing |
| WhatsApp sender | Number matched to a customer before any order data is used; the number and profile name never reach a prompt; profile name sanitised |
| Replies (taxonomy dev split) | Links, markdown/HTML, e-mail addresses, wording of the system prompt and periods written in words are blocked |
| Knowledge base | Citations must be verbatim from a retrieved passage; numbers must be in the quote; abstain otherwise. The KB itself must be trusted (poisoning is not detected) |
| Monitoring | Role-gated; audit events hold ids, outcomes, reasons, timing and measured cost, no message text or contact data |

Held-out failures of the taxonomy evaluation (not fixed, by design): [FAILURE_MODES.md](FAILURE_MODES.md).

## Accepted risks
- **Self-asserted roles.** The demo header is not authentication.
- **Lower-case or unknown third-party names, phone numbers written with dots** are not masked: case-insensitive name
  matching would mask ordinary words in every prompt, and dotted phone patterns collide with dates.
- **UI Content-Security-Policy** sets only `frame-ancestors`: Next.js inline bootstrap scripts would need a nonce
  setup. React escapes all output and the app is localhost-only.
- **Approval IDs** are sequential integers; any role can list them via `GET /api/approvals` anyway.
- **Over-blocking** is the intended failure direction: product prices above €50 need a supervisor, and computed dates
  or customer-quoted quantities go to a human.
- **Rejecting a reply leaves its refund/label requests pending**: requests are separate decisions with their own
  roles, and the UI says so.
