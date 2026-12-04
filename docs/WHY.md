# Why this instead of Intercom Fin, Gorgias or an n8n template?

Short answer: for most small shops, one of those is the faster start. This project fits a shop that wants every
reply checked by a person, wants to see what the AI would have done on its own tickets before paying for anything,
and wants to run it on its own machine, with only masked text sent to the model API.

## What the alternatives offer (prices as listed on 2026-12-03)
| Option | Pricing as listed | What it does well |
|---|---|---|
| Intercom Fin | $0.99 per outcome, on top of seats from $19–29 per month ([intercom.com/pricing](https://www.intercom.com/pricing)) | Resolves conversations on its own; maintained and hosted |
| Gorgias AI Agent | $0.90–1.00 per automated interaction, plans from $10 per month ([gorgias.com/pricing](https://www.gorgias.com/pricing)) | Supports Shopify, BigCommerce, Magento and WooCommerce; maintained integrations, no hosting |
| Free n8n templates | Free ([example](https://n8n.io/workflows/8323)) | Shopify order lookup over WhatsApp with handoff to a person |

Prices change; check the pages above before you decide.

## What this project does differently
- **Every reply is approved by a person.** The model only drafts. Nothing is sent and no refund is paid without a
  signed-in person approving it.
- **Number-level grounding.** Every amount, date, order number and tracking ID in a draft must come from the shop's
  own order data or policy, or the draft is blocked ("fail closed").
- **Cumulative refund cap.** Refunds above €50 per order, added up across requests, need a supervisor.
- **Audit trail.** Every processed ticket, approval and action is logged; the per-ticket entries hold ids, outcome,
  timing and measured cost, not the message text.
- **Runs on the shop's own machine** (Docker or plain Python). Masked before any model call: the customer's name
  from the export (and salutation + name), e-mails, phones and IBANs; other names in free text are not detected. In
  live mode the masked text and order data go to the Anthropic API.
- **Backtest before you buy.** Run your own helpdesk export through it, draft only, and read one HTML report
  ([sample report](backtest-sample.html)).
- **Model cost measured at about $0.0004 per ticket (inbox, 40 tickets)** in the live run on 2026-12-03
  (`claude-haiku-5-5`, up to two model calls per ticket; see [EVAL.md](EVAL.md)).

That cost is **not like-for-like** with a per-resolution price: it is the model cost of a *draft that a person
still reads and approves*, without hosting, setup or the person's time. Fin and Gorgias charge for each conversation
their AI handles on its own.

## What those platforms do better
- **Autonomous resolution.** They can close routine tickets without anyone looking; this project never does.
- **Maintained integrations.** Gorgias connects to the shop platforms out of the box. Here the shop data comes from
  synthetic fixtures by default; a read-only WooCommerce client exists but has been tested only against a local
  Docker store, not a real shop; anything else would need to be built.
- **No hosting.** They are hosted services with support. This project has to be run and updated by you or someone
  you pay.
