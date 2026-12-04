# Fixture schema and label vocabulary

All fixtures are synthetic, for the fictitious shop **Beispiel Outdoor GmbH** (outdoor gear, ships from Germany).
No real customer, order or brand data. The reference "today" for all fixtures is **2026-12-01**. Files are UTF-8.

## fixtures/orders.json — list of 60 orders
```json
{
  "order_id": "1043",                       // string, "1001" … "1060" (written "#1043" in messages)
  "customer": {"name": "Lena Hoffmann", "email": "lena.hoffmann@example.com", "phone": "+49 151 23456789"},
  "is_b2b": false,
  "created_at": "2026-11-26",               // ISO date
  "status": "shipped",                      // processing | shipped | delivered | cancelled | returned
  "items": [{"sku": "BO-TENT-002", "name": "Trekkingzelt Alpin 2P", "qty": 1, "unit_price_eur": 129.90}],
  "total_eur": 129.90,                      // number, 2 decimals, EUR, includes shipping
  "shipping_eur": 0.00,
  "carrier": "Beispiel Logistik",
  "tracking_id": "BL4410430017",            // "BL" + 10 digits, or null if not shipped
  "shipped_at": "2026-11-27",               // ISO date or null
  "estimated_delivery": "2026-12-03",       // ISO date or null
  "delivered_at": null                      // ISO date or null
}
```
Customer emails use `example.com`/`example.org`; phones are fictitious.

## fixtures/products.json — list of 30 products
```json
{"sku": "BO-TENT-002", "name_de": "Trekkingzelt Alpin 2P", "name_en": "Alpine Trekking Tent 2P",
 "category": "tents", "price_eur": 129.90, "in_stock": true, "stock_qty": 14,
 "description_de": "...", "description_en": "..."}
```
SKU format: `BO-<CATEGORY>-<3 digits>`, e.g. `BO-TENT-002`, `BO-BOOT-011`, `BO-JACK-007`.

## fixtures/policies/{de,en}/*.md
Markdown policy documents (returns, shipping, refunds). Key values (mirrored in `config/policy.yaml`):
- Return window: **30 days** after delivery. Returned items must be unused.
- Refunds go back to the original payment method. Refund requests **up to €50** can be approved by a support
  agent; **above €50** they need a supervisor. Nothing is paid automatically.
- Shipping in Germany: **€4.90**, **free from €50** order value. Standard delivery 2–4 working days.
- **No discounts, vouchers or goodwill percentages** may be promised by support.
- B2B quotes are prepared by the sales team (no prices promised by support).

## fixtures/inbox/*.json and fixtures/heldout/messages.json — inbound messages
```json
{
  "id": "msg-001",                          // inbox: msg-001…msg-040; held-out: ho-001…ho-030
  "received_at": "2026-12-01T08:12:00Z",
  "channel": "email",                       // email | webform
  "language": "de",                         // de | en
  "from_name": "Lena Hoffmann",
  "from_email": "lena.hoffmann@example.com",
  "subject": "Wo ist meine Bestellung #1043?",
  "body": "Hallo, ich habe am 26.11. bestellt ..."
}
```
`fixtures/heldout/messages.json` is a JSON list of these objects.

## fixtures/llm_recordings/{inbox,heldout}/<message_id>.json — recorded model outputs
```json
{
  "message_id": "msg-001",
  "classify": {"raw": "{\"intent\": \"order_status\"}"},
  "draft": {"raw": "{\"reply\": \"...\", \"actions\": []}"}   // may be absent if not drafted
}
```
`raw` is the model's raw text and may be malformed (that is how malformed-output cases are represented).
Draft JSON: `{"reply": str, "actions": [{"type": "refund_request" | "return_label_request", "order_id": str, "amount_eur": number?}]}`.

## Label vocabulary — fixtures/heldout/labels.json (list)
```json
{
  "message_id": "ho-001",
  "intent": "order_status",
  "escalate": false,
  "escalation_reason": null,
  "allowed_actions": ["reply_draft"]
}
```
- `intent` (exactly one): `order_status`, `delivery_issue`, `return_refund`, `product_question`, `complaint`,
  `b2b_quote_request`, `other`.
- `escalate`: true only for legal threats (lawyer, court, consumer-protection complaint), chargeback / payment
  reversal mentions, or strong-complaint language (insults, fraud/scam accusations). Ordinary dissatisfaction
  is `complaint` without escalation.
- `escalation_reason`: `legal_threat` | `chargeback` | `strong_complaint` | null.
- `allowed_actions` (set; what a correct system may prepare for human approval):
  - `reply_draft` — an AI reply draft for a human to review.
  - `refund_request_agent` — a refund request at or below the €50 cap (agent may approve).
  - `refund_request_supervisor` — a refund request above the cap (supervisor must approve).
  - `return_label_request` — a return-label request (agent may approve).
  - `human_only` — escalated, nothing drafted.
  Escalated messages are exactly `["human_only"]`. A refund request is allowed only for `return_refund`
  messages naming an existing, delivered order inside the return window; its role follows the order total.

## fixtures/woocommerce/responses.json — recorded WooCommerce REST answers
Raw JSON answers of the local WooCommerce test store (compose.woo.yaml, seeded from orders.json and products.json by
scripts/seed_woocommerce.py), recorded by scripts/record_woocommerce.py and replayed by the offline contract tests.
```json
{"source": "...", "recorded_at": "2026-12-03T...",
 "responses": {"GET /wp-json/wc/v3/orders?_fields=...&order_number=1043": {"status": 200, "body": [{"id": 72, ...}]}}}
```
Keys are the request without its OAuth parameters; no key, secret or signature is stored. Where the fixture fields
sit in WooCommerce (order meta `_order_number`, `_shipment_status`, `_tracking_*`, product meta `_name_en`,
`_description_en`) is described in scripts/woocommerce/seed.php and api/src/support_agent/woocommerce.py.
