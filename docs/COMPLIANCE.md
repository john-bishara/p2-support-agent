# COMPLIANCE: Guarded Support & Order Agent

This is engineering documentation, not legal advice. Each client deployment needs its own review.

## 1. Data flows

| # | From → to | Data | Where it runs | Notes |
|---|---|---|---|---|
| 1 | Helpdesk / mailbox → API (`POST /api/messages/ingest`) | Customer message (name, email, subject, body) | Client's machine / network | Demo: synthetic fixtures only |
| 2 | API → shop-readonly tools (ShopClient) | Order, tracking, product lookups (policies always from local files) | Default: client's machine (fixtures). WooCommerce backend: the shop's host (the request carries an order number or SKU; the answer carries the order incl. customer name, email and phone) | Read-only key, GET only. https (basic auth), or plain http only to this machine or with an explicit opt-in. Tested only against a local Docker store with synthetic data |
| 3 | API → PII masking → LLM | **Masked** message text plus tool results with the customer block replaced by `[NAME]/[EMAIL]/[PHONE]` | Offline: no LLM call (recordings). Live: Anthropic API | Names, emails, phones and IBANs are masked before any LLM request. Each request is logged masked to `data/llm_requests.jsonl` |
| 4 | LLM → grounding check → policy guard → approval queue | Draft reply and proposed actions | Client's machine | Deterministic, fail-closed checks |
| 5 | Human reviewer → outbox | Approved reply or approved refund / return-label **request** | Client's machine (`outbox/`) | Nothing is sent and no payment is executed |

Retention: SQLite (`data/`) and `outbox/` stay on the client's machine. The client sets the retention period in its records-of-processing entry. This build does no automatic deletion. The `jobs` table holds each inbound WhatsApp message (text, sender number, matched customer) until it is processed; once a job is `done` its stored message is cleared and only the WhatsApp message id and the result (internal message id, status) remain. `pending` and `failed` jobs keep the message until someone resolves them.

## 2. Legal basis (GDPR)
- Customer data is processed to perform the contract with the customer (order, delivery, returns): **Art. 6(1)(b) GDPR**.
- Data minimisation (Art. 5(1)(c)): only masked text reaches the LLM. Customer contact data never leaves the client's machine in offline mode.
- Processor setup: in live mode the LLM provider acts as a processor. The client needs a DPA with Anthropic (commercial terms) and should list it in its records of processing (Art. 30).
- **Client-hosted deployment:** whoever builds or supports the deployment has no access to customer data by default. If support staff access personal data from a country without an EU adequacy decision, that access is a third-country transfer. It needs **Standard Contractual Clauses** (Commission Decision (EU) 2021/914) plus a transfer impact assessment. The default is support on synthetic or anonymised data only.
- Data-subject rights (access, erasure) are served from the client's helpdesk and shop systems. The agent's SQLite and outbox data must be included in those processes, including the `jobs` table (the stored message of pending or failed jobs; the WhatsApp message id of done jobs).

## 3. EU AI Act classification
- **Minimal risk.** This is a drafting assistant for customer service. It is not an Annex III use case and makes no decisions about people.
- **Art. 50 transparency:** every draft is labelled **"KI-generiert / AI-generated"** in the UI and in the outbox record.
- In this build every reply is human-approved, so customers do not interact with the AI directly. If a client ever lets the agent reply to customers without review, **Art. 50(1) disclosure applies**. The customer-facing reply template (`render_customer_reply`) already appends the sentence *"Diese Antwort wurde mit Unterstützung von KI erstellt und von einem Menschen geprüft." / "This reply was drafted with the help of AI and reviewed by a person."*

## 4. Consumer law
- Refund and return promises follow `config/policy.yaml` only: 30-day return window, €50 approval cap, free shipping from €50, no discounts. The policy guard blocks drafts that promise more.
- The agent gives no legal advice. Messages with legal threats, chargebacks or strong complaints are escalated to a human without a draft.
- Statutory rights, such as the 14-day withdrawal right and warranty, are not narrowed by the drafts. The policy texts are the shop's own terms and must be checked by the client's counsel.

## 5. Human approval of external actions
- Replies are approved by a human and written to `outbox/`. Nothing is sent.
- Refund and return-label requests go to an approval queue. Requests at or below €50 need `agent`; above €50 they need `supervisor`. On approval a single-use, content-bound token is minted server-side, and the gated `shop-actions` tool writes a request file. `payment_executed: false` is always set: **no payment is ever made**.
- Calls without a valid token are rejected and logged in the audit log.

## 6. Third-party API terms
| Service | Used in | Terms |
|---|---|---|
| Anthropic API | Live mode only (off by default; no key in this build) | Anthropic Commercial Terms of Service + Usage Policy; DPA for personal data |
| WooCommerce REST API | Only with `SUPPORT_AGENT_SHOP_BACKEND=woocommerce` (read-only key); tested against a local Docker store, never a real shop | The shop operator's own installation; WooCommerce is open source (GPL). The client needs a read-only REST key from the shop |
| Shopify / Shopware APIs | Not called | Apply only in a live integration (API licence and terms of each platform) |
| Zendesk / helpdesk APIs | Not called | Apply only in a live integration |
| Google Fonts (Atkinson Hyperlegible, Familjen Grotesk) via `next/font/google` | UI build only | SIL Open Font License; fonts are downloaded at **build time** and self-hosted by Next.js, so visitors' browsers make **no requests to Google** (no IP transfer). The Docker/CI build needs network access |

## 7. Fixtures
All fixtures are **synthetic** and belong to the fictitious shop "Beispiel Outdoor GmbH". Names are invented, and email domains are `example.com/.org/.net`. The phone numbers are fictitious, including the UK 07700 900xxx drama range. The IBANs are documented example or zero values. There is no real customer, order or brand data.
