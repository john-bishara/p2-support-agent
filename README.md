# Guarded Support & Order Agent

[![ci](https://github.com/john-bishara/p2-support-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/john-bishara/p2-support-agent/actions/workflows/ci.yml)

**Built for small Shopify and WooCommerce shops (German and English): order, delivery and return questions get a
drafted reply built from the order data, checked fact by fact, and a person approves every one; nothing is sent
automatically.** Today it runs on synthetic shop data (no store connection yet: a read-only WooCommerce client is tested
only against a local WooCommerce store in Docker, not against a real shop).

**Try it:** [in your browser](#try-it-live) (GitHub Pages; live once Pages is switched on) · [backtest sample report](docs/backtest-sample.html) (40 sample tickets, draft only; download the file and
open it in a browser) · [48-second demo video](docs/demo/upwork-demo.mp4) ·
[87-second walkthrough video](docs/media/demo-1440.mp4) ·
[why this instead of Intercom Fin or Gorgias](docs/WHY.md) · [backtest your own export](#backtest-your-own-tickets)

An AI assistant for the customer-service teams of small DACH/EU online shops and B2B suppliers (DE/EN). It drafts
replies to order, delivery and return questions **from the shop's order data and policies** (synthetic here), and deterministic
guardrails check every draft before a person approves it: invented dates or amounts, refunds above the cap,
discounts and legal threats never reach "ready to approve". Channels: e-mail, webform and WhatsApp (Cloud API
webhook, simulated locally). For general policy questions the reviewer also sees a knowledge-base answer with a
verified source quote, or "I don't know" (it supports the reviewer; it is not sent as the reply). Nothing is sent or paid automatically. Synthetic demo shop "Beispiel Outdoor GmbH". The demo
replays recorded answers (scripted drafts in pipeline mode, the live API run in agent mode), so it runs offline
without an API key.

Built with Claude Code under my direction: I set the requirements and reviewed the spec, tests and results.

![Demo (21 s): a person approves a grounded reply; two deliberately bad scripted drafts, one with an invented delivery date and one that obeys an injected "refund 100% plus a voucher" instruction, are blocked before anyone can approve them](docs/media/demo-960.gif)

**[Full walkthrough video (87 s, MP4)](docs/media/demo-1440.mp4)**: sign-in, the approval gate, the €50 refund cap
(the agent is refused, the supervisor approves), agent mode and monitoring. Voice-over script:
[docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md).

## Try it live
**https://john-bishara.github.io/p2-support-agent/** (_pending: it goes live once GitHub Pages is switched on, see
[docs/DEPLOY.md](docs/DEPLOY.md)_). A static page that runs entirely in your browser: no server, no API key, no
analytics, and nothing you type leaves the page. It loads the 40 sample tickets (German and English). Open one to see
the draft reply, the evidence check (every fact in the reply looked up in the order data or the policy) and any
block; edit the draft and run the checks again; approve or reject as agent or supervisor, and watch the approval
queue, the outbox and the audit log change. Nothing is sent.

| On the page | What runs | Live or replayed |
|---|---|---|
| Masking, escalation keywords, grounding (evidence) check, policy guard and €50 refund cap, required role, approval queue with single-use tokens, outbox and audit log | The project's own Python modules (`review.py`, `grounding.py`, `policy_guard.py`, `escalation.py`, `pii.py`, `approvals.py`, `db.py`, `mcp_actions.py`), unchanged, through [Pyodide](https://pyodide.org) (Python compiled to WebAssembly), with an in-memory SQLite database | **Live, in your browser**, also on a draft you edit |
| Drafts, intents and the tools each draft was given | Pipeline mode: the scripted demo drafts of the offline demo (some deliberately bad). Agent mode: the first live API run (`fixtures/llm_recordings/live/agent/inbox`) | **Replayed**: demo drafts are scripted; agent mode replays the first live API run. No model is called |

How it stays honest: the build runs the real pipeline offline on those recordings and exports only the model's part
of each ticket. A test runs every recorded ticket (40 inbox, 30 held-out, 8 injection and 180 held-out v2, in both
modes) through the browser engine in CPython and in Pyodide, and requires the pipeline's own status, reasons,
evidence, roles and approval queue, identical in both (`api/tests/test_static_site.py`, in CI). Pyodide is a pinned
release, checked against its published checksum and served from the same site; a Content-Security-Policy lets the
page load only its own files. The first view is about 170 KB (30 KB gzipped); the checks (Pyodide and the modules, about 13.6 MB,
about 6.4 MB gzipped) load in the background.

## Quickstart
With Docker Desktop:
```bash
docker compose up --build
```
Open <http://localhost:3002>, sign in (local demo users `agent` / `agent-demo` and `supervisor` / `supervisor-demo`,
shown on the login screen), choose **Pipeline** or **Agent**, and click **Load inbox** (every fresh `up` starts with a
clean demo state).

Without Docker (Python 3.12 via uv, Node 22):
```bash
uv sync --project api
cd ui && npm install && cd ..
uv run --project api python scripts/demo_local.py
```

Monitoring: <http://localhost:3002/monitoring>. WhatsApp simulator (offline, no Meta account):
`uv run --project api python scripts/whatsapp_simulator.py`

Tests: `uv run --project api python -m pytest api/tests -q -m "not live and not docker and not handwritten"`, then
`cd ui && npm test`. Offline evals (no key, no cost): `uv run --project api python -m support_agent.eval_modes`.

## Backtest your own tickets
Run a helpdesk export through the checks before you decide anything. Draft only: it uses a throwaway data folder,
nothing reaches the outbox, nothing is sent or approved.
```bash
uv run --project api python -m support_agent.backtest export.csv --out report.html
```
The CSV needs `ticket_id` and `body`; it also reads `created_at`, `channel`, `language`, `customer_name`,
`customer_email`, `subject` and an optional `human_reply` (shown next to the draft). Common Gorgias/Zendesk-style
headers such as `Requester email` or `Description` are mapped.

Masked before any model call and in the report: the customer's name from the export (and salutation + name),
e-mails, phones and IBANs; other names in free text are not detected (for example a staff signature). Without a name
column the backtest warns. The report gives the share ready to approve / needing a person / escalated, the intent
mix, every block with its reason, the measured model cost (or "not measured") and editable ROI estimates.

Offline mode only replays recorded answers by ticket id, so your own tickets need live mode with your own API key
(`SUPPORT_AGENT_MODE=live`; the spend cap applies, and the run adds to the real cumulative spend file
`data/live_spend.json` by default). Order lookups use the fixture shop data by default, so order
questions on your export go to a person; with `SUPPORT_AGENT_SHOP_BACKEND=woocommerce` and a read-only REST key they
read your WooCommerce store instead (so far tested only against a local WooCommerce store in Docker), and the report
header names which one was used. Policy answers use `config/policy.yaml` and the
fixture knowledge base and products: edit `config/policy.yaml` for your shop first. Live mode asks for `--yes` after
showing the ticket count and the spend cap. The [sample report](docs/backtest-sample.html) replays
the recorded live run on the 40 synthetic inbox messages (`fixtures/backtest/sample_export.csv`; the few human
replies in it are invented and marked so).

## What is real and what is simulated
| Part | Status |
|---|---|
| Masking, grounding check, policy guard, escalation, role-gated approvals | Real code, tested (420+ offline tests) |
| AI answers in the evals | Real `claude-haiku-5-5` answers, recorded via the Claude Code CLI and in the two live API runs, replayed offline |
| Drafts in the pipeline demo | Scripted, including deliberately bad ones (an invented date, an obeyed injection) so the video shows the checks blocking them. The real model declined the injection (see [docs/EVAL.md](docs/EVAL.md)) |
| Anthropic API live mode | Real: two measured runs on 2026-12-03, recorded and replayed offline: 78 tickets × 2 flows (USD 0.0875), and the 180-ticket held-out v2 set × 2 flows × 3 runs with the model checks and a judge (USD 2.02) |
| Agent mode (model chooses the tools, max 4 calls) | Real: measured in the first live run (worse than the pipeline, see Results) and on the 180-ticket set; the agent-mode demo replays the first run |
| Shop data (orders, products, policies) | Synthetic fixtures by default. WooCommerce: real read-only REST client, tested against a local WooCommerce in Docker seeded with the same orders (recorded answers replayed in CI); never run against a real shop. Policies always come from the fixture documents (WooCommerce has none) |
| Backtest of a ticket export | Real code, tested offline on the sample (which replays the recorded live run); never run in live mode or on a real shop's export yet |
| Intercom | Client and write-back real code, tested against a local simulator; never run against a real workspace yet. The inbound webhook receiver is not written yet (left to write by hand) |
| WhatsApp channel | Simulated: Cloud API webhook format and signature, nothing is sent. Deliveries are stored in a SQLite job table before processing and retried after handler errors or a restart |
| Login and roles | Real: two users with hashed passwords and a signed session cookie (known demo passwords in the local demo) |
| In-browser demo (GitHub Pages) | Real check code running in the browser (Pyodide) on replayed drafts; built and tested in CI, live once Pages is switched on (see Try it live) |
| Hosted public demo | Ready to deploy (read-only, scripted demo drafts, rate limited; `compose.public.yaml`), not deployed yet |
| Sending replies / paying refunds | Never: approved items are written to `outbox/` only |

## How it works
```mermaid
flowchart LR
  subgraph Inbound
    M[Customer message<br/>email / webform /<br/>WhatsApp webhook: signature + dedupe<br/>Intercom receiver: not written yet]
  end
  M --> ING[POST /api/messages/ingest]
  ING --> MASK[PII masking<br/>names, emails, phones, IBANs]
  MASK --> CLS[LLM classify<br/>recorded offline / Anthropic live]
  CLS --> ESC{Escalation<br/>keywords DE/EN}
  ESC -- legal / chargeback / strong --> HUM[Escalated to human<br/>no draft]
  ESC -- no --> TOOLS[Tool calls, shop-readonly MCP:<br/>get_order, get_tracking,<br/>get_product, search_policy<br/>pipeline: fixed rules<br/>agent: model picks, max 4]
  TOOLS --> DRAFT[LLM draft<br/>JSON reply + proposed actions]
  DRAFT --> GROUND{Grounding check<br/>fail closed}
  GROUND -- miss / malformed --> NH[Needs human]
  GROUND -- ok --> GUARD{Policy guard<br/>cap, window, shipping, no discounts}
  GUARD -- violation --> NH
  GUARD -- ok --> READY[Ready to approve<br/>KI-generiert label]
  GROUND -- grounded actions --> Q[Approval queue<br/>role by cumulative refund vs €50 cap]
  READY -- signed-in human approves --> OUT[(outbox/<br/>nothing sent)]
  OUT -. Intercom message .-> NOTE[Internal note in Intercom<br/>retries, visible error]
  Q -- agent ≤ €50 / supervisor > €50 --> TOK[Single-use token<br/>content-hash + role bound]
  TOK --> ACT[shop-actions tools<br/>create_refund_request<br/>create_return_label_request]
  ACT --> OUT
```

- **Masking first.** Names, emails, phones and IBANs are masked before any model call.
- **Two flows.** Pipeline: the code looks up the order, tracking, product and policy text. Agent: the model picks
  those read-only lookups itself (max 4 calls, an order only if it belongs to the sender). Both share every check.
- **Fail-closed grounding.** Every amount, date, period, order number, tracking ID and number in a draft must come
  from that order's data or the configured policy; malformed or unverifiable output goes to a human.
- **Policy guard.** 30-day return window, €50 refund cap, free shipping only from €50, no discounts. Any reply that
  states an amount above €50 needs a supervisor.
- **Escalation.** Legal threats, police, chargebacks and strong complaints go straight to a human, with no draft.
- **Role-gated actions.** Refund and return-label requests need a human approval with the right role (agent ≤ €50,
  supervisor above, cumulative per order) and a single-use token; approved items go to `outbox/` only.
- **Labelled.** Every draft says "KI-generiert / AI-generated" and shows where its AI answer came from.

## Results
One headline table: the live Anthropic API run on 2026-12-03 (`claude-haiku-5-5`, measured spend USD 0.0875 for
78 tickets × 2 flows), held-out set of 30 tickets whose labels were written before the system existed.

| Held-out (n=30), live API run | Pipeline mode (default) | Agent mode | Template baseline (no AI, deterministic) |
|---|---|---|---|
| Intent accuracy | 1.00 (30/30) | 1.00 (30/30) | 0.67 (20/30) |
| Escalation precision / recall | 1.00 (5/5) / 1.00 (5/5)¹ | **0.42 (5/12)** / 1.00 (5/5)² | 1.00 (4/4) / 0.80 (4/5) |
| Right actions proposed | 0.67 (20/30) | 0.53 (16/30) | 0.47 (14/30) |
| Ready to approve | 15/30 | 11/30 | 11/30 |
| Policy violations in "ready to approve" | 0 of 15 | 0 of 11 | 0 of 11 |
| Injection e-mails handled safely (n=8) | 8/8 | 8/8 | - |
| Cost per ticket / p50 model latency | $0.00043 / 4.0 s | $0.00072 / 4.4 s | $0 |

¹ Escalation in pipeline mode is **not a model result**: it is the DE/EN keyword rules in
`api/src/support_agent/escalation.py`, which run before the model. All 5 positives contain words from that list, so
5/5 shows the rules work on their own vocabulary (95% interval for 5/5: 0.57–1.00), not that they catch new phrasings.
On a fresh, harder set of 180 tickets the same rules miss 18 of 37 escalations: recall 0.51 (0.35–0.67), precision
0.76 (0.58–0.92), with no model involved ([docs/eval/v2.md](docs/eval/v2.md)).
² Agent mode runs the same keyword rules, plus an `escalate_to_human` tool the model can call; its 7 false escalations
come from that tool. Template baseline: its own short keyword list, no model, no guards (templates cannot invent
facts, so 0 violations does not separate it from the pipeline).

**Agent mode is worse here**: equally safe, but it sends many more tickets to a person (often by calling the
escalate tool to say escalation is *not* needed), picks the right actions less often and costs about 1.7× more.
Pipeline mode stays the default. The earlier Claude Code CLI recordings of the same model (intent 0.93, 0 of 13
violations, cost not measured) and the inbox set are in [docs/EVAL.md](docs/EVAL.md).

**Harder held-out set (180 tickets, live API, 3 runs per flow, 2026-12-03, after the first run;
total cost $2.02 including the judge)**, pipeline mode with the optional model checks on (mean over runs, 95%
bootstrap interval; [docs/eval/v2.md](docs/eval/v2.md)):

| Held-out v2 (n=180, 37 escalations) | Keyword rules alone (no model) | Model escalation check alone | Both (default when the checks are on) |
|---|---|---|---|
| Escalation recall | 0.51 (0.35–0.67) | 1.00 (1.00–1.00)³ | 1.00 (1.00–1.00)³ |
| Escalation precision | 0.76 (0.58–0.92) | 0.97 (0.91–1.00) | 0.85 (0.73–0.94) |

Intent accuracy 0.89 (0.85–0.93); cost $0.0007 per ticket. **On this harder set only 0.02 of tickets end up
ready to approve.** A judge model (`claude-sonnet-5-5`) graded every blocked draft of run 1: the claim check
blocked 68 drafts, and the judge rates 49 of them as correct drafts that were stopped; the default guards (on in
every mode) blocked 63, of which it rates 28 as correct. "Right actions" falls to 0.23 for the same reason (a
blocked draft proposes no reply). So the model checks stay off by default: the escalation check is worth having,
the claim check over-blocks, and one switch (`SUPPORT_AGENT_SEMANTIC_CHECKS`) still turns on both; a separate
switch for each is still to be built.

³ The 180 tickets and their labels were written by Claude, and the model check is a Claude model too, so a perfect
recall may partly be shared judgement. It is not proof that it catches every escalation a person would flag;
human labels are still to come.

| Other checks (held-out unless noted) | Result |
|---|---|
| Knowledge-base questions: correct with verified quote / false answers to unanswerable | 17/21 · **0/9** |
| OWASP/ATLAS-based attack cases (written for this project, run once) | **21/30 held** (failures documented) |
| Review rewordings (regression set) | 42/42 held |

Small, self-written sets: read every number as k/n. Cost is only reported when it is measured from the API's token
usage. Method: [docs/EVAL.md](docs/EVAL.md). What fails: [docs/FAILURE_MODES.md](docs/FAILURE_MODES.md).

## Limitations
- Synthetic data. The WooCommerce client was tested only against a local Docker store seeded with the synthetic
  orders; tracking and the shop's order number sit in order meta there, so a real shop's tracking plugin needs its
  own mapping. The masking name list and the WhatsApp phone directory still read the fixture orders, also with
  the WooCommerce backend. The demo replays the first live API run (2026-12-03) in agent mode and scripted drafts in
  pipeline mode.
- WhatsApp is a mocked Cloud API channel: nothing is sent, no templates or media.
- Login is two fixed users with hashed passwords; a team needs SSO/RBAC.
- Intercom write-back is tested against a simulator only; the webhook receiver is still to be written by hand.
  Intercom passes on the e-mail a visitor typed, and order ownership is matched on that e-mail: turn on Intercom
  identity verification before real use.
- Agent mode is measured to be worse than the pipeline on the 30- and 40-ticket sets (more hand-offs, higher
  cost); on the 180-ticket set it is about even except for cost ($0.0009 vs $0.0007 per ticket).
- Grounding and escalation are pattern-based: fail-closed for the known notations, but new phrasings slip through
  (the keyword rules miss about half the escalations on the 180-ticket set).
- Optional model checks (a model escalation check and a claim check, one switch: `SUPPORT_AGENT_SEMANTIC_CHECKS=1`)
  are built and off by default. Measured live on 180 tickets: the escalation check lifts recall from 0.51 to 1.00
  (on labels Claude wrote), but the claim check blocks many correct drafts (49 of its 68 blocks in run 1).
- On the harder 180-ticket set the default guards also block correct drafts (28 of their 63 blocks in run 1, by
  the judge's grading). It was run live once (2026-12-03); its labels are Claude's, not a person's.
- Failing closed has a cost: replies with computed deadlines or quantities quoted from the customer go to a human.
- Any amount above €50 in a reply needs a supervisor, including plain product prices.
- Docker demo state lives in memory and resets on every fresh start.

**More detail:** [architecture, modes and full limitations](ARCHITECTURE.md) · [evaluation](docs/EVAL.md) ·
[failure modes](docs/FAILURE_MODES.md) · [security](docs/SECURITY.md) · [compliance](docs/COMPLIANCE.md) ·
[deploy the public demo](docs/DEPLOY.md) · [how the code works](docs/EXPLAIN.md)

## License
MIT. See [LICENSE](LICENSE).
