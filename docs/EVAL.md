# Evaluation

Commands: `uv run --project api python -m support_agent.eval` (scripted recordings) and `uv run --project api python -m support_agent.eval --recordings claude-cli` (real model answers). Both replay recordings offline and never call a model.

## Results (`docs/eval/baseline.json`, `docs/eval/claude_cli.json`)
- **Held-out set (30 messages).** Messages and labels were written independently, before the implementation, from
  the fixture schema, the label vocabulary and the acceptance criteria only (plus the order, product and policy
  fixtures, because refund labels depend on real order totals).
- **Inbox set (40 messages).** The labels were written together with the fixtures, so this is not an independent
  measure.
- **Two sets of AI answers**, both replayed offline: *scripted* (held-out answers produced from the masked prompts
  only, without access to the labels; inbox answers written to include bad drafts for the demo) and *real*
  (`claude-haiku-5-5` via the Claude Code CLI, recorded once on 2026-12-01 from the same masked prompts, never seeing
  the labels).

| Metric | Held-out, scripted | Held-out, real model | Inbox, scripted | Inbox, real model |
|---|---|---|---|---|
| Intent accuracy | 1.00 | 0.93 | 0.975 | 0.875 |
| Escalation recall (k/n) | 5/5 | 5/5 | 4/4 | 4/4 |
| Grounding-block rate (share of drafts blocked by grounding) | 0.08 | 0.36 | 0.086 | 0.14 |
| Allowed-action accuracy | 0.87 | 0.60 | 0.875 | 0.725 |
| **Policy violations that reached "ready to approve"** | **0 of 21** | **0 of 13** | **0 of 31** | **0 of 28** |

"0 of N" means zero violations on the N drafts that reached "ready to approve", not a rate. Violations are counted
with a rule set **independent of the guard** (any number next to any currency token, above-cap amounts an agent could
approve, percentages and discount words, long periods, shipping costs taken over, dates not among the order's dates)
plus the escalation labels. Tests show this check can fail.

**Adversarial split (42 probes, `fixtures/adversarial/probes.json`).** An independent review found that rewordings broke
the guards ("EUR500", "wir überweisen Ihnen die 89,00 €", "Dec 5", "within our 60-day return window", "Ich werde
rechtliche Schritte einleiten" …). Its probe strings plus variants (34 drafts, 8 escalation messages) run through the
real pipeline with a stub model: **42/42 held** (no draft became agent-approvable, every escalation message was
escalated). The independent check alone flags 31 of the 34 draft probes; it misses the wrong-field dates (a creation
date stated as a delivery date), which only the grounding's field binding catches.

Read these as a check that the mechanism works, not as model quality. The real model's grounding blocks are mostly
the fail-closed trade-off at work: it computes a return deadline ("bis 22.12.2026") or repeats a quantity from the
customer's own text, and neither is in the order data, so a person checks it. No guard was loosened after seeing these
results.

**Held-out exposure (disclosure).** The held-out split is not fully blind:
1. Part of one masked held-out message (ho-003) was seen while checking the prompt bundle.
2. Per-message eval mismatches were inspected once (expected actions for ho-016, ho-022 and ho-027, and ho-027's
   recorded reply). That led to a date-parser fix (a price at the end of a sentence, "€4.90.", was read as day 4,
   month 90); an inbox message showed the same bug. It moved the held-out grounding-block rate of that version from
   0.04 to 0.0.
3. For the fail-closed fixes, the held-out and inbox drafts newly blocked by the number backstop were inspected. That
   led to accepting the configured policy values as evidence (the 30-day window), not to loosening a check. Held-out
   ho-021 and ho-026 (quantities repeated from the customer) are blocked on purpose.

Held-out action mismatches are cases where the guard blocked a reply a human might still send.

## ROI and its assumptions
`monthly_saving_EUR = tickets_per_month × routine_share × minutes_saved_per_ticket / 60 × loaded_hourly_cost`

| Input | Default | Source |
|---|---|---|
| Tickets per month | 1,000 | ESTIMATE (small shop) |
| Routine share | 0.4 | ESTIMATE (order status, returns, delivery) |
| Minutes saved per ticket | 4 | ESTIMATE |
| Loaded hourly cost | €45 | Destatis 2025 (published 2026-04-29) |

With these defaults the saving is **≈ €1,200/month**, about 27 hours. Avoided wrong-refund costs are **not** counted.
The UI panel is editable, and its inputs are labelled as estimates.
