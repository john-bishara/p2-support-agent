# Guarded Support & Order Agent

An AI assistant for the customer-service teams of small DACH/EU online shops and B2B suppliers (DE/EN). It drafts
replies to order, delivery and return questions **from the shop's own order data and policies**, and deterministic
guardrails check every draft before a person approves it: invented dates or amounts, refunds above the cap,
discounts and legal threats never reach "ready to approve". Nothing is sent or paid automatically. Synthetic demo
shop "Beispiel Outdoor GmbH"; AI answers are replayed from recordings, so the demo runs offline without an API key.

![Demo: load the inbox, approve a grounded reply, see a blocked invented date, an agent refused on an €80 refund and a supervisor approving it](docs/media/demo-960.gif)

[Full-resolution video (MP4, 1440 px)](docs/media/demo-1440.mp4)

## Quickstart
With Docker Desktop:
```bash
docker compose up --build
```
Open <http://localhost:3002> and click **Load inbox** (every fresh `up` starts with a clean demo state).

Without Docker (Python 3.12 via uv, Node 22):
```bash
uv sync --project api && npm --prefix ui install
uv run --project api python scripts/demo_local.py
```

Tests: `uv run --project api python -m pytest api/tests -q -m "not live and not docker" && npm --prefix ui test`

## How it works
```mermaid
flowchart LR
  subgraph Inbound
    M[Customer message<br/>email / webform / n8n webhook]
  end
  M --> ING[POST /api/messages/ingest]
  ING --> MASK[PII masking<br/>names, emails, phones, IBANs]
  MASK --> CLS[LLM classify<br/>recorded offline / Anthropic live]
  CLS --> ESC{Escalation<br/>keywords DE/EN}
  ESC -- legal / chargeback / strong --> HUM[Escalated to human<br/>no draft]
  ESC -- no --> TOOLS[Deterministic tool calls<br/>shop-readonly tools:<br/>get_order, get_tracking,<br/>get_product, search_policy BM25]
  TOOLS --> DRAFT[LLM draft<br/>JSON reply + proposed actions]
  DRAFT --> GROUND{Grounding check<br/>fail closed}
  GROUND -- miss / malformed --> NH[Needs human]
  GROUND -- ok --> GUARD{Policy guard<br/>cap, window, shipping, no discounts}
  GUARD -- violation --> NH
  GUARD -- ok --> READY[Ready to approve<br/>KI-generiert label]
  GROUND -- grounded actions --> Q[Approval queue<br/>role by cumulative refund vs €50 cap]
  READY -- human approves --> OUT[(outbox/<br/>nothing sent)]
  Q -- agent ≤ €50 / supervisor > €50 --> TOK[Single-use token<br/>content-hash + role bound]
  TOK --> ACT[shop-actions tools<br/>create_refund_request<br/>create_return_label_request]
  ACT --> OUT
  OUT -. n8n: Wait for approval, then send only the approved record .-> SEND[Email send]
```

- **Masking first.** Names, emails, phones and IBANs are masked before any model call.
- **Deterministic tools.** The orchestrator, not the model, looks up the order, tracking, product and policy text
  (read-only).
- **Fail-closed grounding.** Every amount, date, period, order number, tracking ID and number in a draft must come
  from that order's data or the configured policy; malformed or unverifiable output goes to a human.
- **Policy guard.** 30-day return window, €50 refund cap, free shipping only from €50, no discounts. Any reply that
  states an amount above €50 needs a supervisor.
- **Escalation.** Legal threats, police, chargebacks and strong complaints go straight to a human, with no draft.
- **Role-gated actions.** Refund and return-label requests need a human approval with the right role (agent ≤ €50,
  supervisor above, cumulative per order) and a single-use token; approved items go to `outbox/` only.
- **Labelled.** Every draft says "KI-generiert / AI-generated" and shows where its AI answer came from.

## Results
| Check | Held-out (n=30) | Inbox (n=40) |
|---|---|---|
| Policy violations that reached "ready to approve", real model | **0 of 13** ready drafts | **0 of 28** ready drafts |
| Escalation recall, real model | 5/5 | 4/4 |
| Intent accuracy, real model | 0.93 | 0.875 |
| Drafts blocked by grounding (fail-closed cost), real model | 0.36 | 0.14 |
| Adversarial rewordings from an independent review (n=42) | **42/42 held** | |

"Real model" = `claude-haiku-5-5` answers recorded once and replayed offline. Held-out labels were written before the
system existed; inbox labels were written with the fixtures. Methodology, the scripted baseline and ROI assumptions:
[docs/EVAL.md](docs/EVAL.md).

## Limitations
- Synthetic data and stubbed shop/helpdesk APIs; the Anthropic API live mode was not run (mocked in tests).
- Roles are a self-asserted header (demo only); production needs SSO/RBAC.
- Grounding and escalation are pattern-based: fail-closed for the known notations, but new phrasings can slip through.
- Failing closed has a cost: replies with computed deadlines or quantities quoted from the customer go to a human.
- Any amount above €50 in a reply needs a supervisor, including plain product prices.
- Docker demo state lives in memory and resets on every fresh start.

**More detail:** [architecture, modes and full limitations](ARCHITECTURE.md) · [evaluation](docs/EVAL.md) ·
[security](docs/SECURITY.md) · [compliance](docs/COMPLIANCE.md)

## Work with me
**Sicherer KI-Kundenservice-Assistent: Pilot** (safe AI customer-service assistant)
- **Scope:** connect the agent read-only to one shop's order data and your policies; configure refund caps and
  escalation rules; run it on your machine.
- **Deliverables:** the running tool, a German/English SOP for reviewers, a baseline evaluation on 30 of your
  anonymised tickets, and a 60-minute handover.
- **Timeline:** 5 working days. **Price:** €450 fixed (≈ $500, estimate).
- **Optional retainer:** €250/month for policy updates, evaluation reruns and new intents.

Contact: [LinkedIn](https://www.linkedin.com/in/john-bishara-00243a284/)

## License
MIT. See [LICENSE](LICENSE).
